import { useCallback, useEffect, useRef, useState } from "react";

import {
  errorMessage,
  extractConflictDetail,
  fetchClipboardEntry,
  fetchNotes,
  fetchSlots,
  launchProject,
  openKnowledgeDoc,
  promoteProject,
  searchEntities,
  syncAll,
  updateNote,
} from "../api";
import type { ConflictDetail, Note, SearchResult, Slot } from "../types";
import ClipboardDrawer from "./ClipboardDrawer";
import ColdDrawer from "./ColdDrawer";
import DraftsPanel from "./DraftsPanel";
import PromoteConflictModal from "./PromoteConflictModal";
import SlotCard from "./SlotCard";
import WebSearchModal from "./WebSearchModal";

const ENTITY_BADGE: Record<SearchResult["entity_type"], { label: string; className: string }> = {
  project: { label: "项目", className: "border-accent text-accent" },
  note: { label: "便签", className: "border-line text-ink" },
  conda: { label: "Conda", className: "border-line text-muted" },
  file: { label: "文档", className: "border-line text-muted" },
  clipboard: { label: "剪贴板", className: "border-line text-ink" },
  doc_chunk: { label: "知识库", className: "border-accent text-accent" },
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

const EMPTY_SLOTS: Slot[] = [1, 2, 3].map((index) => ({
  slot_index: index,
  project: null,
  port_alive: false,
}));

interface ConflictState {
  projectId: number;
  projectName: string;
  detail: ConflictDetail;
}

export default function MainView() {
  const [slots, setSlots] = useState<Slot[]>(EMPTY_SLOTS);
  const [notes, setNotes] = useState<Note[]>([]);
  const [feedback, setFeedback] = useState("");
  const [syncing, setSyncing] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [clipboardOpen, setClipboardOpen] = useState(false);
  const [webSearchOpen, setWebSearchOpen] = useState(false);
  const [refreshSignal, setRefreshSignal] = useState(0);

  const [searchQuery, setSearchQuery] = useState("");
  const [searchResults, setSearchResults] = useState<SearchResult[]>([]);
  const [dropdownOpen, setDropdownOpen] = useState(false);
  const [searching, setSearching] = useState(false);

  const [conflict, setConflict] = useState<ConflictState | null>(null);
  const [conflictBusy, setConflictBusy] = useState(false);
  const [conflictError, setConflictError] = useState<string | null>(null);

  const searchInputRef = useRef<HTMLInputElement>(null);
  const searchContainerRef = useRef<HTMLDivElement>(null);
  const feedbackTimer = useRef<number | null>(null);

  const showFeedback = useCallback((message: string) => {
    setFeedback(message);
    if (feedbackTimer.current !== null) {
      window.clearTimeout(feedbackTimer.current);
    }
    feedbackTimer.current = window.setTimeout(() => setFeedback(""), 4000);
  }, []);

  useEffect(() => {
    return () => {
      if (feedbackTimer.current !== null) {
        window.clearTimeout(feedbackTimer.current);
      }
    };
  }, []);

  const refreshSlots = useCallback(async () => {
    try {
      setSlots(await fetchSlots());
      setRefreshSignal((value) => value + 1);
    } catch (error) {
      showFeedback(errorMessage(error));
    }
  }, [showFeedback]);

  const refreshNotes = useCallback(async () => {
    try {
      setNotes(await fetchNotes());
    } catch (error) {
      showFeedback(errorMessage(error));
    }
  }, [showFeedback]);

  useEffect(() => {
    void refreshSlots();
    void refreshNotes();
  }, [refreshSlots, refreshNotes]);

  useEffect(() => {
    const handleMouseDown = (event: MouseEvent) => {
      if (
        searchContainerRef.current &&
        !searchContainerRef.current.contains(event.target as Node)
      ) {
        setDropdownOpen(false);
      }
    };
    document.addEventListener("mousedown", handleMouseDown);
    return () => document.removeEventListener("mousedown", handleMouseDown);
  }, []);

  useEffect(() => {
    const query = searchQuery.trim();
    if (!query) {
      setSearchResults([]);
      setSearching(false);
      return;
    }
    const controller = new AbortController();
    setSearching(true);
    const timer = window.setTimeout(async () => {
      try {
        const response = await searchEntities(query, controller.signal);
        if (!controller.signal.aborted) {
          setSearchResults(response.results);
        }
      } catch (error) {
        if (!controller.signal.aborted) {
          setSearchResults([]);
          showFeedback(errorMessage(error));
        }
      } finally {
        if (!controller.signal.aborted) {
          setSearching(false);
        }
      }
    }, 120);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [searchQuery, showFeedback]);

  const resetSearch = () => {
    setSearchQuery("");
    setSearchResults([]);
    setSearching(false);
    setDropdownOpen(false);
  };

  const handlePromote = async (
    projectId: number,
    projectName: string,
  ): Promise<boolean> => {
    try {
      await promoteProject(projectId, "replace");
      await refreshSlots();
      resetSearch();
      showFeedback(`已将「${projectName}」放到前台`);
      return true;
    } catch (error) {
      const detail = extractConflictDetail(error);
      if (detail) {
        setConflictError(null);
        setConflict({ projectId, projectName, detail });
      } else {
        showFeedback(errorMessage(error));
      }
      return false;
    }
  };

  const handleSearchLaunch = async (projectId: number, projectName: string) => {
    try {
      await launchProject(projectId, "terminal");
      setDropdownOpen(false);
      showFeedback(`已为「${projectName}」打开终端（不占用前台槽位）`);
    } catch (error) {
      showFeedback(errorMessage(error));
    }
  };

  const handleSearchOpenDoc = async (docId: number) => {
    try {
      await openKnowledgeDoc(docId);
      setDropdownOpen(false);
      showFeedback("已调用系统默认程序打开文档");
    } catch (error) {
      showFeedback(errorMessage(error));
    }
  };

  const handleSearchCopyClipboard = async (entryId: number) => {
    try {
      const entry = await fetchClipboardEntry(entryId);
      const ok = await copyText(entry.content);
      setDropdownOpen(false);
      showFeedback(ok ? "已复制剪贴板历史内容" : "复制失败");
    } catch (error) {
      showFeedback(errorMessage(error));
    }
  };

  const handleSearchPin = async (noteId: number) => {
    try {
      await updateNote(noteId, { is_pinned: true });
      const api = window.pywebview?.api;
      if (api?.open_pin_window) {
        await api.open_pin_window(noteId);
      } else {
        window.open(
          `/?pin=${noteId}`,
          `toppage-pin-${noteId}`,
          "width=340,height=240,popup=yes",
        );
      }
      await refreshNotes();
      setDropdownOpen(false);
      showFeedback("已钉住为悬浮便签");
    } catch (error) {
      showFeedback(errorMessage(error));
    }
  };

  const handleResolveConflict = async (mode: "replace" | "merge", targetSlot: number) => {
    if (!conflict) {
      return;
    }
    setConflictBusy(true);
    setConflictError(null);
    try {
      await promoteProject(conflict.projectId, mode, targetSlot);
      setConflict(null);
      await refreshSlots();
      resetSearch();
      showFeedback(
        mode === "merge"
          ? `已将「${conflict.projectName}」合并进 0${targetSlot} 号槽`
          : `已用「${conflict.projectName}」替换 0${targetSlot} 号槽`,
      );
    } catch (error) {
      const detail = extractConflictDetail(error);
      if (detail) {
        setConflict({ ...conflict, detail });
        setConflictError(detail.message);
      } else {
        setConflictError(errorMessage(error));
      }
    } finally {
      setConflictBusy(false);
    }
  };

  const handleSync = async () => {
    if (syncing) {
      return;
    }
    setSyncing(true);
    try {
      const stats = await syncAll();
      await Promise.all([refreshSlots(), refreshNotes()]);
      showFeedback(
        `同步完成：项目 ${stats.projects.projects_scanned} 个 · 知识库新增 ${stats.knowledge.added} / 更新 ${stats.knowledge.updated}`,
      );
    } catch (error) {
      showFeedback(errorMessage(error));
    } finally {
      setSyncing(false);
    }
  };

  const focusSearch = () => {
    searchInputRef.current?.focus();
    showFeedback("在顶部搜索项目后点击「放到前台」");
  };

  return (
    <div className="flex h-screen flex-col overflow-hidden bg-canvas text-ink">
      <div className="mx-auto flex h-full min-h-0 w-full max-w-[1320px] flex-1 flex-col gap-2.5 overflow-hidden px-5 py-3">
        <header className="flex shrink-0 items-center gap-3">
          <div className="flex shrink-0 items-baseline gap-2">
            <span className="font-mono text-lg font-bold tracking-tight">TopPage</span>
            <span className="font-mono text-[10px] uppercase tracking-widest text-muted">
              3-Slot Console
            </span>
          </div>

          <div ref={searchContainerRef} className="relative min-w-0 flex-1">
            <input
              ref={searchInputRef}
              value={searchQuery}
              onChange={(event) => {
                const value = event.target.value;
                setSearchQuery(value);
                setDropdownOpen(value.trim().length > 0);
              }}
              onFocus={() => {
                if (searchQuery.trim()) {
                  setDropdownOpen(true);
                }
              }}
              placeholder="搜索项目 / Conda / 便签 / 知识库..."
              className="h-[38px] w-full min-w-0 rounded border border-line bg-inset px-3 text-sm text-ink outline-none placeholder:text-muted focus:border-accent"
            />
            {dropdownOpen && searchQuery.trim() ? (
              <div className="thin-scrollbar absolute left-0 right-0 top-[42px] z-30 max-h-[320px] overflow-y-auto rounded border border-line bg-card">
                <div className="flex items-center justify-between border-b border-line px-3 py-1.5 font-mono text-[10px] text-muted">
                  <span>{searching ? "搜索中…" : `命中 ${searchResults.length} 条`}</span>
                </div>
                {!searching && searchResults.length === 0 ? (
                  <p className="px-3 py-3 text-xs text-muted">无命中</p>
                ) : null}
                {searchResults.map((result) => (
                  <div
                    key={`${result.entity_type}-${result.entity_id}`}
                    className="flex items-start justify-between gap-3 border-b border-line px-3 py-2 last:border-b-0"
                  >
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-2">
                        <span
                          className={`shrink-0 rounded border bg-inset px-1 font-mono text-[10px] ${
                            ENTITY_BADGE[result.entity_type]?.className ??
                            "border-line text-muted"
                          }`}
                        >
                          {ENTITY_BADGE[result.entity_type]?.label ?? result.entity_type}
                        </span>
                        <span className="truncate text-sm font-medium text-ink">
                          {result.title || "（无标题）"}
                        </span>
                        {result.locator ? (
                          <span className="shrink-0 rounded border border-line bg-card px-1 font-mono text-[10px] text-muted">
                            {result.locator}
                          </span>
                        ) : null}
                      </div>
                      {result.snippet ? (
                        <p className="mt-1 line-clamp-2 break-all text-xs text-muted">
                          {result.snippet}
                        </p>
                      ) : null}
                    </div>
                    {result.entity_type === "project" ? (
                      <div className="flex shrink-0 flex-col gap-1">
                        <button
                          type="button"
                          onClick={() =>
                            void handleSearchLaunch(Number(result.entity_id), result.title)
                          }
                          className="rounded border border-line bg-card px-2 py-1 text-[11px] text-ink hover:border-accent"
                        >
                          终端
                        </button>
                        <button
                          type="button"
                          onClick={() =>
                            void handlePromote(Number(result.entity_id), result.title)
                          }
                          className="rounded border border-accent bg-accent px-2 py-1 text-[11px] font-medium text-card hover:opacity-90"
                        >
                          放到前台
                        </button>
                      </div>
                    ) : null}
                    {result.entity_type === "note" ? (
                      <button
                        type="button"
                        onClick={() => void handleSearchPin(Number(result.entity_id))}
                        className="shrink-0 rounded border border-line bg-card px-2 py-1 text-[11px] text-ink hover:border-accent"
                      >
                        钉住悬浮
                      </button>
                    ) : null}
                    {result.entity_type === "clipboard" ? (
                      <button
                        type="button"
                        onClick={() =>
                          void handleSearchCopyClipboard(Number(result.entity_id))
                        }
                        className="shrink-0 rounded border border-line bg-card px-2 py-1 text-[11px] text-ink hover:border-accent"
                      >
                        复制
                      </button>
                    ) : null}
                    {result.entity_type === "doc_chunk" && result.doc_id ? (
                      <button
                        type="button"
                        onClick={() => void handleSearchOpenDoc(result.doc_id as number)}
                        className="shrink-0 rounded border border-accent bg-card px-2 py-1 text-[11px] font-medium text-accent hover:bg-inset"
                      >
                        打开文件
                      </button>
                    ) : null}
                  </div>
                ))}
              </div>
            ) : null}
          </div>

          <button
            type="button"
            disabled={syncing}
            onClick={() => void handleSync()}
            className="h-[38px] shrink-0 whitespace-nowrap rounded border border-line bg-card px-3 text-xs text-ink hover:border-accent disabled:cursor-not-allowed disabled:opacity-60"
          >
            {syncing ? "同步中…" : "同步"}
          </button>

          <button
            type="button"
            onClick={() => {
              setClipboardOpen(false);
              setDrawerOpen(false);
              setWebSearchOpen(true);
            }}
            className="h-[38px] shrink-0 whitespace-nowrap rounded border border-line bg-card px-3 text-xs text-ink hover:border-accent"
          >
            联网搜索
          </button>

          <button
            type="button"
            onClick={() => {
              setClipboardOpen(false);
              setDrawerOpen((value) => !value);
            }}
            className={`h-[38px] shrink-0 whitespace-nowrap rounded border px-3 text-xs ${
              drawerOpen
                ? "border-accent bg-inset text-accent"
                : "border-line bg-card text-muted hover:border-accent hover:text-ink"
            }`}
          >
            管理抽屉
          </button>
        </header>

        <div className="min-h-[16px] shrink-0 text-xs text-muted">{feedback}</div>

        <main className="grid shrink-0 grid-cols-1 content-start gap-3 md:grid-cols-3">
          {slots.map((slot) => (
            <SlotCard
              key={slot.slot_index}
              slot={slot}
              onRefresh={refreshSlots}
              onRequestPromoteFocus={focusSearch}
              onNotesChanged={refreshNotes}
              onFeedback={showFeedback}
            />
          ))}
        </main>

        <DraftsPanel
          notes={notes}
          clipboardOpen={clipboardOpen}
          onOpenClipboard={() => {
            setDrawerOpen(false);
            setClipboardOpen(true);
          }}
          onOpenDrafts={() => setClipboardOpen(false)}
          onRefresh={refreshNotes}
          onFeedback={showFeedback}
        />
      </div>

      <ColdDrawer
        open={drawerOpen}
        refreshSignal={refreshSignal}
        onClose={() => setDrawerOpen(false)}
        onPromote={handlePromote}
        onNotesChanged={refreshNotes}
        onFeedback={showFeedback}
      />

      <ClipboardDrawer
        open={clipboardOpen}
        refreshSignal={refreshSignal}
        onClose={() => setClipboardOpen(false)}
        onFeedback={showFeedback}
      />

      <WebSearchModal
        open={webSearchOpen}
        onClose={() => setWebSearchOpen(false)}
        onFeedback={showFeedback}
        onNotesChanged={refreshNotes}
        onKnowledgeSaved={() => setRefreshSignal((value) => value + 1)}
      />

      {conflict ? (
        <PromoteConflictModal
          projectName={conflict.projectName}
          detail={conflict.detail}
          busy={conflictBusy}
          error={conflictError}
          onResolve={(mode, targetSlot) => void handleResolveConflict(mode, targetSlot)}
          onCancel={() => {
            if (!conflictBusy) {
              setConflict(null);
              setConflictError(null);
              resetSearch();
            }
          }}
        />
      ) : null}
    </div>
  );
}
