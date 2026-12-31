import { useCallback, useEffect, useRef, useState } from "react";

import { errorMessage, fetchNote, updateNote } from "../api";
import type { Note } from "../types";

interface PinViewProps {
  noteId: number;
}

type SaveStatus = "loading" | "idle" | "saving" | "saved" | "error";

export default function PinView({ noteId }: PinViewProps) {
  const [note, setNote] = useState<Note | null>(null);
  const [content, setContent] = useState("");
  const [status, setStatus] = useState<SaveStatus>("loading");
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  const contentRef = useRef("");
  const saveTimer = useRef<number | null>(null);
  const copiedTimer = useRef<number | null>(null);

  useEffect(() => {
    let cancelled = false;
    setStatus("loading");
    fetchNote(noteId)
      .then((data) => {
        if (cancelled) {
          return;
        }
        setNote(data);
        setContent(data.content);
        contentRef.current = data.content;
        setStatus("idle");
      })
      .catch((err) => {
        if (cancelled) {
          return;
        }
        setError(errorMessage(err));
        setStatus("error");
      });
    return () => {
      cancelled = true;
    };
  }, [noteId]);

  useEffect(() => {
    return () => {
      if (saveTimer.current !== null) {
        window.clearTimeout(saveTimer.current);
      }
      if (copiedTimer.current !== null) {
        window.clearTimeout(copiedTimer.current);
      }
    };
  }, []);

  const persist = useCallback(
    async (value: string) => {
      setStatus("saving");
      try {
        const updated = await updateNote(noteId, { content: value });
        setNote(updated);
        setStatus("saved");
        setError(null);
      } catch (err) {
        setStatus("error");
        setError(errorMessage(err));
      }
    },
    [noteId],
  );

  const handleChange = (value: string) => {
    setContent(value);
    contentRef.current = value;
    setStatus("idle");
    if (saveTimer.current !== null) {
      window.clearTimeout(saveTimer.current);
    }
    saveTimer.current = window.setTimeout(() => {
      saveTimer.current = null;
      void persist(value);
    }, 450);
  };

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(contentRef.current);
      setCopied(true);
      if (copiedTimer.current !== null) {
        window.clearTimeout(copiedTimer.current);
      }
      copiedTimer.current = window.setTimeout(() => setCopied(false), 1500);
    } catch (err) {
      setError(errorMessage(err));
    }
  };

  const handleClose = async () => {
    if (saveTimer.current !== null) {
      window.clearTimeout(saveTimer.current);
      saveTimer.current = null;
    }
    setStatus("saving");
    try {
      await updateNote(noteId, { content: contentRef.current, is_pinned: false });
    } catch (err) {
      setError(errorMessage(err));
    }
    const api = window.pywebview?.api;
    if (api?.close_pin_window) {
      try {
        await api.close_pin_window(noteId);
        return;
      } catch {
        // 桌面桥接失败时回退到浏览器关窗
      }
    }
    window.close();
  };

  const statusText =
    status === "loading"
      ? "载入中…"
      : status === "saving"
        ? "保存中…"
        : status === "saved"
          ? "已保存"
          : status === "error"
            ? "保存异常"
            : note
              ? "自动保存"
              : "";

  return (
    <div className="flex h-full flex-col overflow-hidden border border-line bg-card text-ink">
      <div className="pywebview-drag-region flex h-7 shrink-0 select-none items-center justify-between gap-2 border-b border-line bg-inset px-2">
        <div className="flex min-w-0 items-center gap-2">
          <span className="shrink-0 font-mono text-[11px] font-semibold text-accent">
            PIN #{noteId}
          </span>
          <span className="truncate font-mono text-[10px] text-muted">{statusText}</span>
        </div>
        <div
          className="flex shrink-0 items-center gap-1"
          onMouseDown={(event) => event.stopPropagation()}
        >
          <button
            type="button"
            onClick={() => void handleCopy()}
            className="rounded border border-line bg-card px-1.5 py-0.5 text-[10px] text-ink hover:border-accent"
          >
            {copied ? "已复制" : "复制"}
          </button>
          <button
            type="button"
            onClick={() => void handleClose()}
            className="rounded border border-line bg-card px-1.5 py-0.5 text-[10px] text-danger hover:border-danger"
          >
            关闭取消置顶
          </button>
        </div>
      </div>

      {status === "error" && !note ? (
        <div className="flex flex-1 items-center justify-center px-3 text-xs text-danger">
          {error ?? "便签载入失败"}
        </div>
      ) : (
        <textarea
          value={content}
          onChange={(event) => handleChange(event.target.value)}
          placeholder="写点什么…（实时自动保存）"
          spellCheck={false}
          className="w-full flex-1 resize-none select-text bg-card px-3 py-2 text-[13px] leading-relaxed text-ink outline-none placeholder:text-muted"
        />
      )}

      {status === "error" && note ? (
        <div className="shrink-0 border-t border-line px-2 py-1 text-[10px] text-danger">{error}</div>
      ) : null}
    </div>
  );
}
