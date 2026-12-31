export interface SubAction {
  project_id: number;
  name: string;
  path: string;
}

export interface Project {
  id: number;
  name: string;
  path: string;
  conda_env: string;
  status: "active" | "cold" | "archived";
  slot_index: number | null;
  anchor_note: string;
  port: number | null;
  start_cmd: string;
  sub_actions: SubAction[];
  tags: string;
  git_branch: string;
  git_dirty: number;
  last_active_at: string | null;
  updated_at: string;
}

export interface Slot {
  slot_index: number;
  project: Project | null;
  port_alive: boolean;
}

export interface SlotSummary {
  slot_index: number;
  project_id: number | null;
  name: string | null;
  path: string | null;
}

export interface ConflictDetail {
  message: string;
  slots: SlotSummary[];
}

export interface Note {
  id: number;
  project_id: number | null;
  title: string;
  content: string;
  is_pinned: boolean;
  source: string;
  created_at: string;
  updated_at: string;
}

export interface SearchResult {
  entity_type: "project" | "note" | "file" | "conda" | "clipboard" | "doc_chunk";
  entity_id: string;
  title: string;
  snippet: string;
  doc_id?: number;
  locator?: string;
  doc_type?: string;
}

export type KnowledgeDocType = "local_doc" | "web_report" | "web_compare";

export interface KnowledgeDoc {
  id: number;
  doc_type: KnowledgeDocType;
  title: string;
  path: string;
  source_meta: Record<string, unknown>;
  mtime: number;
  file_size: number;
  chunk_count: number;
  updated_at: string;
  exists: boolean;
}

export interface KnowledgeScanStats {
  added: number;
  updated: number;
  skipped: number;
  removed: number;
  chunks_indexed: number;
  failed: number;
  duration_ms: number;
  disabled?: boolean;
}

export type WebSearchMode = "fast" | "deep";

export interface WebSearchChannel {
  name: string;
  label: string;
  rewrite_en: boolean;
  include_domains: string[];
  exclude_domains: string[];
}

export interface WebSearchChannelsResponse {
  enabled: boolean;
  provider: string;
  provider_configured: boolean;
  llm_configured: boolean;
  fetch_timeout_s: number;
  max_fetch_pages: number;
  channels: WebSearchChannel[];
  modes: { value: WebSearchMode; label: string }[];
}

export interface WebSearchSource {
  index: number;
  title: string;
  url: string;
  domain: string;
  snippet: string;
  excerpt?: string;
  fetched?: boolean;
}

export interface SavedReportResult {
  ok: boolean;
  doc_id: number;
  doc_type: string;
  title: string;
  path: string;
  filename: string;
  chunk_count: number;
  file_size: number;
}

export interface WebSearchResponse {
  query: string;
  mode: WebSearchMode;
  channel: string;
  channel_label: string;
  provider: string;
  rewritten_queries: string[];
  degraded_no_llm: boolean;
  notice: string;
  answer: string;
  sources: WebSearchSource[];
  saved: SavedReportResult | null;
  duration_ms: number;
}

export interface WebComparePage {
  index: number;
  url: string;
  domain: string;
  title: string;
  fetched: boolean;
  error: string | null;
  excerpt: string;
}

export interface WebCompareResponse {
  urls: string[];
  focus: string;
  degraded_no_llm: boolean;
  notice: string;
  answer: string;
  pages: WebComparePage[];
  saved: SavedReportResult | null;
  duration_ms: number;
}

export type ClipboardContentType = "text" | "url" | "json";

export interface ClipboardEntry {
  id: number;
  content: string;
  content_hash: string;
  content_type: ClipboardContentType;
  cleaned: boolean;
  created_at: string;
}

export interface ClipboardIngestResult extends ClipboardEntry {
  deduplicated: boolean;
  changed: boolean;
}

export interface ClipboardCleanResult {
  content: string;
  content_type: ClipboardContentType;
  changed: boolean;
}

export interface ClipboardStatus {
  enabled: boolean;
  poll_interval_ms: number;
  max_history: number;
  auto_clean_url: boolean;
  hotkey_clean_paste: string;
  history_count: number;
  watcher_running: boolean;
}

export interface SearchResponse {
  query: string;
  mode: string;
  results: SearchResult[];
}

export interface ScanStats {
  projects_scanned: number;
  projects_created: number;
  projects_updated: number;
  files_indexed: number;
  files_skipped: number;
  files_removed: number;
  conda_envs: number;
}

export interface SyncResponse {
  projects: ScanStats;
  knowledge: KnowledgeScanStats;
}

export interface ImportTxtResult {
  imported: number;
  notes: Note[];
}

export interface CondaEnv {
  name: string;
  path: string;
  is_orphan: boolean;
  last_scanned_at: string;
}

export type LaunchAction = "terminal" | "editor" | "start_cmd";

export interface LaunchResult {
  ok: boolean;
  action: LaunchAction;
  terminal?: string;
  editor?: string;
  command?: string[];
}

export type ScreenshotMode = "auto" | "ocr" | "table" | "explain_zh";

export interface LLMPoolEndpointStatus {
  name: string;
  base_url: string;
  model: string;
  timeout_s: number;
  configured: boolean;
  api_key_configured: boolean;
  extra_params: Record<string, unknown>;
  cooling_down: boolean;
  cooldown_remaining_s: number;
}

export interface LLMPoolInfo {
  name: string;
  strategy: string;
  cooldown_s: number;
  strip_think_tags: boolean;
  endpoint_count: number;
  configured_count: number;
  endpoints: LLMPoolEndpointStatus[];
}

export interface LLMServiceStatus {
  configured: boolean;
  api_key_configured: boolean;
  base_url: string;
  model: string;
  timeout_s: number;
  proxy_enabled: boolean;
  pool?: LLMPoolInfo;
}

export interface ScreenshotPluginStatus {
  enabled: boolean;
  mode: ScreenshotMode;
  default_mode: string;
  hotkey_capture: string;
  modes: ScreenshotMode[];
  mode_labels: Record<ScreenshotMode, string>;
  vision_configured: boolean;
  vision: LLMServiceStatus;
}

export type VoiceStyle = "clean" | "en" | "bullet";

export interface VoicePluginStatus {
  enabled: boolean;
  hotkey_record: string;
  trigger_mode: string;
  max_duration_s: number;
  min_duration_ms: number;
  polish_enabled: boolean;
  default_style: string;
  style: VoiceStyle;
  styles: VoiceStyle[];
  style_labels: Record<VoiceStyle, string>;
  auto_paste: boolean;
  stt_configured: boolean;
  polish_configured: boolean;
}

export interface VoiceConfigResult {
  ok: boolean;
  style: VoiceStyle;
  polish_enabled: boolean;
}

export interface PluginsStatus {
  screenshot: ScreenshotPluginStatus;
  voice: VoicePluginStatus;
}

export interface ScreenshotTriggerResult {
  ok: boolean;
  cancelled?: boolean;
  mode: ScreenshotMode;
  error?: string;
  content?: string;
  title?: string;
  note?: Note;
  clipboard_written?: boolean;
  duration_ms?: number;
}
