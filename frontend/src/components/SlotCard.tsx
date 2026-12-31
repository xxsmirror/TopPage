import { useEffect, useRef, useState } from "react";

import { createNote, demoteProject, errorMessage, updateProject } from "../api";
import type { Slot } from "../types";

interface SlotCardProps {
  slot: Slot;
  onRefresh: () => Promise<void> | void;
  onRequestPromoteFocus: () => void;
  onNotesChanged: () => Promise<void> | void;
  onFeedback: (message: string) => void;
}

export default function SlotCard({
  slot,
  onRefresh,
  onRequestPromoteFocus,
  onNotesChanged,
  onFeedback,
}: SlotCardProps) {
  const project = slot.project;
  const [anchor, setAnchor] = useState(project?.anchor_note ?? "");
  const [anchorState, setAnchorState] = useState<"idle" | "saving" | "saved">("idle");
  const [draft, setDraft] = useState("");
  const [draftBusy, setDraftBusy] = useState(false);
  const [demoting, setDemoting] = useState(false);
  const savedTimer = useRef<number | null>(null);

  useEffect(() => {
    setAnchor(project?.anchor_note ?? "");
  }, [project?.id, project?.anchor_note]);

  useEffect(() => {
    return () => {
      if (savedTimer.current !== null) {
        window.clearTimeout(savedTimer.current);
      }
    };
  }, []);

  if (!project) {
    return (
      <article className="flex min-h-[320px] flex-col rounded border border-dashed border-line bg-card p-4">
        <div className="flex items-center justify-between">
          <span className="font-mono text-xs font-semibold tracking-widest text-accent">
            SLOT 0{slot.slot_index}
          </span>
          <span className="h-2.5 w-2.5 rounded-full border border-dead bg-dead" />
        </div>
        <div className="flex flex-1 flex-col items-center justify-center gap-2 text-center">
          <p className="text-sm font-medium text-ink">空闲</p>
          <p className="text-xs text-muted">前台最多保留 3 个活跃槽位</p>
          <button
            type="button"
            onClick={onRequestPromoteFocus}
            className="mt-1 rounded border border-accent px-3 py-1.5 text-xs font-medium text-accent hover:bg-inset"
          >
            添加项目
          </button>
          <p className="text-[11px] text-muted">在顶部搜索项目后点击「放到前台」</p>
        </div>
      </article>
    );
  }

  const handleAnchorBlur = async () => {
    if (anchor === project.anchor_note) {
      return;
    }
    setAnchorState("saving");
    try {
      await updateProject(project.id, { anchor_note: anchor });
      setAnchorState("saved");
      if (savedTimer.current !== null) {
        window.clearTimeout(savedTimer.current);
      }
      savedTimer.current = window.setTimeout(() => setAnchorState("idle"), 1000);
      await onRefresh();
    } catch (error) {
      setAnchorState("idle");
      onFeedback(errorMessage(error));
    }
  };

  const saveSlotDraft = async (text: string) => {
    if (!text.trim()) {
      return;
    }
    setDraftBusy(true);
    try {
      await createNote({
        project_id: project.id,
        title: `槽位快贴 · ${project.name}`,
        content: text,
        source: "manual",
      });
      onFeedback(`已存入「${project.name}」关联草稿`);
      await onNotesChanged();
    } catch (error) {
      onFeedback(errorMessage(error));
    } finally {
      setDraftBusy(false);
    }
  };

  const handleDraftPaste = (event: React.ClipboardEvent<HTMLTextAreaElement>) => {
    const pasted = event.clipboardData.getData("text/plain");
    if (!pasted.trim()) {
      return;
    }
    event.preventDefault();
    const merged = draft ? `${draft}\n${pasted}` : pasted;
    setDraft("");
    void saveSlotDraft(merged);
  };

  const handleDemote = async () => {
    setDemoting(true);
    try {
      await demoteProject(project.id);
      onFeedback(`「${project.name}」已降级回冷库`);
      await onRefresh();
    } catch (error) {
      onFeedback(errorMessage(error));
    } finally {
      setDemoting(false);
    }
  };

  const ledLabel = slot.port_alive ? "端口在线" : "端口未运行";

  return (
    <article className="flex min-h-[320px] flex-col gap-3 rounded border border-line bg-card p-4">
      <div className="flex items-center justify-between">
        <span className="font-mono text-xs font-semibold tracking-widest text-accent">
          SLOT 0{slot.slot_index}
        </span>
        <div className="flex items-center gap-2" title={ledLabel}>
          <span
            className={`inline-block h-2.5 w-2.5 rounded-full border ${
              slot.port_alive ? "border-alive bg-alive" : "border-dead bg-dead"
            }`}
          />
          <span className="font-mono text-[11px] text-muted">
            {project.port ? `:${project.port}` : "无端口"}
          </span>
        </div>
      </div>

      <div className="min-w-0">
        <h3 className="truncate text-base font-semibold text-ink" title={project.name}>
          {project.name}
        </h3>
        <p className="mt-0.5 truncate font-mono text-[11px] text-muted" title={project.path}>
          {project.path}
        </p>
        <div className="mt-2 flex flex-wrap items-center gap-1.5">
          <span className="rounded border border-line bg-inset px-1.5 py-0.5 font-mono text-[10px] text-ink">
            conda:{project.conda_env || "—"}
          </span>
          {project.git_branch ? (
            <span className="rounded border border-line bg-card px-1.5 py-0.5 font-mono text-[10px] text-muted">
              git:{project.git_branch}
            </span>
          ) : null}
          {project.sub_actions.length > 0 ? (
            <span className="rounded border border-line bg-card px-1.5 py-0.5 text-[10px] text-muted">
              子动作 {project.sub_actions.length}
            </span>
          ) : null}
        </div>
      </div>

      <div>
        <div className="mb-1 flex items-center justify-between text-[11px] text-muted">
          <label htmlFor={`anchor-${project.id}`}>当前进度</label>
          <span className="font-mono text-[10px]">
            {anchorState === "saving" ? "保存中…" : anchorState === "saved" ? "已保存" : ""}
          </span>
        </div>
        <textarea
          id={`anchor-${project.id}`}
          value={anchor}
          onChange={(event) => setAnchor(event.target.value)}
          onBlur={() => void handleAnchorBlur()}
          rows={2}
          placeholder="上次停在哪一步…"
          className="w-full resize-none rounded border border-line bg-inset px-2.5 py-1.5 text-xs leading-relaxed text-ink outline-none placeholder:text-muted focus:border-accent"
        />
      </div>

      <div>
        <div className="mb-1 flex items-center justify-between text-[11px] text-muted">
          <span>项目便签</span>
          <button
            type="button"
            disabled={draftBusy || !draft.trim()}
            onClick={() => {
              const content = draft;
              setDraft("");
              void saveSlotDraft(content);
            }}
            className="rounded border border-line bg-card px-1.5 py-0.5 text-[10px] text-ink hover:border-accent disabled:cursor-not-allowed disabled:opacity-50"
          >
            保存
          </button>
        </div>
        <textarea
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          onPaste={handleDraftPaste}
          rows={2}
          placeholder="粘贴草稿到此处，自动关联此项目…"
          className="w-full resize-none rounded border border-line bg-inset px-2.5 py-1.5 text-xs leading-relaxed text-ink outline-none placeholder:text-muted focus:border-accent"
        />
      </div>

      <div className="mt-auto flex justify-end">
        <button
          type="button"
          disabled={demoting}
          onClick={() => void handleDemote()}
          className="rounded border border-line bg-card px-2.5 py-1 text-xs text-danger hover:border-danger disabled:cursor-not-allowed disabled:opacity-50"
        >
          {demoting ? "移出中…" : "移出前台"}
        </button>
      </div>
    </article>
  );
}
