import type {
  ClipboardCleanResult,
  ClipboardEntry,
  ClipboardIngestResult,
  ClipboardStatus,
  CondaEnv,
  ConflictDetail,
  ImportTxtResult,
  KnowledgeDoc,
  KnowledgeScanStats,
  LaunchAction,
  LaunchResult,
  Note,
  PluginsStatus,
  Project,
  SavedReportResult,
  ScanStats,
  ScreenshotMode,
  ScreenshotTriggerResult,
  SearchResponse,
  Slot,
  SyncResponse,
  VoiceConfigResult,
  VoiceStyle,
  WebComparePage,
  WebCompareResponse,
  WebSearchChannelsResponse,
  WebSearchMode,
  WebSearchResponse,
  WebSearchSource,
} from "./types";

export class ApiError extends Error {
  status: number;
  detail: unknown;

  constructor(status: number, detail: unknown) {
    super(typeof detail === "string" ? detail : `请求失败 (${status})`);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const headers: HeadersInit = {
    ...(init?.body ? { "Content-Type": "application/json" } : {}),
    ...(init?.headers ?? {}),
  };
  const response = await fetch(path, { ...init, headers });
  const text = await response.text();
  let data: unknown = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = text;
    }
  }
  if (!response.ok) {
    const detail =
      data && typeof data === "object" && "detail" in data
        ? (data as { detail: unknown }).detail
        : data;
    throw new ApiError(response.status, detail ?? response.statusText);
  }
  return data as T;
}

export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    if (typeof error.detail === "string") {
      return error.detail;
    }
    if (error.detail && typeof error.detail === "object" && "message" in error.detail) {
      const message = (error.detail as { message?: unknown }).message;
      if (typeof message === "string") {
        return message;
      }
    }
  }
  if (error instanceof Error) {
    return error.message;
  }
  return "未知错误";
}

export function extractConflictDetail(error: unknown): ConflictDetail | null {
  if (
    error instanceof ApiError &&
    error.status === 409 &&
    error.detail &&
    typeof error.detail === "object"
  ) {
    const detail = error.detail as Partial<ConflictDetail>;
    if (typeof detail.message === "string" && Array.isArray(detail.slots)) {
      return detail as ConflictDetail;
    }
  }
  return null;
}

export function fetchSlots(): Promise<Slot[]> {
  return request<Slot[]>("/api/slots");
}

export function promoteProject(
  project_id: number,
  mode: "replace" | "merge",
  target_slot?: number,
): Promise<Record<string, unknown>> {
  return request<Record<string, unknown>>("/api/slots/promote", {
    method: "POST",
    body: JSON.stringify({
      project_id,
      mode,
      ...(target_slot !== undefined ? { target_slot } : {}),
    }),
  });
}

export function demoteProject(project_id: number): Promise<{ ok: boolean; project: Project }> {
  return request<{ ok: boolean; project: Project }>("/api/slots/demote", {
    method: "POST",
    body: JSON.stringify({ project_id }),
  });
}

