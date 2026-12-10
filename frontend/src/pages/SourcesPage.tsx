import React, { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  BookmarkPlus,
  BookOpen,
  Edit3,
  FileCode2,
  Folder,
  GitBranch,
  HardDrive,
  Link2,
  Play,
  Plus,
  RefreshCw,
  Search,
  Trash2,
  Upload,
} from "lucide-react";
import {
  apiFetch,
  CodeTemplateItem,
  GoogleAccount,
  JobRunItem,
  SessionItem,
} from "../api/client";
import { Badge, Button, Card, Modal, statusTone } from "../components/UiKit";

type SourceMode = "local_template" | "drive_mount" | "github" | "drive_url";
type TemplateKind = "notebook" | "python" | "shell";

interface EditableCell {
  cell_type: "code" | "markdown";
  source: string;
}

export function SourcesPage() {
  const qc = useQueryClient();
  const [mode, setMode] = useState<SourceMode>("local_template");

  // Local template filter & editor modal state
  const [tplSearch, setTplSearch] = useState("");
  const [tplKindFilter, setTplKindFilter] = useState<string>("");
  const [editorOpen, setEditorOpen] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [tplName, setTplName] = useState("");
  const [tplDesc, setTplDesc] = useState("");
  const [tplKind, setTplKind] = useState<TemplateKind>("notebook");
  const [tplFilename, setTplFilename] = useState("");
  const [tplTags, setTplTags] = useState("");
  const [tplSetupRef, setTplSetupRef] = useState("");
  const [tplContent, setTplContent] = useState("");
  const [tplCells, setTplCells] = useState<EditableCell[]>([
    { cell_type: "markdown", source: "# 我的 Colab 模板" },
    { cell_type: "code", source: "import torch\nprint('CUDA:', torch.cuda.is_available())" },
  ]);
  const [savingTpl, setSavingTpl] = useState(false);
  const [savingImport, setSavingImport] = useState(false);

  // GitHub browser state
  const [ghRepo, setGhRepo] = useState("googlecolab/google-colab-cli");
  const [ghPath, setGhPath] = useState("");
  const [ghListing, setGhListing] = useState<any>(null);

  // Direct URL state
  const [directUrl, setDirectUrl] = useState("");

  // Mounted Drive browser state
  const [driveSession, setDriveSession] = useState("");
  const [drivePath, setDrivePath] = useState("content/drive/MyDrive");
  const [driveListing, setDriveListing] = useState<any>(null);

  // Active Preview
  const [preview, setPreview] = useState<any>(null);
  const [previewErr, setPreviewErr] = useState("");
  const [loadingPrev, setLoadingPrev] = useState(false);

  // One-click reuse form
  const [targetMode, setTargetMode] = useState<"existing" | "new">("existing");
  const [targetEp, setTargetEp] = useState("");
  const [newAccId, setNewAccId] = useState("");
  const [newGpu, setNewGpu] = useState("T4");
  const [newGroup, setNewGroup] = useState("jobs");
  const [setupRef, setSetupRef] = useState("");
  const [paramsJson, setParamsJson] = useState("{}");
  const [launching, setLaunching] = useState(false);

  const { data: accounts = [] } = useQuery<GoogleAccount[]>({
    queryKey: ["accounts"],
    queryFn: () => apiFetch<GoogleAccount[]>("/api/v1/accounts"),
  });
  const { data: sessions = [] } = useQuery<SessionItem[]>({
    queryKey: ["sessions", "active"],
    queryFn: () => apiFetch<SessionItem[]>("/api/v1/sessions"),
  });
  const { data: jobs = [] } = useQuery<JobRunItem[]>({
    queryKey: ["jobs"],
    queryFn: () => apiFetch<JobRunItem[]>("/api/v1/jobs?limit=20"),
    refetchInterval: 5000,
  });
  const { data: templates = [], refetch: refetchTemplates } = useQuery<CodeTemplateItem[]>({
    queryKey: ["templates", tplKindFilter, tplSearch],
    queryFn: () => {
      const qs = new URLSearchParams();
      if (tplKindFilter) qs.set("kind", tplKindFilter);
      if (tplSearch.trim()) qs.set("q", tplSearch.trim());
      return apiFetch<CodeTemplateItem[]>(`/api/v1/templates${qs.toString() ? "?" + qs.toString() : ""}`);
    },
  });

  useEffect(() => {
    if (!newAccId && accounts.length > 0) setNewAccId(accounts[0].id);
  }, [accounts, newAccId]);

  useEffect(() => {
    if (!driveSession && sessions.length > 0) setDriveSession(sessions[0].endpoint);
    if (!targetEp && sessions.length > 0) setTargetEp(sessions[0].endpoint);
    if (sessions.length === 0 && targetMode === "existing") setTargetMode("new");
  }, [sessions, driveSession, targetEp, targetMode]);

  const applyPreviewParams = (data: any) => {
    if (data.setup_script_ref) {
      setSetupRef(data.setup_script_ref);
    }
    if (data.notebook?.parameters?.length) {
      const defaults: Record<string, any> = {};
      for (const p of data.notebook.parameters) {
        try {
          defaults[p.name] = JSON.parse(p.default.replace(/'/g, '"'));
        } catch {
          defaults[p.name] = p.default;
        }
      }
      setParamsJson(JSON.stringify(defaults, null, 2));
    } else if (data.default_parameters && Object.keys(data.default_parameters).length > 0) {
      setParamsJson(JSON.stringify(data.default_parameters, null, 2));
    } else {
      setParamsJson("{}");
    }
  };

  const loadLocalTemplatePreview = async (tplId: string) => {
    setLoadingPrev(true);
    setPreviewErr("");
    try {
      const data = await apiFetch("/api/v1/sources/preview", {
        method: "POST",
        body: JSON.stringify({ source_type: "local_template", source_ref: tplId }),
      });
      setPreview(data);
      applyPreviewParams(data);
    } catch (e: any) {
      setPreviewErr(e.message);
    } finally {
      setLoadingPrev(false);
    }
  };

  const openCreateModal = (initialKind: TemplateKind = "notebook") => {
    setEditingId(null);
    setTplName("");
    setTplDesc("");
    setTplKind(initialKind);
    setTplFilename("");
    setTplTags("");
    setTplSetupRef("");
    setTplContent(
      initialKind === "shell"
        ? "#!/bin/bash\nset -e\nnvidia-smi\n"
        : "import torch\nprint('CUDA:', torch.cuda.is_available())\n"
    );
    setTplCells([
      { cell_type: "markdown", source: "# Colab Notebook 模板" },
      { cell_type: "code", source: "model_name = 'Qwen/Qwen2.5-7B' # @param {type:\"string\"}\nprint('Running', model_name)" },
    ]);
    setEditorOpen(true);
  };

  const openEditModal = async (tplId: string) => {
    try {
      const detail = await apiFetch<CodeTemplateItem>(`/api/v1/templates/${encodeURIComponent(tplId)}`);
      setEditingId(detail.id);
      setTplName(detail.name);
      setTplDesc(detail.description || "");
      setTplKind(detail.kind);
      setTplFilename(detail.filename || "");
      setTplTags((detail.tags || []).join(", "));
      setTplSetupRef(detail.setup_script_ref || "");
      setTplContent(detail.content || "");
      if (detail.kind === "notebook" && detail.notebook?.cells?.length) {
        setTplCells(
          detail.notebook.cells.map((c) => ({
            cell_type: c.cell_type === "markdown" ? "markdown" : "code",
            source: c.source || "",
          }))
        );
      } else {
        setTplCells([{ cell_type: "code", source: detail.content || "" }]);
      }
      setEditorOpen(true);
    } catch (e: any) {
      alert(e.message || "加载模板详情失败");
    }
  };

  const saveTemplate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!tplName.trim()) return;
    setSavingTpl(true);
    try {
      const payload: Record<string, any> = {
        name: tplName.trim(),
        description: tplDesc.trim(),
        kind: tplKind,
        filename: tplFilename.trim() || undefined,
        tags: tplTags
          .split(",")
          .map((x) => x.trim())
          .filter(Boolean),
        setup_script_ref: tplSetupRef.trim() || null,
      };
      if (tplKind === "notebook") {
        payload.cells = tplCells;
      } else {
        payload.content = tplContent;
      }

      const saved = await apiFetch<CodeTemplateItem>(
        editingId ? `/api/v1/templates/${encodeURIComponent(editingId)}` : "/api/v1/templates",
        {
          method: editingId ? "PATCH" : "POST",
          body: JSON.stringify(payload),
        }
      );
      setEditorOpen(false);
      refetchTemplates();
      qc.invalidateQueries({ queryKey: ["templates"] });
      void loadLocalTemplatePreview(saved.id);
    } catch (ex: any) {
      alert(ex.message || "保存模板失败");
    } finally {
      setSavingTpl(false);
    }
  };

  const uploadLocalTemplate = async (files: FileList | null) => {
    if (!files || files.length === 0) return;
    const fd = new FormData();
    fd.append("file", files[0]);
    try {
      const created = await apiFetch<CodeTemplateItem>("/api/v1/templates/upload", {
        method: "POST",
        body: fd,
      });
      refetchTemplates();
      qc.invalidateQueries({ queryKey: ["templates"] });
      void loadLocalTemplatePreview(created.id);
    } catch (ex: any) {
      alert(ex.message || "上传模板失败");
    }
  };

  const saveRemotePreviewToLocal = async () => {
    if (!preview || preview.source_type === "local_template") return;
    setSavingImport(true);
    try {
      const created = await apiFetch<CodeTemplateItem>("/api/v1/templates/import-source", {
        method: "POST",
        body: JSON.stringify({
          source_type: preview.source_type,
          source_ref: preview.source_ref,
          endpoint: preview.endpoint || driveSession || null,
          name: (preview.filename || "imported").replace(/\.[^.]+$/, ""),
        }),
      });
      refetchTemplates();
      qc.invalidateQueries({ queryKey: ["templates"] });
      alert(`已保存到本地模板库：${created.name}`);
    } catch (ex: any) {
      alert(ex.message || "保存失败");
    } finally {
      setSavingImport(false);
    }
  };

  const browseGithub = async (pathOverride?: string) => {
    setPreviewErr("");
    const p = pathOverride !== undefined ? pathOverride : ghPath;
    try {
      const data = await apiFetch(
        `/api/v1/sources/github/browse?repo=${encodeURIComponent(ghRepo)}&path=${encodeURIComponent(p)}`
      );
      setGhPath(p);
      setGhListing(data);
    } catch (e: any) {
      setPreviewErr(e.message);
    }
  };

  const browseDrive = async (pathOverride?: string) => {
    if (!driveSession) return;
    setPreviewErr("");
    const p = pathOverride !== undefined ? pathOverride : drivePath;
    try {
      const data = await apiFetch(
        `/api/v1/sources/drive/browse?endpoint=${encodeURIComponent(driveSession)}&path=${encodeURIComponent(p)}`
      );
      setDrivePath(p);
      setDriveListing(data);
    } catch (e: any) {
      setPreviewErr(e.message);
    }
  };

  const loadPreview = async (
    sourceType: "github" | "drive_url" | "drive_mount",
    sourceRef: string,
    ep?: string
  ) => {
    setLoadingPrev(true);
    setPreviewErr("");
    try {
      const data = await apiFetch("/api/v1/sources/preview", {
        method: "POST",
        body: JSON.stringify({ source_type: sourceType, source_ref: sourceRef, endpoint: ep || null }),
      });
      setPreview(data);
      applyPreviewParams(data);
    } catch (e: any) {
      setPreviewErr(e.message);
    } finally {
      setLoadingPrev(false);
    }
  };

  const handleReuseRun = async () => {
    if (!preview) return;
    let parsedParams: Record<string, any> = {};
    try {
      parsedParams = paramsJson.trim() ? JSON.parse(paramsJson) : {};
    } catch {
      alert("参数 JSON 格式不正确");
      return;
    }
    setLaunching(true);
    try {
      await apiFetch("/api/v1/jobs/run", {
        method: "POST",
        body: JSON.stringify({
          source_type: preview.source_type,
          source_ref: preview.source_ref,
          source_endpoint: preview.endpoint || driveSession || null,
          target_endpoint: targetMode === "existing" ? targetEp : null,
          create_session:
            targetMode === "new"
              ? {
                  google_account_id: newAccId,
                  accelerator: newGpu,
                  group_name: newGroup,
                  tags: ["reuse", preview.kind],
                }
              : null,
          setup_script_type: setupRef.trim()
            ? setupRef.trim().startsWith("http")
              ? "github"
              : preview.source_type === "local_template"
              ? "drive_mount"
              : preview.source_type
            : null,
          setup_script_ref: setupRef.trim() || null,
          parameters: parsedParams,
        }),
      });
      qc.invalidateQueries({ queryKey: ["jobs"] });
      qc.invalidateQueries({ queryKey: ["sessions"] });
      alert("模板任务已派发执行！");
    } catch (e: any) {
      alert(e.message);
    } finally {
      setLaunching(false);
    }
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-xl font-bold">模板库与一键复用（本地 Notebook / GitHub / Drive）</h1>
          <p className="text-xs text-slate-500 dark:text-slate-400">
            支持本机持久化保存 `.ipynb` Notebook、`.py`、`.sh` 模板（可手动编写、上传、从 GitHub/Drive 导入或通过 AI MCP 创建），一键派发到会话运行或在「在线执行」中直接填充
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button size="sm" onClick={() => openCreateModal("notebook")}>
            <Plus className="h-3.5 w-3.5" /> 新建模板
          </Button>
          <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200 dark:hover:bg-slate-700">
            <Upload className="h-3.5 w-3.5" /> 上传 .ipynb/.py/.sh
            <input
              type="file"
              accept=".ipynb,.py,.sh,.bash,.txt"
              className="hidden"
              onChange={(e) => {
                void uploadLocalTemplate(e.target.files);
                e.target.value = "";
              }}
            />
          </label>
        </div>
      </div>

      {/* Mode Switcher */}
      <div className="flex flex-wrap gap-2">
        <Button
          size="sm"
          variant={mode === "local_template" ? "primary" : "secondary"}
          onClick={() => setMode("local_template")}
        >
          <BookOpen className="h-3.5 w-3.5" /> 本地模板库 ({templates.length})
        </Button>
        <Button
          size="sm"
          variant={mode === "drive_mount" ? "primary" : "secondary"}
          onClick={() => setMode("drive_mount")}
        >
          <HardDrive className="h-3.5 w-3.5" /> 已挂载 Google Drive 目录
        </Button>
        <Button
          size="sm"
          variant={mode === "github" ? "primary" : "secondary"}
          onClick={() => setMode("github")}
        >
          <GitBranch className="h-3.5 w-3.5" /> GitHub 仓库浏览
        </Button>
        <Button
          size="sm"
          variant={mode === "drive_url" ? "primary" : "secondary"}
          onClick={() => setMode("drive_url")}
        >
          <Link2 className="h-3.5 w-3.5" /> GitHub / Drive 直链粘贴
        </Button>
      </div>

      <div className="grid gap-4 lg:grid-cols-12">
        {/* Left: Source Explorer */}
        <Card className="space-y-3 lg:col-span-4">
          {mode === "local_template" && (
            <>
              <div className="flex gap-1.5">
                <div className="relative flex-1">
                  <Search className="pointer-events-none absolute left-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-400" />
                  <input
                    value={tplSearch}
                    onChange={(e) => setTplSearch(e.target.value)}
                    placeholder="搜索本地模板名称/标签..."
                    className="w-full rounded border border-slate-700 bg-slate-950 py-1.5 pl-7 pr-2 text-xs text-white"
                  />
                </div>
                <select
                  value={tplKindFilter}
                  onChange={(e) => setTplKindFilter(e.target.value)}
                  className="rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-white"
                >
                  <option value="">全部</option>
                  <option value="notebook">Notebook</option>
                  <option value="python">Python</option>
                  <option value="shell">Shell</option>
                </select>
              </div>

              <div className="max-h-[420px] space-y-1.5 overflow-y-auto pr-0.5 text-xs">
                {templates.map((tpl) => {
                  const selected = preview?.source_type === "local_template" && preview?.source_ref === tpl.id;
                  return (
                    <div
                      key={tpl.id}
                      onClick={() => void loadLocalTemplatePreview(tpl.id)}
                      className={`group cursor-pointer rounded-lg border p-2.5 transition ${
                        selected
                          ? "border-indigo-500 bg-indigo-500/15"
                          : "border-slate-800 bg-slate-950/60 hover:border-slate-700"
                      }`}
                    >
                      <div className="flex items-start justify-between gap-2">
                        <div className="min-w-0">
                          <div className="flex items-center gap-1.5 font-semibold text-slate-100">
                            <FileCode2 className="h-3.5 w-3.5 shrink-0 text-indigo-400" />
                            <span className="truncate">{tpl.name}</span>
                          </div>
                          <div className="mt-0.5 truncate font-mono text-[10px] text-slate-400">
                            {tpl.filename}
                            {tpl.cell_count ? ` · ${tpl.cell_count} cells` : ""}
                          </div>
                        </div>
                        <div className="flex shrink-0 items-center gap-1">
                          <Badge tone={tpl.kind === "notebook" ? "indigo" : tpl.kind === "shell" ? "amber" : "sky"}>
                            {tpl.kind}
                          </Badge>
                          {tpl.source_origin === "mcp" && <Badge tone="emerald">MCP</Badge>}
                        </div>
                      </div>
                      {tpl.description && (
                        <p className="mt-1 line-clamp-2 text-[11px] text-slate-400">{tpl.description}</p>
                      )}
                      <div className="mt-2 flex items-center justify-between gap-1">
                        <div className="flex flex-wrap gap-1">
                          {(tpl.tags || []).slice(0, 3).map((tg) => (
                            <span key={tg} className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-300">
                              #{tg}
                            </span>
                          ))}
                        </div>
                        <div className="flex gap-1 opacity-80 group-hover:opacity-100" onClick={(e) => e.stopPropagation()}>
                          <button
                            type="button"
                            onClick={() => void openEditModal(tpl.id)}
                            title="编辑模板"
                            className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-indigo-300 cursor-pointer"
                          >
                            <Edit3 className="h-3.5 w-3.5" />
                          </button>
                          <button
                            type="button"
                            onClick={async () => {
                              if (!window.confirm(`确认删除模板 "${tpl.name}"？`)) return;
                              await apiFetch(`/api/v1/templates/${encodeURIComponent(tpl.id)}`, { method: "DELETE" });
                              if (selected) setPreview(null);
                              refetchTemplates();
                              qc.invalidateQueries({ queryKey: ["templates"] });
                            }}
                            title="删除模板"
                            className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-rose-400 cursor-pointer"
                          >
                            <Trash2 className="h-3.5 w-3.5" />
                          </button>
                        </div>
                      </div>
                    </div>
                  );
                })}
                {templates.length === 0 && (
                  <div className="rounded-lg border border-dashed border-slate-700 p-6 text-center text-slate-500">
                    暂无本地模板。点击右上角「新建模板」、上传 `.ipynb`/`.py`/`.sh` 文件，或让 AI 通过 MCP `create_template` 自动创建。
                  </div>
                )}
              </div>
            </>
          )}

          {mode === "github" && (
            <>
              <div className="flex gap-1.5">
                <input
                  value={ghRepo}
                  onChange={(e) => setGhRepo(e.target.value)}
                  placeholder="owner/repo 或 GitHub URL"
                  className="flex-1 rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-white"
                />
                <Button size="sm" onClick={() => browseGithub("")}>
                  浏览
                </Button>
              </div>
              {ghListing && (
                <div className="space-y-1 text-xs">
                  {ghPath && (
                    <button
                      onClick={() => browseGithub(ghPath.split("/").slice(0, -1).join("/"))}
                      className="text-indigo-400 hover:underline"
                    >
                      ← 返回上级
                    </button>
                  )}
                  <div className="max-h-96 space-y-1 overflow-y-auto">
                    {ghListing.items.map((item: any) => (
                      <div
                        key={item.path}
                        className="flex items-center justify-between rounded px-2 py-1.5 hover:bg-slate-800/60"
                      >
                        {item.type === "directory" ? (
                          <button
                            onClick={() => browseGithub(item.path)}
                            className="flex items-center gap-1.5 text-sky-400 hover:underline cursor-pointer"
                          >
                            <Folder className="h-3.5 w-3.5" /> {item.name}/
                          </button>
                        ) : (
                          <button
                            onClick={() => loadPreview("github", item.download_url || item.html_url)}
                            className="flex items-center gap-1.5 text-left text-slate-200 hover:text-indigo-400 cursor-pointer"
                          >
                            <FileCode2 className="h-3.5 w-3.5 text-slate-400" /> {item.name}
                          </button>
                        )}
                        {item.type === "file" && <Badge>{item.kind}</Badge>}
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </>
          )}

          {mode === "drive_mount" && (
            <>
              <div className="space-y-2 text-xs">
                <select
                  value={driveSession}
                  onChange={(e) => setDriveSession(e.target.value)}
                  className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
                >
                  {sessions.map((s) => (
                    <option key={s.endpoint} value={s.endpoint}>
                      {s.alias} ({s.endpoint})
                    </option>
                  ))}
                </select>
                <div className="flex gap-1.5">
                  <input
                    value={drivePath}
                    onChange={(e) => setDrivePath(e.target.value)}
                    className="flex-1 rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-white"
                  />
                  <Button size="sm" onClick={() => browseDrive()}>
                    读取
                  </Button>
                </div>
              </div>
              {driveListing && (
                <div className="max-h-96 space-y-1 overflow-y-auto text-xs">
                  {drivePath !== "content/drive/MyDrive" && (
                    <button
                      onClick={() =>
                        browseDrive(drivePath.split("/").slice(0, -1).join("/") || "content/drive/MyDrive")
                      }
                      className="text-indigo-400 hover:underline"
                    >
                      ← 返回上级
                    </button>
                  )}
                  {driveListing.items.map((item: any) => (
                    <div
                      key={item.path}
                      className="flex items-center justify-between rounded px-2 py-1.5 hover:bg-slate-800/60"
                    >
                      {item.type === "directory" ? (
                        <button
                          onClick={() => browseDrive(item.path)}
                          className="flex items-center gap-1.5 text-sky-400 hover:underline cursor-pointer"
                        >
                          <Folder className="h-3.5 w-3.5" /> {item.name}/
                        </button>
                      ) : (
                        <button
                          onClick={() => loadPreview("drive_mount", item.path, driveSession)}
                          className="flex items-center gap-1.5 text-left text-slate-200 hover:text-indigo-400 cursor-pointer"
                        >
                          <FileCode2 className="h-3.5 w-3.5 text-slate-400" /> {item.name}
                        </button>
                      )}
                      {item.type === "file" && <Badge>{item.kind}</Badge>}
                    </div>
                  ))}
                </div>
              )}
            </>
          )}

          {mode === "drive_url" && (
            <div className="space-y-3 text-xs">
              <label className="block text-slate-400">
                支持 GitHub blob/raw、Colab GitHub、Google Drive 共享链接：
              </label>
              <input
                value={directUrl}
                onChange={(e) => setDirectUrl(e.target.value)}
                placeholder="https://github.com/.../train.ipynb 或 https://colab.research.google.com/drive/..."
                className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-2 text-white"
              />
              <Button
                size="sm"
                className="w-full"
                onClick={() =>
                  loadPreview(
                    directUrl.includes("drive.google.com") || directUrl.includes("/drive/") ? "drive_url" : "github",
                    directUrl
                  )
                }
                disabled={!directUrl.trim() || loadingPrev}
              >
                {loadingPrev ? "读取中..." : "即时读取并预览"}
              </Button>
            </div>
          )}

          {previewErr && <div className="rounded bg-rose-500/15 p-2 text-xs text-rose-300">{previewErr}</div>}
        </Card>

        {/* Middle: Live Preview */}
        <Card className="space-y-3 lg:col-span-5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-sm font-semibold">实时内容预览</h2>
            {preview && (
              <div className="flex flex-wrap items-center gap-1.5">
                <Badge tone="indigo">{preview.kind}</Badge>
                <Badge>{preview.filename}</Badge>
                {preview.source_type === "local_template" ? (
                  <Button size="sm" variant="secondary" onClick={() => void openEditModal(preview.template_id)}>
                    <Edit3 className="h-3 w-3" /> 编辑
                  </Button>
                ) : (
                  <Button
                    size="sm"
                    variant="secondary"
                    disabled={savingImport}
                    onClick={saveRemotePreviewToLocal}
                  >
                    <BookmarkPlus className="h-3.5 w-3.5" /> {savingImport ? "保存中..." : "存为本地模板"}
                  </Button>
                )}
              </div>
            )}
          </div>
          {!preview ? (
            <div className="flex h-80 items-center justify-center text-xs text-slate-500">
              从左侧选择本地模板、Notebook 或外部脚本即时预览
            </div>
          ) : preview.notebook ? (
            <div className="max-h-[460px] space-y-2.5 overflow-y-auto pr-1">
              {preview.notebook.cells.map((c: any) => (
                <div key={c.index} className="rounded-lg border border-slate-800 bg-slate-950 p-2.5">
                  <div className="mb-1 text-[10px] uppercase text-slate-500">
                    Cell #{c.index + 1} · {c.cell_type}
                  </div>
                  <pre className="overflow-x-auto font-mono text-xs text-slate-200 whitespace-pre-wrap">
                    {c.source}
                  </pre>
                </div>
              ))}
            </div>
          ) : (
            <pre className="max-h-[460px] overflow-auto rounded-lg bg-slate-950 p-3 font-mono text-xs text-slate-200 whitespace-pre-wrap">
              {preview.content}
            </pre>
          )}
        </Card>

        {/* Right: One-click Reuse Panel */}
        <Card className="space-y-3 text-xs lg:col-span-3">
          <h2 className="text-sm font-semibold">一键复用到会话</h2>

          <div className="flex gap-1.5">
            <Button
              size="sm"
              variant={targetMode === "existing" ? "primary" : "secondary"}
              onClick={() => setTargetMode("existing")}
            >
              现有会话运行
            </Button>
            <Button
              size="sm"
              variant={targetMode === "new" ? "primary" : "secondary"}
              onClick={() => setTargetMode("new")}
            >
              新建会话运行
            </Button>
          </div>

          {targetMode === "new" ? (
            <div className="space-y-2">
              <div>
                <label className="mb-1 block text-slate-400">目标账号</label>
                <select
                  value={newAccId}
                  onChange={(e) => setNewAccId(e.target.value)}
                  className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-white"
                >
                  {accounts.map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.email}
                    </option>
                  ))}
                </select>
              </div>
              <div className="grid grid-cols-2 gap-2">
                <div>
                  <label className="mb-1 block text-slate-400">硬件</label>
                  <select
                    value={newGpu}
                    onChange={(e) => setNewGpu(e.target.value)}
                    className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-white"
                  >
                    <option value="NONE">CPU</option>
                    <option value="T4">T4</option>
                    <option value="L4">L4</option>
                    <option value="A100">A100</option>
                    <option value="H100">H100</option>
                  </select>
                </div>
                <div>
                  <label className="mb-1 block text-slate-400">分组</label>
                  <input
                    value={newGroup}
                    onChange={(e) => setNewGroup(e.target.value)}
                    className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-white"
                  />
                </div>
              </div>
            </div>
          ) : (
            <div>
              <label className="mb-1 block text-slate-400">目标会话</label>
              <select
                value={targetEp}
                onChange={(e) => setTargetEp(e.target.value)}
                className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-white"
              >
                {sessions.map((s) => (
                  <option key={s.endpoint} value={s.endpoint}>
                    {s.alias} ({s.accelerator})
                  </option>
                ))}
              </select>
            </div>
          )}

          <div>
            <label className="mb-1 block text-slate-400">前置环境脚本（可选：requirements.txt / .sh 路径或 URL）</label>
            <input
              value={setupRef}
              onChange={(e) => setSetupRef(e.target.value)}
              placeholder="例如: content/drive/MyDrive/.../setup_env.sh"
              className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-white"
            />
          </div>

          <div>
            <label className="mb-1 block text-slate-400">注入参数 JSON（自动提取 # @param）</label>
            <textarea
              value={paramsJson}
              onChange={(e) => setParamsJson(e.target.value)}
              rows={5}
              className="w-full rounded border border-slate-700 bg-slate-950 p-2 font-mono text-white"
            />
          </div>

          <Button className="w-full" disabled={!preview || launching} onClick={handleReuseRun}>
            <Play className="h-4 w-4" /> {launching ? "派发中..." : "一键复用并运行"}
          </Button>
        </Card>
      </div>

      {/* Recent Reuse Jobs */}
      <Card className="space-y-2">
        <div className="flex items-center justify-between">
          <h2 className="text-sm font-semibold">最近复用执行记录</h2>
          <Button size="sm" variant="ghost" onClick={() => qc.invalidateQueries({ queryKey: ["jobs"] })}>
            <RefreshCw className="h-3.5 w-3.5" />
          </Button>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-slate-800 text-slate-400">
              <tr>
                <th className="p-2">来源</th>
                <th className="p-2">目标会话</th>
                <th className="p-2">类型 / 状态</th>
                <th className="p-2">最新指标</th>
                <th className="p-2 text-right">产物 / 日志</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/70">
              {jobs.map((j) => (
                <tr key={j.id}>
                  <td className="max-w-xs truncate p-2 font-mono text-[11px]" title={j.source_ref}>
                    <Badge className="mr-1">{j.source_type}</Badge>
                    {j.source_ref}
                  </td>
                  <td className="p-2">
                    {j.endpoint && (
                      <Link
                        to={`/sessions/${encodeURIComponent(j.endpoint)}?tab=logs`}
                        className="text-indigo-400 hover:underline"
                      >
                        {j.endpoint}
                      </Link>
                    )}
                  </td>
                  <td className="p-2">
                    <Badge tone={statusTone(j.status)}>{j.status}</Badge>
                  </td>
                  <td className="p-2 font-mono text-[11px] text-slate-400">
                    {Object.entries(j.latest_metrics || {})
                      .slice(0, 3)
                      .map(([k, v]) => `${k}=${v}`)
                      .join(" ") || "--"}
                  </td>
                  <td className="p-2 text-right">
                    {j.endpoint && j.output_files.length > 0 && (
                      <a
                        href={`/api/v1/sessions/${encodeURIComponent(j.endpoint)}/files/download?path=${encodeURIComponent(
                          j.output_files[j.output_files.length - 1]
                        )}`}
                        className="text-indigo-400 hover:underline"
                      >
                        下载产物 ({j.output_files.length})
                      </a>
                    )}
                  </td>
                </tr>
              ))}
              {jobs.length === 0 && (
                <tr>
                  <td colSpan={5} className="p-4 text-center text-slate-500">
                    暂无复用任务
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </Card>

      {/* Create / Edit Local Template Modal */}
      <Modal
        open={editorOpen}
        title={editingId ? "编辑本地模板" : "新建本地模板（Notebook / Python / Shell）"}
        onClose={() => setEditorOpen(false)}
        maxWidth="max-w-3xl"
      >
        <form onSubmit={saveTemplate} className="space-y-3 text-xs">
          <div className="grid gap-2 sm:grid-cols-3">
            <div className="sm:col-span-2">
              <label className="mb-1 block text-slate-400">模板名称</label>
              <input
                value={tplName}
                onChange={(e) => setTplName(e.target.value)}
                required
                placeholder="例如：ComfyUI 一键启动 / LoRA 训练"
                className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
              />
            </div>
            <div>
              <label className="mb-1 block text-slate-400">模板类型</label>
              <select
                value={tplKind}
                onChange={(e) => setTplKind(e.target.value as TemplateKind)}
                className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
              >
                <option value="notebook">Notebook (.ipynb 多 Cell)</option>
                <option value="python">Python 脚本 (.py)</option>
                <option value="shell">Shell 脚本 (.sh)</option>
              </select>
            </div>
          </div>

          <div className="grid gap-2 sm:grid-cols-3">
            <div>
              <label className="mb-1 block text-slate-400">文件名（可选，自动补后缀）</label>
              <input
                value={tplFilename}
                onChange={(e) => setTplFilename(e.target.value)}
                placeholder={tplKind === "notebook" ? "workflow.ipynb" : tplKind === "shell" ? "start.sh" : "run.py"}
                className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-white"
              />
            </div>
            <div>
              <label className="mb-1 block text-slate-400">标签（逗号分隔）</label>
              <input
                value={tplTags}
                onChange={(e) => setTplTags(e.target.value)}
                placeholder="comfyui, gpu, startup"
                className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
              />
            </div>
            <div>
              <label className="mb-1 block text-slate-400">说明（可选）</label>
              <input
                value={tplDesc}
                onChange={(e) => setTplDesc(e.target.value)}
                placeholder="简要说明用途"
                className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
              />
            </div>
          </div>

          {tplKind === "notebook" ? (
            <div className="space-y-2">
              <div className="flex items-center justify-between">
                <label className="text-slate-400">Notebook Cells（按顺序保存为标准 .ipynb）</label>
                <div className="flex gap-1.5">
                  <Button
                    type="button"
                    size="sm"
                    variant="secondary"
                    onClick={() => setTplCells((prev) => [...prev, { cell_type: "code", source: "" }])}
                  >
                    + Code Cell
                  </Button>
                  <Button
                    type="button"
                    size="sm"
                    variant="secondary"
                    onClick={() => setTplCells((prev) => [...prev, { cell_type: "markdown", source: "" }])}
                  >
                    + Markdown Cell
                  </Button>
                </div>
              </div>
              <div className="max-h-80 space-y-2 overflow-y-auto pr-1">
                {tplCells.map((cell, idx) => (
                  <div key={idx} className="rounded-lg border border-slate-800 bg-slate-950 p-2 space-y-1.5">
                    <div className="flex items-center justify-between">
                      <div className="flex items-center gap-2">
                        <span className="font-mono text-[11px] text-slate-400">Cell #{idx + 1}</span>
                        <select
                          value={cell.cell_type}
                          onChange={(e) => {
                            const val = e.target.value as "code" | "markdown";
                            setTplCells((prev) =>
                              prev.map((c, i) => (i === idx ? { ...c, cell_type: val } : c))
                            );
                          }}
                          className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-[11px] text-white"
                        >
                          <option value="code">code</option>
                          <option value="markdown">markdown</option>
                        </select>
                      </div>
                      {tplCells.length > 1 && (
                        <button
                          type="button"
                          onClick={() => setTplCells((prev) => prev.filter((_, i) => i !== idx))}
                          className="text-rose-400 hover:underline cursor-pointer"
                        >
                          删除 Cell
                        </button>
                      )}
                    </div>
                    <textarea
                      value={cell.source}
                      onChange={(e) => {
                        const val = e.target.value;
                        setTplCells((prev) => prev.map((c, i) => (i === idx ? { ...c, source: val } : c)));
                      }}
                      rows={4}
                      placeholder={cell.cell_type === "markdown" ? "# 标题 / 说明" : "print('hello colab')"}
                      className="w-full rounded border border-slate-800 bg-slate-900/70 p-2 font-mono text-xs text-slate-100 focus:border-indigo-500 focus:outline-none"
                    />
                  </div>
                ))}
              </div>
            </div>
          ) : (
            <div>
              <label className="mb-1 block text-slate-400">脚本代码内容</label>
              <textarea
                value={tplContent}
                onChange={(e) => setTplContent(e.target.value)}
                rows={14}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 p-3 font-mono text-xs text-slate-100 focus:border-indigo-500 focus:outline-none"
              />
            </div>
          )}

          <div className="flex justify-end gap-2 pt-1">
            <Button type="button" size="sm" variant="secondary" onClick={() => setEditorOpen(false)}>
              取消
            </Button>
            <Button type="submit" size="sm" disabled={savingTpl || !tplName.trim()}>
              {savingTpl ? "保存中..." : "保存模板"}
            </Button>
          </div>
        </form>
      </Modal>
    </div>
  );
}
