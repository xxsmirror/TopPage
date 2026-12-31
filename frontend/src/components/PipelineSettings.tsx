import { useCallback, useEffect, useRef, useState } from "react";

import {
  errorMessage,
  fetchPluginsStatus,
  setScreenshotMode,
  setVoiceConfig,
  triggerScreenshot,
} from "../api";
import type { PluginsStatus, ScreenshotMode, VoiceStyle } from "../types";

interface PipelineSettingsProps {
  onNotesChanged: () => void | Promise<void>;
  onFeedback: (message: string) => void;
}

const MODE_OPTIONS: { value: ScreenshotMode; label: string; desc: string }[] = [
  { value: "auto", label: "自动识别", desc: "表格 / 公式 / 代码 / 纯文本" },
  { value: "ocr", label: "纯文字", desc: "高精度 OCR，自动修正断行" },
  { value: "table", label: "表格", desc: "强制输出 Markdown 表格" },
  { value: "explain_zh", label: "中文解释", desc: "英文报错 / 段落解读" },
];

const STYLE_OPTIONS: { value: VoiceStyle; label: string; desc: string }[] = [
  { value: "clean", label: "去口水词", desc: "删除嗯啊那个，顺句补标点" },
  { value: "en", label: "地道英文", desc: "洗稿后译为自然英文" },
  { value: "bullet", label: "要点整理", desc: "提炼为清晰要点列表" },
];

const MODE_FALLBACK_LABEL: Record<ScreenshotMode, string> = {
  auto: "自动识别",
  ocr: "纯文字",
  table: "表格",
  explain_zh: "中文解释",
};

const STYLE_FALLBACK_LABEL: Record<VoiceStyle, string> = {
  clean: "去口水词",
  en: "地道英文",
  bullet: "要点整理",
};

const MODE_SHORT_LABEL: Record<ScreenshotMode, string> = {
  auto: "自动",
  ocr: "纯文字",
  table: "表格",
  explain_zh: "中文解释",
};

