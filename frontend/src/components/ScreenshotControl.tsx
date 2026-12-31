import { useCallback, useEffect, useRef, useState } from "react";

import {
  errorMessage,
  fetchPluginsStatus,
  setScreenshotMode,
  triggerScreenshot,
} from "../api";
import type { ScreenshotMode, ScreenshotPluginStatus } from "../types";

interface ScreenshotControlProps {
  onNotesChanged: () => void | Promise<void>;
  onFeedback: (message: string) => void;
}

const MODE_OPTIONS: { value: ScreenshotMode; label: string; desc: string }[] = [
  { value: "auto", label: "自动识别", desc: "表格 / 公式 / 代码 / 纯文本" },
  { value: "ocr", label: "纯文字提取", desc: "高精度 OCR，自动修正断行" },
  { value: "table", label: "表格转 Markdown", desc: "强制输出规范 Markdown 表格" },
  { value: "explain_zh", label: "中文解释", desc: "英文报错 / 文档段落解读" },
];

const MODE_FALLBACK_LABEL: Record<ScreenshotMode, string> = {
  auto: "自动识别",
  ocr: "纯文字",
  table: "表格",
  explain_zh: "中文解释",
};

const MODE_SHORT_LABEL: Record<ScreenshotMode, string> = {
  auto: "自动",
  ocr: "纯文字",
  table: "表格",
  explain_zh: "中文解释",
};

export default function ScreenshotControl({
  onNotesChanged,
  onFeedback,
}: ScreenshotControlProps) {
  const [status, setStatus] = useState<ScreenshotPluginStatus | null>(null);
  const [mode, setMode] = useState<ScreenshotMode>("auto");
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const containerRef = useRef<HTMLDivElement>(null);

  const loadStatus = useCallback(async () => {
    try {
      const plugins = await fetchPluginsStatus();
      setStatus(plugins.screenshot);
      setMode(plugins.screenshot.mode);
    } catch {
      // 状态载入失败不阻塞主界面，触发截图时再给出明确报错
    }
  }, []);

  useEffect(() => {
    void loadStatus();
  }, [loadStatus]);

  useEffect(() => {
    if (open) {
      void loadStatus();
    }
  }, [open, loadStatus]);

  useEffect(() => {
    const handleMouseDown = (event: MouseEvent) => {
      if (
        containerRef.current &&
        !containerRef.current.contains(event.target as Node)
      ) {
        setOpen(false);
      }
    };
    document.addEventListener("mousedown", handleMouseDown);
    return () => document.removeEventListener("mousedown", handleMouseDown);
  }, []);

  const modeLabel = (value: ScreenshotMode) =>
    status?.mode_labels?.[value] ?? MODE_FALLBACK_LABEL[value];

  const handleModeChange = async (next: ScreenshotMode) => {
    if (next === mode) {
      return;
    }
    const previous = mode;
    setMode(next);
    try {
      await setScreenshotMode(next);
      onFeedback(`截图默认模式已切换为「${modeLabel(next)}」`);
    } catch (error) {
      setMode(previous);
      onFeedback(errorMessage(error));
    }
  };

  const handleTrigger = async () => {
    setOpen(false);
    setBusy(true);
    try {
      const result = await triggerScreenshot(mode);
      if (result.cancelled) {
        onFeedback("已取消截图");
        return;
      }
      if (!result.ok) {
        onFeedback(result.error ?? "截图识别失败");
        return;
      }
      const length = result.content?.length ?? 0;
      onFeedback(
        result.clipboard_written
          ? `截图已识别并写入剪贴板（${length} 字），已归档到随手便签`
          : `截图已识别并归档（${length} 字），但写入剪贴板失败`,
      );
      await onNotesChanged();
    } catch (error) {
      onFeedback(errorMessage(error));
    } finally {
      setBusy(false);
    }
  };

  const visionReady = status?.vision_configured ?? false;
  const apiKeyReady = status?.vision.api_key_configured ?? false;
  const badgeText = visionReady
    ? "视觉模型就绪"
    : apiKeyReady
      ? "模型配置不完整"
      : "未配 API Key";
  const badgeClass = visionReady
    ? "border-[color:var(--led-alive)] text-[color:var(--led-alive)]"
    : apiKeyReady
      ? "border-accent text-accent"
      : "border-danger text-danger";

  return (
    <div ref={containerRef} className="relative shrink-0">
      <button
        type="button"
        disabled={busy}
        onClick={() => setOpen((value) => !value)}
        className={`h-[38px] shrink-0 rounded border px-3 text-xs disabled:cursor-not-allowed disabled:opacity-60 ${
          open
            ? "border-accent bg-inset text-accent"
            : "border-line bg-card text-muted hover:border-accent hover:text-ink"
        }`}
      >
        {busy ? "识别中…" : `截图 · ${MODE_SHORT_LABEL[mode]}`}
      </button>

      {open ? (
        <div className="absolute right-0 top-[42px] z-30 w-[260px] rounded border border-line bg-card p-2.5">
          <div className="flex items-center justify-between gap-2">
            <span className="font-mono text-[10px] uppercase tracking-widest text-accent">
              Screenshot → Structured
            </span>
            <span
              className={`shrink-0 rounded border px-1 font-mono text-[10px] ${badgeClass}`}
            >
              {badgeText}
            </span>
          </div>

          <div className="mt-2 space-y-1">
            {MODE_OPTIONS.map((option) => (
              <button
                key={option.value}
                type="button"
                onClick={() => void handleModeChange(option.value)}
                className={`w-full rounded border px-2 py-1.5 text-left ${
                  mode === option.value
                    ? "border-accent bg-inset"
                    : "border-line bg-card hover:border-accent"
                }`}
              >
                <span className="text-xs font-medium text-ink">
                  {modeLabel(option.value)}
                </span>
                <span className="mt-0.5 block text-[10px] text-muted">
                  {option.desc}
                </span>
              </button>
            ))}
          </div>

          {!visionReady ? (
            <p className="mt-2 text-[10px] leading-snug text-muted">
              请在 config.yaml 的 llm.pools.vision.endpoints 配置节点（base_url / api_key /
              model，api_key 支持 {"${ENV_VAR}"} 环境变量引用）。
            </p>
          ) : null}

          <button
            type="button"
            disabled={busy}
            onClick={() => void handleTrigger()}
            className="mt-2.5 w-full rounded border border-accent bg-accent px-2 py-1.5 text-xs font-medium text-card hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-60"
          >
            {busy ? "框选 / 识别中…" : "框选截图"}
          </button>
          <p className="mt-2 text-center font-mono text-[10px] text-muted">
            全局热键 {status?.hotkey_capture ?? "alt+shift+s"}
          </p>
        </div>
      ) : null}
    </div>
  );
}
