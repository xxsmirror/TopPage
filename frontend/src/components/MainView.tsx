import { useCallback, useEffect, useRef, useState } from "react";

import {
  errorMessage,
  extractConflictDetail,
  fetchNotes,
  fetchSlots,
  promoteProject,
  scanProjects,
  searchEntities,
} from "../api";
import type { ConflictDetail, Note, SearchResult, Slot } from "../types";
import DraftsPanel from "./DraftsPanel";
import PromoteConflictModal from "./PromoteConflictModal";
import SlotCard from "./SlotCard";
import TxtImportZone from "./TxtImportZone";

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
  const [scanning, setScanning] = useState(false);

  const [searchQuery, setSearchQuery] = useState("");
  const [searchResults, setSearchResults] = useState<SearchResult[]>([]);
  const [searchMode, setSearchMode] = useState("");
  const [searchFocused, setSearchFocused] = useState(false);
  const [searching, setSearching] = useState(false);

  const [conflict, setConflict] = useState<ConflictState | null>(null);
  const [conflictBusy, setConflictBusy] = useState(false);
  const [conflictError, setConflictError] = useState<string | null>(null);

  const searchInputRef = useRef<HTMLInputElement>(null);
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
    const query = searchQuery.trim();
    if (!query) {
      setSearchResults([]);
      setSearchMode("");
      setSearching(false);
      return;
    }
    setSearching(true);
    let cancelled = false;
    const timer = window.setTimeout(async () => {
      try {
        const response = await searchEntities(query);
        if (!cancelled) {
          setSearchResults(response.results);
          setSearchMode(response.mode);
        }
      } catch (error) {
        if (!cancelled) {
          setSearchResults([]);
          setSearchMode("");
          showFeedback(errorMessage(error));
        }
      } finally {
        if (!cancelled) {
          setSearching(false);
        }
      }
    }, 250);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [searchQuery, showFeedback]);

  const handlePromote = async (projectId: number, projectName: string) => {
    try {
      await promoteProject(projectId, "replace");
      await refreshSlots();
      setSearchFocused(false);
      showFeedback(`已将「${projectName}」放到前台`);
    } catch (error) {
      const detail = extractConflictDetail(error);
      if (detail) {
        setConflictError(null);
        setConflict({ projectId, projectName, detail });
      } else {
        showFeedback(errorMessage(error));
      }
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

  const handleScan = async () => {
    setScanning(true);
    try {
      const stats = await scanProjects();
      await refreshSlots();
      showFeedback(
        `扫描完成：发现 ${stats.projects_scanned} 个项目 · 新增 ${stats.projects_created} · 索引 ${stats.files_indexed} 个文件`,
      );
    } catch (error) {
      showFeedback(errorMessage(error));
    } finally {
      setScanning(false);
    }
  };

  const focusSearch = () => {
    searchInputRef.current?.focus();
    showFeedback("在顶部搜索项目后点击「放到前台」");
  };

  return (
    <div className="min-h-full bg-canvas text-ink">
      <div className="mx-auto flex min-h-screen w-full max-w-[1320px] flex-col gap-3 px-5 py-4">
        <header className="flex flex-wrap items-center gap-3">
          <div className="flex shrink-0 items-baseline gap-2">
            <span className="font-mono text-lg font-bold tracking-tight">TopPage</span>
            <span className="font-mono text-[10px] uppercase tracking-widest text-muted">
              3-Slot Console
            </span>
          </div>

          <div
            className="relative min-w-[260px] flex-1"
            onBlur={(event) => {
              if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
                setSearchFocused(false);
              }
            }}
          >
            <input
              ref={searchInputRef}
              value={searchQuery}
              onChange={(event) => setSearchQuery(event.target.value)}
              onFocus={() => setSearchFocused(true)}
              placeholder="搜索项目 / Conda 环境 / 历史便签..."
              className="h-[38px] w-full rounded border border-line bg-inset px-3 text-sm text-ink outline-none placeholder:text-muted focus:border-accent"
            />
            {searchFocused && searchQuery.trim() ? (
              <div className="absolute left-0 right-0 top-[42px] z-30 max-h-[320px] overflow-y-auto rounded border border-line bg-card">
                <div className="flex items-center justify-between border-b border-line px-3 py-1.5 font-mono text-[10px] text-muted">
                  <span>{searching ? "搜索中…" : `命中 ${searchResults.length} 条`}</span>
                  <span>{searchMode ? `mode:${searchMode}` : ""}</span>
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
                        <span className="shrink-0 rounded border border-line bg-inset px-1 font-mono text-[10px] uppercase text-muted">
                          {result.entity_type}
                        </span>
                        <span className="truncate text-sm font-medium text-ink">
                          {result.title || "（无标题）"}
                        </span>
                      </div>
                      {result.snippet ? (
                        <p className="mt-1 line-clamp-2 break-all text-xs text-muted">
                          {result.snippet}
                        </p>
                      ) : null}
                    </div>
                    {result.entity_type === "project" ? (
                      <button
                        type="button"
                        onMouseDown={(event) => event.preventDefault()}
                        onClick={() => void handlePromote(Number(result.entity_id), result.title)}
                        className="shrink-0 rounded border border-accent bg-accent px-2 py-1 text-xs font-medium text-card hover:opacity-90"
                      >
                        放到前台
                      </button>
                    ) : null}
                  </div>
                ))}
              </div>
            ) : null}
          </div>

          <button
            type="button"
            disabled={scanning}
            onClick={() => void handleScan()}
            className="h-[38px] shrink-0 rounded border border-line bg-card px-3 text-xs text-ink hover:border-accent disabled:cursor-not-allowed disabled:opacity-60"
          >
            {scanning ? "扫描中…" : "扫描刷新"}
          </button>

          <TxtImportZone onImported={refreshNotes} onFeedback={showFeedback} />
        </header>

        <div className="min-h-[16px] text-xs text-muted">{feedback}</div>

        <main className="grid flex-1 grid-cols-1 content-start gap-4 md:grid-cols-3">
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

        <DraftsPanel notes={notes} onRefresh={refreshNotes} onFeedback={showFeedback} />
      </div>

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
            }
          }}
        />
      ) : null}
    </div>
  );
}