export function updateProject(
  project_id: number,
  payload: Partial<Pick<Project, "name" | "conda_env" | "anchor_note" | "port" | "start_cmd" | "tags" | "git_branch">>,
): Promise<Project> {
  return request<Project>(`/api/projects/${project_id}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function scanProjects(): Promise<ScanStats> {
  return request<ScanStats>("/api/projects/scan", { method: "POST" });
}

export function syncAll(): Promise<SyncResponse> {
  return request<SyncResponse>("/api/sync", { method: "POST" });
}

export function fetchProjects(status?: string): Promise<Project[]> {
  const query = status ? `?status=${encodeURIComponent(status)}` : "";
  return request<Project[]>(`/api/projects${query}`);
}

export function searchEntities(
  q: string,
  signal?: AbortSignal,
  scope?: "all" | "workspace" | "knowledge",
): Promise<SearchResponse> {
  const params = new URLSearchParams({ q });
  if (scope) {
    params.set("scope", scope);
  }
  return request<SearchResponse>(`/api/search?${params.toString()}`, { signal });
}

export function scanKnowledge(): Promise<KnowledgeScanStats> {
  return request<KnowledgeScanStats>("/api/knowledge/scan", { method: "POST" });
}

export function fetchKnowledgeDocs(
  doc_type?: string,
  limit = 50,
): Promise<KnowledgeDoc[]> {
  const params = new URLSearchParams({ limit: String(limit) });
  if (doc_type) {
    params.set("doc_type", doc_type);
  }
  return request<KnowledgeDoc[]>(`/api/knowledge/docs?${params.toString()}`);
}

export function openKnowledgeDoc(
  doc_id: number,
): Promise<{ ok: boolean; doc_id: number; path: string }> {
  return request<{ ok: boolean; doc_id: number; path: string }>(
    `/api/knowledge/open/${doc_id}`,
    { method: "POST" },
  );
}

export function deleteKnowledgeDoc(
  doc_id: number,
  deleteFile = false,
): Promise<{ ok: boolean; deleted_id: number; file_deleted: boolean }> {
  const query = deleteFile ? "?delete_file=true" : "";
  return request<{ ok: boolean; deleted_id: number; file_deleted: boolean }>(
    `/api/knowledge/docs/${doc_id}${query}`,
    { method: "DELETE" },
  );
}

export function fetchNotes(): Promise<Note[]> {
  return request<Note[]>("/api/notes");
}

export function fetchNote(note_id: number): Promise<Note> {
  return request<Note>(`/api/notes/${note_id}`);
}

export function createNote(payload: {
  content: string;
  title?: string;
  project_id?: number | null;
  is_pinned?: boolean;
  source?: string;
}): Promise<Note> {
  return request<Note>("/api/notes", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function updateNote(
  note_id: number,
  payload: Partial<Pick<Note, "title" | "content" | "is_pinned" | "project_id">>,
): Promise<Note> {
  return request<Note>(`/api/notes/${note_id}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function deleteNote(note_id: number): Promise<{ ok: boolean; deleted_id: number }> {
  return request<{ ok: boolean; deleted_id: number }>(`/api/notes/${note_id}`, {
    method: "DELETE",
  });
}

export function importTxt(paths: string[], project_id?: number): Promise<ImportTxtResult> {
  return request<ImportTxtResult>("/api/notes/import-txt", {
    method: "POST",
    body: JSON.stringify({
      paths,
      ...(project_id !== undefined ? { project_id } : {}),
    }),
  });
}

export function launchProject(
  project_id: number,
  action: LaunchAction,
): Promise<LaunchResult> {
  return request<LaunchResult>(`/api/launch/${project_id}`, {
    method: "POST",
    body: JSON.stringify({ action }),
  });
}

export function fetchCondaEnvs(): Promise<CondaEnv[]> {
  return request<CondaEnv[]>("/api/conda/envs");
}

export function fetchClipboardHistory(limit = 100): Promise<ClipboardEntry[]> {
  return request<ClipboardEntry[]>(`/api/clipboard/history?limit=${limit}`);
}

export function fetchClipboardEntry(entry_id: number): Promise<ClipboardEntry> {
  return request<ClipboardEntry>(`/api/clipboard/history/${entry_id}`);
}

export function ingestClipboard(content: string): Promise<ClipboardIngestResult> {
  return request<ClipboardIngestResult>("/api/clipboard/ingest", {
    method: "POST",
    body: JSON.stringify({ content }),
  });
}

export function cleanClipboard(content: string): Promise<ClipboardCleanResult> {
  return request<ClipboardCleanResult>("/api/clipboard/clean", {
    method: "POST",
    body: JSON.stringify({ content }),
  });
}

export function deleteClipboardEntry(
  entry_id: number,
): Promise<{ ok: boolean; deleted_id: number }> {
  return request<{ ok: boolean; deleted_id: number }>(
    `/api/clipboard/history/${entry_id}`,
    { method: "DELETE" },
  );
}

export function clearClipboardHistory(): Promise<{ ok: boolean; deleted: number }> {
  return request<{ ok: boolean; deleted: number }>("/api/clipboard/history", {
    method: "DELETE",
  });
}

export function fetchClipboardStatus(): Promise<ClipboardStatus> {
  return request<ClipboardStatus>("/api/clipboard/status");
}

export function fetchPluginsStatus(): Promise<PluginsStatus> {
  return request<PluginsStatus>("/api/plugins/status");
}

export function triggerScreenshot(mode?: ScreenshotMode): Promise<ScreenshotTriggerResult> {
  return request<ScreenshotTriggerResult>("/api/plugins/screenshot/trigger", {
    method: "POST",
    body: JSON.stringify(mode ? { mode } : {}),
  });
}

export function setScreenshotMode(
  mode: ScreenshotMode,
): Promise<{ ok: boolean; mode: ScreenshotMode }> {
  return request<{ ok: boolean; mode: ScreenshotMode }>("/api/plugins/screenshot/config", {
    method: "POST",
    body: JSON.stringify({ mode }),
  });
}

export function setVoiceConfig(payload: {
  style?: VoiceStyle;
  polish_enabled?: boolean;
}): Promise<VoiceConfigResult> {
  return request<VoiceConfigResult>("/api/plugins/voice/config", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function fetchWebChannels(): Promise<WebSearchChannelsResponse> {
  return request<WebSearchChannelsResponse>("/api/web/channels");
}

export function webSearch(payload: {
  query: string;
  mode: WebSearchMode;
  channel: string;
  auto_save?: boolean;
}): Promise<WebSearchResponse> {
  return request<WebSearchResponse>("/api/web/search", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function saveWebReport(payload: {
  title: string;
  query: string;
  content: string;
  mode: WebSearchMode;
  channel: string;
  sources: WebSearchSource[];
}): Promise<SavedReportResult> {
  return request<SavedReportResult>("/api/knowledge/save-report", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function webCompare(payload: {
  urls: string[];
  focus?: string;
  auto_save?: boolean;
}): Promise<WebCompareResponse> {
  return request<WebCompareResponse>("/api/web/compare", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function saveWebCompare(payload: {
  title: string;
  focus: string;
  content: string;
  urls: string[];
  pages: WebComparePage[];
}): Promise<SavedReportResult> {
  return request<SavedReportResult>("/api/knowledge/save-compare", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}
