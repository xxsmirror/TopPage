import { useCallback, useEffect, useState } from "react";

import {
  deleteKnowledgeDoc,
  errorMessage,
  fetchCondaEnvs,
  fetchKnowledgeDocs,
  fetchProjects,
  launchProject,
  openKnowledgeDoc,
  scanKnowledge,
  updateProject,
} from "../api";
import type { CondaEnv, KnowledgeDoc, LaunchAction, Project } from "../types";
import PipelineSettings from "./PipelineSettings";

const DOC_TYPE_LABEL: Record<KnowledgeDoc["doc_type"], string> = {
  local_doc: "本地文档",
  web_report: "调研报告",
  web_compare: "网页对比",
};

interface ColdDrawerProps {
  open: boolean;
  refreshSignal: number;
  onClose: () => void;
  onPromote: (projectId: number, projectName: string) => Promise<boolean>;
  onNotesChanged: () => void | Promise<void>;
  onFeedback: (message: string) => void;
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

interface ColdProjectRowProps {
  project: Project;
  onFeedback: (message: string) => void;
  onPromote: (projectId: number, projectName: string) => Promise<boolean>;
  onReload: () => void;
}

function ColdProjectRow({
  project,
  onFeedback,
  onPromote,
  onReload,
}: ColdProjectRowProps) {
  const [condaEnv, setCondaEnv] = useState(project.conda_env);
  const [port, setPort] = useState(project.port !== null ? String(project.port) : "");
  const [startCmd, setStartCmd] = useState(project.start_cmd);
  const [saving, setSaving] = useState(false);
  const [launching, setLaunching] = useState<LaunchAction | null>(null);
  const [promoting, setPromoting] = useState(false);

  useEffect(() => {
    setCondaEnv(project.conda_env);
    setPort(project.port !== null ? String(project.port) : "");
    setStartCmd(project.start_cmd);
  }, [project.id, project.conda_env, project.port, project.start_cmd]);

  const handleSave = async () => {
    const trimmedPort = port.trim();
    let portValue: number | null = null;
    if (trimmedPort) {
      const parsed = Number(trimmedPort);
      if (!Number.isInteger(parsed) || parsed < 1 || parsed > 65535) {
        onFeedback("端口需为 1-65535 的整数");
        return;
      }
      portValue = parsed;
    }
    setSaving(true);
    try {
      await updateProject(project.id, {
        conda_env: condaEnv.trim(),
        port: portValue,
        start_cmd: startCmd.trim(),
      });
      onFeedback(`已保存「${project.name}」配置`);
      onReload();
    } catch (error) {
      onFeedback(errorMessage(error));
    } finally {
      setSaving(false);
    }
  };

  const handleLaunch = async (action: LaunchAction) => {
    setLaunching(action);
    try {
      await launchProject(project.id, action);
      onFeedback(
        action === "start_cmd"
          ? `已启动「${project.name}」`
          : `已为「${project.name}」拉起终端`,
      );
    } catch (error) {
      onFeedback(errorMessage(error));
    } finally {
      setLaunching(null);
    }
  };

  const handlePromote = async () => {
    setPromoting(true);
    try {
      const ok = await onPromote(project.id, project.name);
      if (ok) {
        onReload();
      }
    } finally {
      setPromoting(false);
    }
  };

  return (
    <li className="rounded border border-line bg-card p-3">
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <h3 className="truncate text-sm font-semibold text-ink" title={project.name}>
            {project.name}
          </h3>
          <p className="mt-0.5 truncate font-mono text-[10px] text-muted" title={project.path}>
            {project.path}
          </p>
        </div>
        <div className="flex shrink-0 flex-wrap justify-end gap-1">
          <button
            type="button"
            disabled={launching !== null}
            onClick={() => void handleLaunch("terminal")}
            className="rounded border border-line bg-card px-2 py-1 text-[11px] text-ink hover:border-accent disabled:cursor-not-allowed disabled:opacity-50"
          >
            {launching === "terminal" ? "拉起中…" : "终端"}
          </button>
          <button
            type="button"
            disabled={!project.start_cmd || launching !== null}
            title={project.start_cmd || "未配置 start_cmd"}
            onClick={() => void handleLaunch("start_cmd")}
            className={`rounded border px-2 py-1 text-[11px] ${
              project.start_cmd
                ? "border-accent bg-accent font-medium text-card hover:opacity-90"
                : "cursor-not-allowed border-line bg-inset text-muted opacity-60"
            } disabled:cursor-not-allowed disabled:opacity-60`}
          >
            {launching === "start_cmd" ? "启动中…" : "启动"}
          </button>
          <button
            type="button"
            disabled={promoting}
            onClick={() => void handlePromote()}
            className="rounded border border-line bg-card px-2 py-1 text-[11px] text-ink hover:border-accent disabled:cursor-not-allowed disabled:opacity-50"
          >
            {promoting ? "处理中…" : "放到前台"}
          </button>
        </div>
      </div>

      <div className="mt-2.5 grid grid-cols-2 gap-2">
        <label className="flex flex-col gap-1 text-[10px] text-muted">
          conda_env
          <input
            value={condaEnv}
            onChange={(event) => setCondaEnv(event.target.value)}
            placeholder="未绑定"
            className="h-7 rounded border border-line bg-inset px-2 font-mono text-[11px] text-ink outline-none placeholder:text-muted focus:border-accent"
          />
        </label>
        <label className="flex flex-col gap-1 text-[10px] text-muted">
          port
          <input
            value={port}
            onChange={(event) => setPort(event.target.value)}
            inputMode="numeric"
            placeholder="—"
            className="h-7 rounded border border-line bg-inset px-2 font-mono text-[11px] text-ink outline-none placeholder:text-muted focus:border-accent"
          />
        </label>
        <label className="col-span-2 flex flex-col gap-1 text-[10px] text-muted">
          start_cmd
          <input
            value={startCmd}
            onChange={(event) => setStartCmd(event.target.value)}
            placeholder="例如 npm run dev"
            className="h-7 rounded border border-line bg-inset px-2 font-mono text-[11px] text-ink outline-none placeholder:text-muted focus:border-accent"
          />
        </label>
      </div>

      <div className="mt-2 flex justify-end">
        <button
          type="button"
          disabled={saving}
          onClick={() => void handleSave()}
          className="rounded border border-line bg-inset px-2.5 py-1 text-[11px] text-ink hover:border-accent disabled:cursor-not-allowed disabled:opacity-50"
        >
          {saving ? "保存中…" : "保存配置"}
        </button>
      </div>
    </li>
  );
}

export default function ColdDrawer({
  open,
  refreshSignal,
  onClose,
  onPromote,
  onNotesChanged,
  onFeedback,
}: ColdDrawerProps) {
  const [tab, setTab] = useState<"projects" | "conda" | "knowledge" | "pipeline">(
    "projects",
  );
  const [coldProjects, setColdProjects] = useState<Project[]>([]);
  const [condaEnvs, setCondaEnvs] = useState<CondaEnv[]>([]);
  const [knowledgeDocs, setKnowledgeDocs] = useState<KnowledgeDoc[]>([]);
  const [docTypeFilter, setDocTypeFilter] = useState<"" | "local_doc" | "web_report">("");
  const [scanningKnowledge, setScanningKnowledge] = useState(false);
  const [knowledgeBusyId, setKnowledgeBusyId] = useState<number | null>(null);
  const [loading, setLoading] = useState(false);
  const [copiedEnv, setCopiedEnv] = useState<string | null>(null);

  const reload = useCallback(async () => {
    setLoading(true);
    try {
      const [projects, envs, docs] = await Promise.all([
        fetchProjects("cold"),
        fetchCondaEnvs(),
        fetchKnowledgeDocs(docTypeFilter || undefined),
      ]);
      setColdProjects(projects);
      setCondaEnvs(envs);
      setKnowledgeDocs(docs);
    } catch (error) {
      onFeedback(errorMessage(error));
    } finally {
      setLoading(false);
    }
  }, [docTypeFilter, onFeedback]);

  useEffect(() => {
    if (open) {
      void reload();
    }
  }, [open, refreshSignal, reload]);

  if (!open) {
    return null;
  }

  const handleCopyRemove = async (env: CondaEnv) => {
    const command = `conda env remove -n ${env.name} -y`;
    const ok = await copyText(command);
    if (ok) {
      setCopiedEnv(env.name);
      onFeedback(`已复制卸载命令：${command}`);
      window.setTimeout(() => {
        setCopiedEnv((current) => (current === env.name ? null : current));
      }, 1500);
    } else {
      onFeedback("复制失败");
    }
  };

  const handleScanKnowledge = async () => {
    setScanningKnowledge(true);
    try {
      const stats = await scanKnowledge();
      await reload();
      onFeedback(
        `知识库扫描完成：新增 ${stats.added} · 更新 ${stats.updated} · 跳过 ${stats.skipped} · 清理 ${stats.removed} · 分块 ${stats.chunks_indexed}（${Math.round(stats.duration_ms)}ms）`,
      );
    } catch (error) {
      onFeedback(errorMessage(error));
    } finally {
      setScanningKnowledge(false);
    }
  };

  const handleOpenDoc = async (doc: KnowledgeDoc) => {
    try {
      await openKnowledgeDoc(doc.id);
      onFeedback(`已打开「${doc.title}」`);
    } catch (error) {
      onFeedback(errorMessage(error));
    }
  };

  const handleDeleteDoc = async (doc: KnowledgeDoc) => {
    setKnowledgeBusyId(doc.id);
    try {
      await deleteKnowledgeDoc(doc.id);
      await reload();
      onFeedback(`已移除索引「${doc.title}」（原文件保留）`);
    } catch (error) {
      onFeedback(errorMessage(error));
    } finally {
      setKnowledgeBusyId(null);
    }
  };

  const orphanCount = condaEnvs.filter((env) => env.is_orphan).length;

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
              Cold Store / Knowledge / Pipeline
            </p>
            <h2 className="text-sm font-semibold text-ink">冷库 · 知识库 · 输入管道</h2>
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

        <div className="flex shrink-0 border-b border-line bg-card px-4">
          <button
            type="button"
            onClick={() => setTab("projects")}
            className={`border-b-2 px-3 py-2 text-xs ${
              tab === "projects"
                ? "border-accent font-semibold text-ink"
                : "border-transparent text-muted hover:text-ink"
            }`}
          >
            后台项目 <span className="font-mono text-[10px]">{coldProjects.length}</span>
          </button>
          <button
            type="button"
            onClick={() => setTab("conda")}
            className={`border-b-2 px-3 py-2 text-xs ${
              tab === "conda"
                ? "border-accent font-semibold text-ink"
                : "border-transparent text-muted hover:text-ink"
            }`}
          >
            Conda 环境{" "}
            <span className="font-mono text-[10px]">
              {condaEnvs.length}
              {orphanCount > 0 ? ` · 未绑定 ${orphanCount}` : ""}
            </span>
          </button>
          <button
            type="button"
            onClick={() => setTab("knowledge")}
            className={`border-b-2 px-3 py-2 text-xs ${
              tab === "knowledge"
                ? "border-accent font-semibold text-ink"
                : "border-transparent text-muted hover:text-ink"
            }`}
          >
            知识库 <span className="font-mono text-[10px]">{knowledgeDocs.length}</span>
          </button>
          <button
            type="button"
            onClick={() => setTab("pipeline")}
            className={`border-b-2 px-3 py-2 text-xs ${
              tab === "pipeline"
                ? "border-accent font-semibold text-ink"
                : "border-transparent text-muted hover:text-ink"
            }`}
          >
            输入管道
          </button>
        </div>

        <div className="thin-scrollbar min-h-0 flex-1 overflow-y-auto p-3">
          {tab === "projects" ? (
            coldProjects.length === 0 ? (
              <p className="rounded border border-dashed border-line bg-card px-3 py-6 text-center text-xs text-muted">
                {loading ? "载入中…" : "暂无后台项目，可点击顶部「刷新」发现项目"}
              </p>
            ) : (
              <ul className="space-y-2.5">
                {coldProjects.map((project) => (
                  <ColdProjectRow
                    key={project.id}
                    project={project}
                    onFeedback={onFeedback}
                    onPromote={onPromote}
                    onReload={() => void reload()}
                  />
                ))}
              </ul>
            )
          ) : tab === "conda" ? (
            condaEnvs.length === 0 ? (
              <p className="rounded border border-dashed border-line bg-card px-3 py-6 text-center text-xs text-muted">
                {loading ? "载入中…" : "尚未扫描到 Conda 环境，请先点击「扫描刷新」"}
              </p>
            ) : (
              <ul className="space-y-2">
                {condaEnvs.map((env) => (
                  <li
                    key={env.name}
                    className={`rounded border p-3 ${
                      env.is_orphan
                        ? "border-danger bg-card"
                        : "border-line bg-card"
                    }`}
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0">
                        <div className="flex items-center gap-2">
                          <span className="truncate font-mono text-xs font-semibold text-ink">
                            {env.name}
                          </span>
                          {env.is_orphan ? (
                            <span className="shrink-0 rounded border border-danger px-1 font-mono text-[10px] font-semibold text-danger">
                              未绑定
                            </span>
                          ) : (
                            <span className="shrink-0 rounded border border-line bg-inset px-1 font-mono text-[10px] text-muted">
                              已绑定
                            </span>
                          )}
                        </div>
                        <p
                          className="mt-1 truncate font-mono text-[10px] text-muted"
                          title={env.path}
                        >
                          {env.path}
                        </p>
                      </div>
                      {env.is_orphan ? (
                        <button
                          type="button"
                          onClick={() => void handleCopyRemove(env)}
                          title={`conda env remove -n ${env.name} -y`}
                          className="shrink-0 rounded border border-danger bg-card px-2 py-1 text-[11px] text-danger hover:bg-inset"
                        >
                          {copiedEnv === env.name ? "已复制" : "复制卸载命令"}
                        </button>
                      ) : null}
                    </div>
                  </li>
                ))}
              </ul>
            )
          ) : tab === "knowledge" ? (
            <div className="space-y-2.5">
              <div className="flex flex-wrap items-center justify-between gap-1.5 rounded border border-line bg-card px-3 py-2">
                <div className="flex items-center gap-1">
                  {(
                    [
                      { value: "", label: "全部" },
                      { value: "local_doc", label: "本地文档" },
                      { value: "web_report", label: "调研报告" },
                    ] as const
                  ).map((option) => (
                    <button
                      key={option.value}
                      type="button"
                      onClick={() => setDocTypeFilter(option.value)}
                      className={`rounded border px-2 py-1 text-[11px] ${
                        docTypeFilter === option.value
                          ? "border-accent bg-inset font-medium text-accent"
                          : "border-line bg-card text-muted hover:border-accent hover:text-ink"
                      }`}
                    >
                      {option.label}
                    </button>
                  ))}
                </div>
                <button
                  type="button"
                  disabled={scanningKnowledge}
                  onClick={() => void handleScanKnowledge()}
                  className="rounded border border-accent bg-accent px-2 py-1 text-[11px] font-medium text-card hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-60"
                >
                  {scanningKnowledge ? "扫描中…" : "扫描本地文档"}
                </button>
              </div>

              {knowledgeDocs.length === 0 ? (
                <p className="rounded border border-dashed border-line bg-card px-3 py-6 text-center text-xs text-muted">
                  {loading
                    ? "载入中…"
                    : "暂无已索引文档，配置 knowledge.local_roots 后点击「扫描本地文档」"}
                </p>
              ) : (
                <ul className="space-y-2.5">
                  {knowledgeDocs.map((doc) => (
                    <li key={doc.id} className="rounded border border-line bg-card p-3">
                      <div className="flex items-start justify-between gap-2">
                        <div className="min-w-0">
                          <div className="flex items-center gap-1.5">
                            <span
                              className="truncate text-sm font-semibold text-ink"
                              title={doc.title}
                            >
                              {doc.title}
                            </span>
                            <span className="shrink-0 rounded border border-line bg-inset px-1 font-mono text-[10px] text-muted">
                              {DOC_TYPE_LABEL[doc.doc_type] ?? doc.doc_type}
                            </span>
                          </div>
                          <p
                            className="mt-0.5 truncate font-mono text-[10px] text-muted"
                            title={doc.path}
                          >
                            {doc.path}
                          </p>
                          <p className="mt-1 font-mono text-[10px] text-muted">
                            {doc.chunk_count} 块 ·{" "}
                            {Math.max(1, Math.round(doc.file_size / 1024))} KB
                            {doc.exists ? "" : " · 原文件已缺失"}
                          </p>
                        </div>
                        <div className="flex shrink-0 flex-col gap-1">
                          <button
                            type="button"
                            disabled={!doc.exists}
                            onClick={() => void handleOpenDoc(doc)}
                            className="rounded border border-line bg-card px-2 py-1 text-[11px] text-ink hover:border-accent disabled:cursor-not-allowed disabled:opacity-50"
                          >
                            打开
                          </button>
                          <button
                            type="button"
                            disabled={knowledgeBusyId === doc.id}
                            onClick={() => void handleDeleteDoc(doc)}
                            className="rounded border border-danger bg-card px-2 py-1 text-[11px] text-danger hover:bg-inset disabled:cursor-not-allowed disabled:opacity-50"
                          >
                            {knowledgeBusyId === doc.id ? "处理中…" : "移除索引"}
                          </button>
                        </div>
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          ) : (
            <PipelineSettings
              onNotesChanged={onNotesChanged}
              onFeedback={onFeedback}
            />
          )}
        </div>
      </aside>
    </>
  );
}
