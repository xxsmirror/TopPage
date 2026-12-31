import { useCallback, useEffect, useState } from "react";

import {
  createNote,
  errorMessage,
  fetchWebChannels,
  saveWebCompare,
  saveWebReport,
  webCompare,
  webSearch,
} from "../api";
import type {
  SavedReportResult,
  WebCompareResponse,
  WebSearchChannel,
  WebSearchChannelsResponse,
  WebSearchMode,
  WebSearchResponse,
} from "../types";

interface WebSearchModalProps {
  open: boolean;
  onClose: () => void;
  onFeedback: (message: string) => void;
  onNotesChanged: () => void | Promise<void>;
  onKnowledgeSaved: () => void;
}

const FALLBACK_CHANNELS: WebSearchChannel[] = [
  {
    name: "default",
    label: "通用过滤",
    rewrite_en: false,
    include_domains: [],
    exclude_domains: [],
  },
];

const FALLBACK_MODES: { value: WebSearchMode; label: string }[] = [
  { value: "fast", label: "极速模式" },
  { value: "deep", label: "深度模式" },
];

export default function WebSearchModal({
  open,
  onClose,
  onFeedback,
  onNotesChanged,
  onKnowledgeSaved,
}: WebSearchModalProps) {
  const [channelInfo, setChannelInfo] = useState<WebSearchChannelsResponse | null>(null);
  const [query, setQuery] = useState("");
  const [channel, setChannel] = useState("default");
  const [mode, setMode] = useState<WebSearchMode>("fast");
  const [loading, setLoading] = useState(false);
  const [result, setResult] = useState<WebSearchResponse | null>(null);
  const [saved, setSaved] = useState<SavedReportResult | null>(null);
  const [saving, setSaving] = useState(false);
  const [pinning, setPinning] = useState(false);

  const [tab, setTab] = useState<"search" | "compare">("search");
  const [compareUrls, setCompareUrls] = useState("");
  const [compareFocus, setCompareFocus] = useState("");
  const [compareLoading, setCompareLoading] = useState(false);
  const [compareResult, setCompareResult] = useState<WebCompareResponse | null>(null);
  const [compareSaved, setCompareSaved] = useState<SavedReportResult | null>(null);
  const [compareSaving, setCompareSaving] = useState(false);
  const [comparePinning, setComparePinning] = useState(false);

  const loadChannels = useCallback(async () => {
    try {
      const info = await fetchWebChannels();
      setChannelInfo(info);
      if (info.channels.length > 0) {
        setChannel((current) =>
          info.channels.some((item) => item.name === current)
            ? current
            : info.channels[0].name,
        );
      }
    } catch (error) {
      onFeedback(errorMessage(error));
    }
  }, [onFeedback]);

  useEffect(() => {
    if (open) {
      void loadChannels();
    }
  }, [open, loadChannels]);

  if (!open) {
    return null;
  }

  const channels = channelInfo?.channels?.length
    ? channelInfo.channels
    : FALLBACK_CHANNELS;
  const modes = channelInfo?.modes?.length ? channelInfo.modes : FALLBACK_MODES;
  const reportTitle = result
    ? result.query.trim().slice(0, 60) || "联网调研报告"
    : "联网调研报告";
  const compareTitle = compareFocus.trim().slice(0, 60) || "多网页对比";

  const handleSearch = async () => {
    const trimmed = query.trim();
    if (!trimmed) {
      onFeedback("请先输入联网搜索问题");
      return;
    }
    setLoading(true);
    setSaved(null);
    try {
      const response = await webSearch({
        query: trimmed,
        mode,
        channel,
        auto_save: false,
      });
      setResult(response);
      if (response.saved) {
        setSaved(response.saved);
      }
    } catch (error) {
      onFeedback(errorMessage(error));
    } finally {
      setLoading(false);
    }
  };

  const ensureSaved = async (): Promise<SavedReportResult | null> => {
    if (!result) {
      return null;
    }
    if (saved) {
      return saved;
    }
    const savedReport = await saveWebReport({
      title: reportTitle,
      query: result.query,
      content: result.answer,
      mode: result.mode,
      channel: result.channel,
      sources: result.sources,
    });
    setSaved(savedReport);
    onKnowledgeSaved();
    return savedReport;
  };

  const handleSave = async () => {
    if (!result || saving) {
      return;
    }
    setSaving(true);
    try {
      const savedReport = await ensureSaved();
      if (savedReport) {
        onFeedback(`已存入知识库：${savedReport.filename}`);
      }
    } catch (error) {
      onFeedback(errorMessage(error));
    } finally {
      setSaving(false);
    }
  };

  const handlePin = async () => {
    if (!result || pinning) {
      return;
    }
    setPinning(true);
    try {
      await ensureSaved();
      const note = await createNote({
        title: reportTitle,
        content: result.answer,
        is_pinned: true,
        source: "web_search",
      });
      await openPinWindow(note.id);
      await onNotesChanged();
      onFeedback("已存入知识库并钉在桌面");
    } catch (error) {
      onFeedback(errorMessage(error));
    } finally {
      setPinning(false);
    }
  };

  const openPinWindow = async (noteId: number) => {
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
  };

  const parseCompareUrls = (): string[] =>
    compareUrls
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter(Boolean);

  const handleCompare = async () => {
    const urls = parseCompareUrls();
    if (urls.length < 2 || urls.length > 5) {
      onFeedback("请提供 2~5 个合法 URL（每行一个）");
      return;
    }
    setCompareLoading(true);
    setCompareSaved(null);
    try {
      const response = await webCompare({
        urls,
        focus: compareFocus.trim(),
        auto_save: false,
      });
      setCompareResult(response);
      if (response.saved) {
        setCompareSaved(response.saved);
      }
    } catch (error) {
      onFeedback(errorMessage(error));
    } finally {
      setCompareLoading(false);
    }
  };

  const ensureCompareSaved = async (): Promise<SavedReportResult | null> => {
    if (!compareResult) {
      return null;
    }
    if (compareSaved) {
      return compareSaved;
    }
    const savedReport = await saveWebCompare({
      title: compareTitle,
      focus: compareResult.focus,
      content: compareResult.answer,
      urls: compareResult.urls,
      pages: compareResult.pages,
    });
    setCompareSaved(savedReport);
    onKnowledgeSaved();
    return savedReport;
  };

  const handleCompareSave = async () => {
    if (!compareResult || compareSaving) {
      return;
    }
    setCompareSaving(true);
    try {
      const savedReport = await ensureCompareSaved();
      if (savedReport) {
        onFeedback(`已存入知识库：${savedReport.filename}`);
      }
    } catch (error) {
      onFeedback(errorMessage(error));
    } finally {
      setCompareSaving(false);
    }
  };

  const handleComparePin = async () => {
    if (!compareResult || comparePinning) {
      return;
    }
    setComparePinning(true);
    try {
      await ensureCompareSaved();
      const note = await createNote({
        title: compareTitle,
        content: compareResult.answer,
        is_pinned: true,
        source: "web_compare",
      });
      await openPinWindow(note.id);
      await onNotesChanged();
      onFeedback("已存入知识库并钉在桌面");
    } catch (error) {
      onFeedback(errorMessage(error));
    } finally {
      setComparePinning(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-[rgba(28,31,35,0.18)] p-4">
      <div className="flex max-h-[84vh] min-h-0 w-full max-w-[720px] flex-col overflow-hidden rounded border border-line bg-canvas">
        <div className="flex shrink-0 items-center justify-between border-b border-line bg-card px-4 py-3">
          <div>
            <p className="font-mono text-[10px] uppercase tracking-widest text-accent">
              Web Search / Channel Filter
            </p>
            <h2 className="text-sm font-semibold text-ink">联网搜索</h2>
          </div>
          <div className="flex items-center gap-2">
            <div className="flex items-center gap-1">
              <button
                type="button"
                onClick={() => setTab("search")}
                className={`rounded border px-2 py-1 text-[11px] ${
                  tab === "search"
                    ? "border-accent bg-inset font-medium text-accent"
                    : "border-line bg-card text-muted hover:border-accent hover:text-ink"
                }`}
              >
                联网搜索
              </button>
              <button
                type="button"
                onClick={() => setTab("compare")}
                className={`rounded border px-2 py-1 text-[11px] ${
                  tab === "compare"
                    ? "border-accent bg-inset font-medium text-accent"
                    : "border-line bg-card text-muted hover:border-accent hover:text-ink"
                }`}
              >
                多页对比
              </button>
            </div>
            <button
              type="button"
              onClick={onClose}
              className="rounded border border-line bg-card px-2 py-1 text-[11px] text-ink hover:border-accent"
            >
              关闭
            </button>
          </div>
        </div>

        {tab === "search" ? (
          <>
        <div className="shrink-0 space-y-2 border-b border-line bg-card px-4 py-3">
          <div className="flex gap-2">
            <input
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter" && !event.nativeEvent.isComposing) {
                  void handleSearch();
                }
              }}
              placeholder="输入问题，例如：Python 3.13 有哪些性能改进"
              className="h-8 min-w-0 flex-1 rounded border border-line bg-inset px-2.5 text-xs text-ink outline-none placeholder:text-muted focus:border-accent"
            />
            <button
              type="button"
              disabled={loading}
              onClick={() => void handleSearch()}
              className="h-8 shrink-0 rounded border border-accent bg-accent px-3 text-xs font-medium text-card hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-60"
            >
              {loading ? "检索中…" : "搜索"}
            </button>
          </div>

          <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5">
            <div className="flex items-center gap-1">
              <span className="font-mono text-[10px] text-muted">频道</span>
              {channels.map((item) => (
                <button
                  key={item.name}
                  type="button"
                  onClick={() => setChannel(item.name)}
                  className={`rounded border px-2 py-0.5 text-[11px] ${
                    channel === item.name
                      ? "border-accent bg-inset font-medium text-accent"
                      : "border-line bg-card text-muted hover:border-accent hover:text-ink"
                  }`}
                >
                  {item.label}
                </button>
              ))}
            </div>
            <div className="flex items-center gap-1">
              <span className="font-mono text-[10px] text-muted">模式</span>
              {modes.map((item) => (
                <button
                  key={item.value}
                  type="button"
                  onClick={() => setMode(item.value)}
                  className={`rounded border px-2 py-0.5 text-[11px] ${
                    mode === item.value
                      ? "border-accent bg-inset font-medium text-accent"
                      : "border-line bg-card text-muted hover:border-accent hover:text-ink"
                  }`}
                >
                  {item.label}
                </button>
              ))}
            </div>
          </div>

          {channelInfo ? (
            <div className="flex flex-wrap gap-x-3 font-mono text-[10px] text-muted">
              <span>provider: {channelInfo.provider}</span>
              {!channelInfo.provider_configured ? (
                <span className="text-danger">检索 Key 未配置</span>
              ) : null}
              {!channelInfo.llm_configured ? (
                <span className="text-accent">LLM 未配置 · 将降级返回摘录</span>
              ) : null}
            </div>
          ) : null}
        </div>

        {result ? (
          <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-line bg-card px-4 py-2">
            <span className="font-mono text-[10px] text-muted">
              {result.channel_label} · {result.mode === "deep" ? "深度" : "极速"} ·{" "}
              {result.sources.length} 个来源 · {Math.round(result.duration_ms)}ms
            </span>
            <div className="flex shrink-0 items-center gap-1.5">
              <button
                type="button"
                disabled={saving || pinning}
                onClick={() => void handleSave()}
                className="rounded border border-line bg-card px-2 py-1 text-[11px] text-ink hover:border-accent disabled:cursor-not-allowed disabled:opacity-50"
              >
                {saving ? "保存中…" : saved ? "已存入知识库" : "存入知识库"}
              </button>
              <button
                type="button"
                disabled={saving || pinning}
                onClick={() => void handlePin()}
                className="rounded border border-accent bg-accent px-2 py-1 text-[11px] font-medium text-card hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-50"
              >
                {pinning ? "处理中…" : "钉在桌面"}
              </button>
            </div>
          </div>
        ) : null}

        <div className="thin-scrollbar min-h-0 flex-1 space-y-3 overflow-y-auto p-4">
          {!result ? (
            <p className="rounded border border-dashed border-line bg-card px-3 py-8 text-center text-xs text-muted">
              {loading
                ? "正在检索并整理来源…"
                : "输入问题后选择频道与模式；极速模式只读摘要，深度模式会并发抓取正文"}
            </p>
          ) : (
            <>
              {result.degraded_no_llm ? (
                <div className="rounded border border-accent bg-card px-3 py-2 text-[11px] text-accent">
                  {result.notice || "未配置 fast_text API Key，已降级返回清洗后的来源摘录"}
                </div>
              ) : null}

              {result.rewritten_queries.length > 0 ? (
                <p className="font-mono text-[10px] text-muted">
                  英文检索词：{result.rewritten_queries.join(" · ")}
                </p>
              ) : null}

              {saved ? (
                <p className="truncate font-mono text-[10px] text-muted" title={saved.path}>
                  已落盘：{saved.filename}
                </p>
              ) : null}

              <div className="whitespace-pre-wrap break-words rounded border border-line bg-card p-3 text-xs leading-relaxed text-ink">
                {result.answer}
              </div>

              {result.sources.length > 0 ? (
                <div className="space-y-1.5">
                  <p className="font-mono text-[10px] uppercase tracking-widest text-muted">
                    来源列表
                  </p>
                  <ul className="space-y-1.5">
                    {result.sources.map((source) => (
                      <li
                        key={`${source.index}-${source.url}`}
                        className="rounded border border-line bg-card px-3 py-2"
                      >
                        <div className="flex items-start gap-2">
                          <span className="shrink-0 rounded border border-accent px-1 font-mono text-[10px] text-accent">
                            {source.index}
                          </span>
                          <div className="min-w-0 flex-1">
                            <div className="flex items-center gap-2">
                              <a
                                href={source.url}
                                target="_blank"
                                rel="noreferrer"
                                className="truncate text-xs font-medium text-ink hover:text-accent hover:underline"
                                title={source.url}
                              >
                                {source.title}
                              </a>
                              <span className="shrink-0 font-mono text-[10px] text-muted">
                                {source.domain}
                              </span>
                              {source.fetched ? (
                                <span className="shrink-0 rounded border border-line bg-inset px-1 font-mono text-[10px] text-muted">
                                  正文
                                </span>
                              ) : null}
                            </div>
                            {source.excerpt || source.snippet ? (
                              <p className="mt-1 line-clamp-2 break-all text-[11px] text-muted">
                                {source.excerpt || source.snippet}
                              </p>
                            ) : null}
                          </div>
                        </div>
                      </li>
                    ))}
                  </ul>
                </div>
              ) : null}
            </>
          )}
        </div>
          </>
        ) : (
          <>
            <div className="shrink-0 space-y-2 border-b border-line bg-card px-4 py-3">
              <textarea
                value={compareUrls}
                onChange={(event) => setCompareUrls(event.target.value)}
                rows={3}
                placeholder={"每行粘贴一个网页 URL（2~5 条）\nhttps://example.com/a\nhttps://example.com/b"}
                className="thin-scrollbar w-full resize-none rounded border border-line bg-inset px-2.5 py-2 font-mono text-[11px] text-ink outline-none placeholder:text-muted focus:border-accent"
              />
              <div className="flex gap-2">
                <input
                  value={compareFocus}
                  onChange={(event) => setCompareFocus(event.target.value)}
                  placeholder="可选关注维度，例如：核心参数与优缺点"
                  className="h-8 min-w-0 flex-1 rounded border border-line bg-inset px-2.5 text-xs text-ink outline-none placeholder:text-muted focus:border-accent"
                />
                <button
                  type="button"
                  disabled={compareLoading}
                  onClick={() => void handleCompare()}
                  className="h-8 shrink-0 rounded border border-accent bg-accent px-3 text-xs font-medium text-card hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-60"
                >
                  {compareLoading ? "对比中…" : "开始对比"}
                </button>
              </div>
              {channelInfo ? (
                <p className="font-mono text-[10px] text-muted">
                  单页抓取超时 {channelInfo.fetch_timeout_s}s ·{" "}
                  {channelInfo.llm_configured
                    ? "LLM 已就绪"
                    : "LLM 未配置 · 将降级返回各页摘录"}
                </p>
              ) : null}
            </div>

            {compareResult ? (
              <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-line bg-card px-4 py-2">
                <span className="font-mono text-[10px] text-muted">
                  {compareResult.pages.filter((page) => page.fetched).length}/
                  {compareResult.pages.length} 页成功 ·{" "}
                  {Math.round(compareResult.duration_ms)}ms
                </span>
                <div className="flex shrink-0 items-center gap-1.5">
                  <button
                    type="button"
                    disabled={compareSaving || comparePinning}
                    onClick={() => void handleCompareSave()}
                    className="rounded border border-line bg-card px-2 py-1 text-[11px] text-ink hover:border-accent disabled:cursor-not-allowed disabled:opacity-50"
                  >
                    {compareSaving
                      ? "保存中…"
                      : compareSaved
                        ? "已存入知识库"
                        : "存入知识库"}
                  </button>
                  <button
                    type="button"
                    disabled={compareSaving || comparePinning}
                    onClick={() => void handleComparePin()}
                    className="rounded border border-accent bg-accent px-2 py-1 text-[11px] font-medium text-card hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-50"
                  >
                    {comparePinning ? "处理中…" : "钉在桌面"}
                  </button>
                </div>
              </div>
            ) : null}

            <div className="thin-scrollbar min-h-0 flex-1 space-y-3 overflow-y-auto p-4">
              {!compareResult ? (
                <p className="rounded border border-dashed border-line bg-card px-3 py-8 text-center text-xs text-muted">
                  {compareLoading
                    ? "正在并行抓取各页正文并提纯对比…"
                    : "贴入 2~5 个 URL，可选填写关注维度；单页失败或超时不会中断整体对比"}
                </p>
              ) : (
                <>
                  {compareResult.degraded_no_llm || compareResult.notice ? (
                    <div className="rounded border border-accent bg-card px-3 py-2 text-[11px] text-accent">
                      {compareResult.notice ||
                        "未配置 fast_text API Key，已降级返回各页清洗后的纯文本摘录"}
                    </div>
                  ) : null}

                  {compareSaved ? (
                    <p
                      className="truncate font-mono text-[10px] text-muted"
                      title={compareSaved.path}
                    >
                      已落盘：{compareSaved.filename}
                    </p>
                  ) : null}

                  <div className="whitespace-pre-wrap break-words rounded border border-line bg-card p-3 text-xs leading-relaxed text-ink">
                    {compareResult.answer}
                  </div>

                  <div className="min-w-0 space-y-1.5">
                    <p className="font-mono text-[10px] uppercase tracking-widest text-muted">
                      页面抓取情况
                    </p>
                    <ul className="space-y-1.5">
                      {compareResult.pages.map((page) => (
                        <li
                          key={`${page.index}-${page.url}`}
                          className="shrink-0 rounded border border-line bg-card px-3 py-2"
                        >
                          <div className="flex items-start gap-2">
                            <span className="shrink-0 rounded border border-accent px-1 font-mono text-[10px] text-accent">
                              {page.index}
                            </span>
                            <div className="min-w-0 flex-1">
                              <div className="flex min-w-0 items-center gap-2">
                                <a
                                  href={page.url}
                                  target="_blank"
                                  rel="noreferrer"
                                  className="truncate text-xs font-medium text-ink hover:text-accent hover:underline"
                                  title={page.url}
                                >
                                  {page.title || page.domain}
                                </a>
                                <span className="shrink-0 font-mono text-[10px] text-muted">
                                  {page.domain}
                                </span>
                                {page.fetched ? (
                                  <span className="shrink-0 rounded border border-line bg-inset px-1 font-mono text-[10px] text-muted">
                                    正文
                                  </span>
                                ) : null}
                              </div>
                              {!page.fetched ? (
                                <p className="mt-1 break-all text-[11px] text-danger">
                                  {page.error || "抓取失败"}
                                </p>
                              ) : null}
                            </div>
                          </div>
                        </li>
                      ))}
                    </ul>
                  </div>
                </>
              )}
            </div>
          </>
        )}
      </div>
    </div>
  );
}
