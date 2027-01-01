import { useState } from "react";

import { createNote, deleteNote, errorMessage, updateNote } from "../api";
import type { Note } from "../types";
import TxtImportZone from "./TxtImportZone";

interface DraftsPanelProps {
  notes: Note[];
  clipboardOpen: boolean;
  onOpenClipboard: () => void;
  onOpenDrafts: () => void;
  onRefresh: () => Promise<void> | void;
  onFeedback: (message: string) => void;
}

function deriveTitle(content: string): string {
  const firstLine = content.split(/\r?\n/).map((line) => line.trim()).find(Boolean) ?? "";
  const title = firstLine.slice(0, 24);
  return title || "未命名便签";
}

function formatTime(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return iso;
  }
  return date.toLocaleString("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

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

export default function DraftsPanel({
  notes,
  clipboardOpen,
  onOpenClipboard,
  onOpenDrafts,
  onRefresh,
  onFeedback,
}: DraftsPanelProps) {
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);

  const saveDraft = async (content: string) => {
    if (!content.trim()) {
      onFeedback("便签内容为空");
      return;
    }
    setBusy(true);
    try {
      await createNote({
        title: deriveTitle(content),
        content,
        source: "manual",
      });
      onFeedback("便签已保存");
      await onRefresh();
    } catch (error) {
      onFeedback(errorMessage(error));
    } finally {
      setBusy(false);
    }
  };

  const handlePaste = (event: React.ClipboardEvent<HTMLTextAreaElement>) => {
    const pasted = event.clipboardData.getData("text/plain");
    if (!pasted.trim()) {
      return;
    }
    event.preventDefault();
    const merged = draft ? `${draft}\n${pasted}` : pasted;
    setDraft("");
    void saveDraft(merged);
  };

  const handlePin = async (note: Note) => {
    const api = window.pywebview?.api;
    try {
      if (note.is_pinned) {
        await updateNote(note.id, { is_pinned: false });
        if (api?.close_pin_window) {
          await api.close_pin_window(note.id);
        }
        onFeedback("已取消悬浮置顶");
      } else {
        await updateNote(note.id, { is_pinned: true });
        if (api?.open_pin_window) {
          await api.open_pin_window(note.id);
        } else {
          window.open(
            `/?pin=${note.id}`,
            `toppage-pin-${note.id}`,
            "width=340,height=240,popup=yes",
          );
        }
        onFeedback("已钉住为悬浮便签");
      }
      await onRefresh();
    } catch (error) {
      onFeedback(errorMessage(error));
    }
  };

  const handleCopy = async (note: Note) => {
    const ok = await copyText(note.content);
    onFeedback(ok ? "已复制便签内容" : "复制失败");
  };

  const handleDelete = async (note: Note) => {
    try {
      if (note.is_pinned && window.pywebview?.api?.close_pin_window) {
        await window.pywebview.api.close_pin_window(note.id);
      }
      await deleteNote(note.id);
      onFeedback("已删除便签");
      await onRefresh();
    } catch (error) {
      onFeedback(errorMessage(error));
    }
  };

  return (
    <section className="flex min-h-0 flex-1 flex-col rounded border border-line bg-card p-3">
      <div className="mb-1.5 flex shrink-0 items-center justify-between gap-2">
        <div className="flex min-w-0 items-center gap-2">
          <div className="flex shrink-0 items-center gap-0.5 rounded border border-line bg-inset p-0.5">
            <button
              type="button"
              onClick={onOpenDrafts}
              className={`rounded border px-2 py-0.5 text-xs font-semibold ${
                clipboardOpen
                  ? "border-transparent text-muted hover:text-ink"
                  : "border-accent bg-card text-ink"
              }`}
            >
              随手便签
            </button>
            <button
              type="button"
              onClick={onOpenClipboard}
              className={`rounded border px-2 py-0.5 text-xs ${
                clipboardOpen
                  ? "border-accent bg-card text-accent"
                  : "border-transparent text-muted hover:text-ink"
              }`}
            >
              剪贴板
            </button>
          </div>
          <span className="truncate text-[11px] text-muted">
            粘贴自动保存 · 可钉在桌面
          </span>
        </div>
        <div className="flex shrink-0 items-center gap-1.5">
          <TxtImportZone onImported={onRefresh} onFeedback={onFeedback} />
          <button
            type="button"
            disabled={busy || !draft.trim()}
            onClick={() => {
              const content = draft;
              setDraft("");
              void saveDraft(content);
            }}
            className="rounded border border-line bg-inset px-2.5 py-1 text-xs text-ink hover:border-accent disabled:cursor-not-allowed disabled:opacity-50"
          >
            保存
          </button>
        </div>
      </div>

      <textarea
        value={draft}
        onChange={(event) => setDraft(event.target.value)}
        onPaste={handlePaste}
        placeholder="在此粘贴任意文本，自动保存为随手便签…"
        rows={2}
        className="w-full shrink-0 resize-none rounded border border-line bg-inset px-2.5 py-1.5 text-sm text-ink outline-none placeholder:text-muted focus:border-accent"
      />

      <div className="mt-2 flex min-h-0 flex-1 flex-col">
        <div className="mb-1 flex shrink-0 items-center justify-between text-[11px] text-muted">
          <span>最近便签</span>
          <span className="font-mono">{notes.length} 条</span>
        </div>
        {notes.length === 0 ? (
          <p className="rounded border border-dashed border-line px-3 py-4 text-center text-xs text-muted">
            暂无便签，粘贴或导入 .txt 后会出现在这里
          </p>
        ) : (
          <ul className="thin-scrollbar min-h-0 flex-1 divide-y divide-line overflow-y-auto rounded border border-line">
            {notes.map((note) => (
              <li key={note.id} className="flex items-start justify-between gap-3 px-3 py-2">
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-2">
                    <span className="truncate text-sm font-medium text-ink">
                      {note.title || "未命名便签"}
                    </span>
                    {note.is_pinned ? (
                      <span className="shrink-0 rounded border border-accent px-1 font-mono text-[10px] text-accent">
                        已钉住
                      </span>
                    ) : null}
                    {note.source === "import_txt" ? (
                      <span className="shrink-0 rounded border border-line bg-inset px-1 font-mono text-[10px] text-muted">
                        TXT
                      </span>
                    ) : null}
                  </div>
                  <p className="mt-0.5 line-clamp-2 whitespace-pre-wrap break-all text-xs text-muted">
                    {note.content || "（空）"}
                  </p>
                  <p className="mt-1 font-mono text-[10px] text-muted">
                    #{note.id} · {formatTime(note.updated_at)}
                  </p>
                </div>
                <div className="flex shrink-0 flex-wrap justify-end gap-1">
                  <button
                    type="button"
                    onClick={() => void handlePin(note)}
                    className={`rounded border px-2 py-1 text-[11px] hover:border-accent ${
                      note.is_pinned
                        ? "border-accent bg-inset text-accent"
                        : "border-line bg-card text-ink"
                    }`}
                  >
                    {note.is_pinned ? "取消钉住" : "钉住悬浮"}
                  </button>
                  <button
                    type="button"
                    onClick={() => void handleCopy(note)}
                    className="rounded border border-line bg-card px-2 py-1 text-[11px] text-ink hover:border-accent"
                  >
                    复制
                  </button>
                  <button
                    type="button"
                    onClick={() => void handleDelete(note)}
                    className="rounded border border-line bg-card px-2 py-1 text-[11px] text-danger hover:border-danger"
                  >
                    删除
                  </button>
                </div>
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}