export default function PipelineSettings({
  onNotesChanged,
  onFeedback,
}: PipelineSettingsProps) {
  const [status, setStatus] = useState<PluginsStatus | null>(null);
  const [mode, setMode] = useState<ScreenshotMode>("auto");
  const [voiceStyle, setVoiceStyle] = useState<VoiceStyle>("clean");
  const [polishEnabled, setPolishEnabled] = useState(true);
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const containerRef = useRef<HTMLDivElement>(null);

  const loadStatus = useCallback(async () => {
    try {
      const plugins = await fetchPluginsStatus();
      setStatus(plugins);
      setMode(plugins.screenshot.mode);
      setVoiceStyle(plugins.voice.style);
      setPolishEnabled(plugins.voice.polish_enabled);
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
    status?.screenshot.mode_labels?.[value] ?? MODE_FALLBACK_LABEL[value];

  const styleLabel = (value: VoiceStyle) =>
    status?.voice.style_labels?.[value] ?? STYLE_FALLBACK_LABEL[value];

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

  const handleStyleChange = async (next: VoiceStyle) => {
    if (next === voiceStyle) {
      return;
    }
    const previous = voiceStyle;
    setVoiceStyle(next);
    try {
      await setVoiceConfig({ style: next });
      onFeedback(`语音洗稿风格已切换为「${styleLabel(next)}」`);
    } catch (error) {
      setVoiceStyle(previous);
      onFeedback(errorMessage(error));
    }
  };

  const handlePolishToggle = async () => {
    const next = !polishEnabled;
    setPolishEnabled(next);
    try {
      await setVoiceConfig({ polish_enabled: next });
      onFeedback(
        next
          ? "语音洗稿已开启，输出前会去除口水词"
          : "语音洗稿已关闭，将直接输出原始转录文本",
      );
    } catch (error) {
      setPolishEnabled(!next);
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

  const visionReady = status?.screenshot.vision_configured ?? false;
  const visionApiKeyReady = status?.screenshot.vision.api_key_configured ?? false;
  const visionBadgeText = visionReady
    ? "视觉就绪"
    : visionApiKeyReady
      ? "配置不完整"
      : "未配 Key";
  const visionBadgeClass = visionReady
    ? "border-[color:var(--led-alive)] text-[color:var(--led-alive)]"
    : visionApiKeyReady
      ? "border-accent text-accent"
      : "border-danger text-danger";

  const sttReady = status?.voice.stt_configured ?? false;
  const polishReady = status?.voice.polish_configured ?? false;
  const voiceBadgeText =
    sttReady && polishReady
      ? "语音就绪"
      : sttReady
        ? "仅转录"
        : "未配 Key";
  const voiceBadgeClass =
    sttReady && polishReady
      ? "border-[color:var(--led-alive)] text-[color:var(--led-alive)]"
      : sttReady
        ? "border-accent text-accent"
        : "border-danger text-danger";

  const selectedStyleDesc =
    STYLE_OPTIONS.find((option) => option.value === voiceStyle)?.desc ?? "";
  const triggerModeLabel =
    status?.voice.trigger_mode === "toggle" ? "按一次开/停" : "按住说话";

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
        {busy ? "识别中…" : "输入管道"}
      </button>

      {open ? (
        <div className="absolute right-0 top-[42px] z-30 w-[308px] rounded border border-line bg-card p-2.5">
          <div className="flex items-center justify-between gap-2">
            <span className="font-mono text-[10px] uppercase tracking-widest text-accent">
              Input Pipeline
            </span>
            <span className="text-[10px] text-muted">输入管道设置</span>
          </div>

          <section className="mt-2">
            <div className="flex items-center justify-between gap-2">
              <span className="font-mono text-[10px] uppercase tracking-widest text-muted">
                Screenshot · 截图模式
              </span>
              <span
                className={`shrink-0 rounded border px-1 font-mono text-[10px] ${visionBadgeClass}`}
              >
                {visionBadgeText}
              </span>
            </div>
            <div className="mt-1.5 grid grid-cols-2 gap-1">
              {MODE_OPTIONS.map((option) => (
                <button
                  key={option.value}
                  type="button"
                  onClick={() => void handleModeChange(option.value)}
                  className={`rounded border px-2 py-1.5 text-left ${
                    mode === option.value
                      ? "border-accent bg-inset"
                      : "border-line bg-card hover:border-accent"
                  }`}
                >
                  <span className="text-xs font-medium text-ink">
                    {modeLabel(option.value)}
                  </span>
                  <span className="mt-0.5 block text-[10px] leading-snug text-muted">
                    {option.desc}
                  </span>
                </button>
              ))}
            </div>
            {!visionReady ? (
              <p className="mt-1.5 text-[10px] leading-snug text-muted">
                请在 config.yaml 的 llm.pools.vision.endpoints 配置节点（api_key 支持{" "}
                {"${ENV_VAR}"}）。
              </p>
            ) : null}
          </section>

          <div className="my-2 border-t border-line" />

          <section>
            <div className="flex items-center justify-between gap-2">
              <span className="font-mono text-[10px] uppercase tracking-widest text-muted">
                Voice · 语音洗稿
              </span>
              <span
                className={`shrink-0 rounded border px-1 font-mono text-[10px] ${voiceBadgeClass}`}
              >
                {voiceBadgeText}
              </span>
            </div>
            <div className="mt-1.5 grid grid-cols-3 gap-1">
              {STYLE_OPTIONS.map((option) => (
                <button
                  key={option.value}
                  type="button"
                  onClick={() => void handleStyleChange(option.value)}
                  className={`rounded border px-1.5 py-1.5 text-xs font-medium ${
                    voiceStyle === option.value
                      ? "border-accent bg-inset text-ink"
                      : "border-line bg-card text-ink hover:border-accent"
                  }`}
                >
                  {styleLabel(option.value)}
                </button>
              ))}
            </div>
            <div className="mt-1.5 flex items-center justify-between gap-2">
              <span className="text-[10px] text-muted">{selectedStyleDesc}</span>
              <button
                type="button"
                role="switch"
                aria-checked={polishEnabled}
                onClick={() => void handlePolishToggle()}
                className={`shrink-0 rounded border px-2 py-1 text-[10px] ${
                  polishEnabled
                    ? "border-accent bg-inset text-accent"
                    : "border-line bg-card text-muted hover:border-accent"
                }`}
              >
                洗稿 {polishEnabled ? "开启" : "关闭"}
              </button>
            </div>
            {!sttReady ? (
              <p className="mt-1.5 text-[10px] leading-snug text-muted">
                请在 config.yaml 的 llm.pools.stt.endpoints 配置语音转录节点（api_key
                支持 {"${ENV_VAR}"}）。
              </p>
            ) : !polishReady && polishEnabled ? (
              <p className="mt-1.5 text-[10px] leading-snug text-muted">
                llm.pools.fast_text 未配置时，将自动降级直接输出原始转录文本。
              </p>
            ) : null}
          </section>

          <button
            type="button"
            disabled={busy}
            onClick={() => void handleTrigger()}
            className="mt-2.5 w-full rounded border border-accent bg-accent px-2 py-1.5 text-xs font-medium text-card hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-60"
          >
            {busy
              ? "框选 / 识别中…"
              : `框选截图 · ${MODE_SHORT_LABEL[mode]}`}
          </button>
          <div className="mt-2 flex items-center justify-between gap-2 font-mono text-[10px] text-muted">
            <span>截图 {status?.screenshot.hotkey_capture ?? "alt+shift+s"}</span>
            <span>
              语音 {status?.voice.hotkey_record ?? "alt+r"} · {triggerModeLabel}
            </span>
          </div>
        </div>
      ) : null}
    </div>
  );
}
