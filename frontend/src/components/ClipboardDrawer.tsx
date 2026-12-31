import { useCallback, useEffect, useState } from "react";

import {
  cleanClipboard,
  clearClipboardHistory,
  deleteClipboardEntry,
  errorMessage,
  fetchClipboardHistory,
  fetchClipboardStatus,
  ingestClipboard,
} from "../api";
import type { ClipboardEntry, ClipboardStatus } from "../types";

interface ClipboardDrawerProps {
  open: boolean;
  refreshSignal: number;
  onClose: () => void;
  onFeedback: (message: string) => void;
}

const TYPE_LABEL: Record<ClipboardEntry["content_type"], string> = {
  url: "URL",
  json: "JSON",
  text: "TEXT",
};

async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const helper = document.createElement("textarea");
    helper.value = text;
    helper.style.position = "fixed";
    helper.style.opacity = "0";
    document.body.appendChild(helper);
    helper.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(helper);
    return ok;
  }
}

function formatTime(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return value;
  }
  return date.toLocaleString("zh-CN", { hour12: false });
}

export default function ClipboardDrawer({
  open,
  refreshSignal,
  onClose,
  onFeedback,
}: ClipboardDrawerProps) {
  const [entries, setEntries] = useState<ClipboardEntry[]>([]);
  const [status, setStatus] = useState<ClipboardStatus | null>(null);
  const [loading, setLoading] = useState(false);
  const [busyId, setBusyId] = useState<number | null>(null);
  const [capturing, setCapturing] = useState(false);

  const reload = useCallback(async () => {
    setLoading(true);
    try {
      const [history, clipboardStatus] = await Promise.all([
        fetchClipboardHistory(),
        fetchClipboardStatus(),
      ]);
      setEntries(history);
      setStatus(clipboardStatus);
    } catch (error) {
      onFeedback(errorMessage(error));
    } finally {
      setLoading(false);
    }
  }, [onFeedback]);

  useEffect(() => {
    if (open) {
      void reload();
    }
  }, [open, refreshSignal, reload]);

  if (!open) {
    return null;
  }

  const handleCapture = async () => {
    setCapturing(true);
    try {
      if (!navigator.clipboard?.readText) {
        onFeedback("当前环境不支持读取剪贴板，请直接复制后等待后台守护收录");
        return;
      }
      const text = await navigator.clipboard.readText();
      if (!text.trim()) {
        onFeedback("剪贴板中没有文本内容");
        return;
      }
      const result = await ingestClipboard(text);
      await reload();
      onFeedback(
        result.deduplicated
          ? "该内容已在剪贴板历史中，已置顶"
          : result.cleaned
            ? "已收录剪贴板，并按规则完成清洗"
            : "已收录剪贴板内容",
      );
    } catch (error) {
      onFeedback(errorMessage(error));
    } finally {
      setCapturing(false);
    }
  };

  const handleCopy = async (entry: ClipboardEntry) => {
    const ok = await copyText(entry.content);
    onFeedback(ok ? "已复制剪贴板历史内容" : "复制失败");
  };

  const handleCleanCopy = async (entry: ClipboardEntry) => {
    setBusyId(entry.id);
    try {
      const result = await cleanClipboard(entry.content);
      const ok = await copyText(result.content);
      if (!ok) {
        onFeedback("复制失败");
        return;
      }
      onFeedback(
        result.changed
          ? `已清洗并复制（${result.content_type.toUpperCase()}）`
          : "内容已符合清洗规则，已直接复制",
      );
    } catch (error) {
      onFeedback(errorMessage(error));
    } finally {
      setBusyId(null);
    }
  };

  const handleDelete = async (entry: ClipboardEntry) => {
    setBusyId(entry.id);
    try {
      await deleteClipboardEntry(entry.id);
      await reload();
      onFeedback("已删除该条剪贴板记录");
    } catch (error) {
      onFeedback(errorMessage(error));
    } finally {
      setBusyId(null);
    }
  };

  const handleClear = async () => {
    if (!window.confirm("确定清空全部剪贴板历史？")) {
      return;
    }
    try {
      const result = await clearClipboardHistory();
      await reload();
      onFeedback(`已清空 ${result.deleted} 条剪贴板历史`);
    } catch (error) {
      onFeedback(errorMessage(error));
    }
  };

  return (
    <>
      <div
        className="fixed inset-0 z-40 bg-[rgba(28,31,35,0.18)]"
        onClick={onClose}
      />
      <aside className="fixed right-0 top-0 z-50 flex h-full w-full max-w-[440px] flex-col border-l border-line bg-canvas">
        <div className="flex shrink-0 items-center justify-between border-b border-line bg-card px-4 py-3">
          <div>
            <p className="font-mono text-[10px] uppercase tracking-widest text-accent">
              Clipboard History
            </p>
            <h2 className="text-sm font-semibold text-ink">剪贴板历史与规则清洗</h2>
          </div>
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              disabled={loading}
              onClick={() => void reload()}
              className="rounded border border-line bg-card px-2 py-1 text-[11px] text-muted hover:border-accent hover:text-ink disabled:opacity-50"
            >
              {loading ? "刷新中…" : "刷新"}
            </button>
            <button
              type="button"
              onClick={onClose}
              className="rounded border border-line bg-card px-2 py-1 text-[11px] text-ink hover:border-accent"
            >
              关闭
            </button>
          </div>
        </div>

        <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-line bg-card px-4 py-2">
          <div className="flex flex-wrap items-center gap-1.5 font-mono text-[10px] text-muted">
            <span
              className={`rounded border px-1 ${
                status?.watcher_running
                  ? "border-[color:var(--led-alive)] text-[color:var(--led-alive)]"
                  : "border-line text-muted"
              }`}
            >
              {status?.watcher_running ? "守护运行中" : "守护未启动"}
            </span>
            <span>热键 {status?.hotkey_clean_paste ?? "alt+shift+v"}</span>
            <span>上限 {status?.max_history ?? 500}</span>
          </div>
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              disabled={capturing}
              onClick={() => void handleCapture()}
              className="rounded border border-accent bg-accent px-2 py-1 text-[11px] font-medium text-card hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-60"
            >
              {capturing ? "收录中…" : "收录剪贴板"}
            </button>
            <button
              type="button"
              disabled={entries.length === 0}
              onClick={() => void handleClear()}
              className="rounded border border-danger bg-card px-2 py-1 text-[11px] text-danger hover:bg-inset disabled:cursor-not-allowed disabled:opacity-50"
            >
              清空
            </button>
          </div>
        </div>

        <div className="thin-scrollbar min-h-0 flex-1 overflow-y-auto p-3">
          {entries.length === 0 ? (
            <p className="rounded border border-dashed border-line bg-card px-3 py-6 text-center text-xs text-muted">
              {loading
                ? "载入中…"
                : "暂无剪贴板历史，复制任意文本后将由后台守护自动入库"}
            </p>
          ) : (
            <ul className="space-y-2.5">
              {entries.map((entry) => (
                <li key={entry.id} className="rounded border border-line bg-card p-3">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5">
                      <span className="rounded border border-line bg-inset px-1 font-mono text-[10px] text-ink">
                        {TYPE_LABEL[entry.content_type] ?? entry.content_type}
                      </span>
                      {entry.cleaned ? (
                        <span className="rounded border border-accent px-1 font-mono text-[10px] text-accent">
                          已清洗
                        </span>
                      ) : null}
                    </div>
                    <span className="font-mono text-[10px] text-muted">
                      {formatTime(entry.created_at)}
                    </span>
                  </div>

                  <p className="mt-2 line-clamp-4 whitespace-pre-wrap break-all font-mono text-[11px] text-ink">
                    {entry.content}
                  </p>

                  <div className="mt-2 flex justify-end gap-1.5">
                    <button
                      type="button"
                      onClick={() => void handleCopy(entry)}
                      className="rounded border border-line bg-card px-2 py-1 text-[11px] text-ink hover:border-accent"
                    >
                      复制
                    </button>
                    <button
                      type="button"
                      disabled={busyId === entry.id}
                      onClick={() => void handleCleanCopy(entry)}
                      className="rounded border border-line bg-inset px-2 py-1 text-[11px] text-ink hover:border-accent disabled:cursor-not-allowed disabled:opacity-50"
                    >
                      {busyId === entry.id ? "处理中…" : "清洗并复制"}
                    </button>
                    <button
                      type="button"
                      disabled={busyId === entry.id}
                      onClick={() => void handleDelete(entry)}
                      className="rounded border border-danger bg-card px-2 py-1 text-[11px] text-danger hover:bg-inset disabled:cursor-not-allowed disabled:opacity-50"
                    >
                      删除
                    </button>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </div>
      </aside>
    </>
  );
}
