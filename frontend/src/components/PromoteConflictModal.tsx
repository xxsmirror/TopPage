import type { ConflictDetail } from "../types";

interface PromoteConflictModalProps {
  projectName: string;
  detail: ConflictDetail;
  busy: boolean;
  error: string | null;
  onResolve: (mode: "replace" | "merge", targetSlot: number) => void;
  onCancel: () => void;
}

export default function PromoteConflictModal({
  projectName,
  detail,
  busy,
  error,
  onResolve,
  onCancel,
}: PromoteConflictModalProps) {
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-[rgba(28,31,35,0.35)] p-4">
      <div className="w-full max-w-lg rounded border border-line bg-card p-5">
        <div className="flex items-start justify-between gap-4">
          <div>
            <p className="font-mono text-[11px] uppercase tracking-widest text-accent">
              Conflict 409 · Slot Full
            </p>
            <h2 className="mt-1 text-lg font-semibold text-ink">前台 3 槽位已满，强制置换</h2>
          </div>
          <button
            type="button"
            onClick={onCancel}
            disabled={busy}
            className="rounded border border-line bg-card px-2 py-1 text-xs text-muted hover:border-accent hover:text-ink disabled:opacity-50"
          >
            取消
          </button>
        </div>

        <p className="mt-3 text-sm text-muted">
          正在将 <span className="font-medium text-ink">「{projectName}」</span> 放到前台：
          {detail.message}
        </p>

        <div className="mt-4 space-y-2">
          {detail.slots.map((slot) => (
            <div
              key={slot.slot_index}
              className="flex flex-wrap items-center justify-between gap-2 rounded border border-line bg-inset px-3 py-2"
            >
              <div className="min-w-0">
                <span className="font-mono text-xs font-semibold text-accent">
                  SLOT 0{slot.slot_index}
                </span>
                <p className="truncate text-sm text-ink">
                  {slot.name ?? <span className="text-muted">空闲</span>}
                </p>
              </div>
              <div className="flex shrink-0 gap-2">
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => onResolve("replace", slot.slot_index)}
                  className="rounded border border-accent bg-accent px-2.5 py-1 text-xs font-medium text-card hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-50"
                >
                  替换 0{slot.slot_index} 号槽
                </button>
                <button
                  type="button"
                  disabled={busy || slot.project_id === null}
                  onClick={() => onResolve("merge", slot.slot_index)}
                  className="rounded border border-line bg-card px-2.5 py-1 text-xs text-ink hover:border-accent disabled:cursor-not-allowed disabled:opacity-50"
                >
                  合并进 0{slot.slot_index} 号槽
                </button>
              </div>
            </div>
          ))}
        </div>

        {error ? <p className="mt-3 text-xs text-danger">{error}</p> : null}
        {busy ? <p className="mt-3 text-xs text-muted">正在执行置换…</p> : null}
      </div>
    </div>
  );
}
