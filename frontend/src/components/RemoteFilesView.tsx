import React, { useEffect, useMemo, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  BookmarkPlus,
  Check,
  Copy,
  Download,
  Edit3,
  FileCode2,
  FileText,
  Folder,
  FolderPlus,
  KeyRound,
  Pin,
  RefreshCw,
  Save,
  Search,
  Trash2,
  Upload,
} from "lucide-react";
import { apiFetch, RemoteFileItem } from "../api/client";
import { Badge, Button, Card, formatBytes, Modal } from "./UiKit";

const CHMOD_PRESETS = [
  { mode: "0644", label: "0644 (普通文件 rw-r--r--)" },
  { mode: "0755", label: "0755 (可执行/目录 rwxr-xr-x)" },
  { mode: "0600", label: "0600 (仅自己读写 rw-------)" },
  { mode: "0700", label: "0700 (私密可执行 rwx------)" },
  { mode: "0777", label: "0777 (完全读写执行 rwxrwxrwx)" },
];

export function RemoteFilesView({
  endpoint,
  onPinLog,
}: {
  endpoint: string;
  onPinLog: (path: string) => void;
}) {
  const qc = useQueryClient();
  const [filePath, setFilePath] = useState("content");
  const [pathInput, setPathInput] = useState("/content");
  const [filterQuery, setFilterQuery] = useState("");
  const [newFolder, setNewFolder] = useState("");
  const [selectedPaths, setSelectedPaths] = useState<string[]>([]);
  const [uploading, setUploading] = useState(false);
  const [dragOver, setDragOver] = useState(false);
  const [toast, setToast] = useState<string | null>(null);

  // Preview & inline edit modal
  const [previewFile, setPreviewFile] = useState<any>(null);
  const [editDraft, setEditDraft] = useState("");
  const [isEditing, setIsEditing] = useState(false);
  const [savingEdit, setSavingEdit] = useState(false);

  // Context menu
  const [ctxMenu, setCtxMenu] = useState<{ x: number; y: number; item: RemoteFileItem } | null>(null);

  // Rename modal
  const [renameTarget, setRenameTarget] = useState<RemoteFileItem | null>(null);
  const [renameValue, setRenameValue] = useState("");
  const [renaming, setRenaming] = useState(false);

  // Chmod modal (single or batch)
  const [chmodTargets, setChmodTargets] = useState<RemoteFileItem[] | null>(null);
  const [chmodMode, setChmodMode] = useState("0644");
  const [chmodRecursive, setChmodRecursive] = useState(false);
  const [chmodSaving, setChmodSaving] = useState(false);

  const showToast = (msg: string) => {
    setToast(msg);
    window.setTimeout(() => setToast((cur) => (cur === msg ? null : cur)), 2400);
  };

  useEffect(() => {
    setPathInput("/" + filePath.replace(/^\/+/, ""));
    setSelectedPaths([]);
  }, [filePath, endpoint]);

  useEffect(() => {
    if (!ctxMenu) return;
    const close = () => setCtxMenu(null);
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setCtxMenu(null);
    };
    window.addEventListener("click", close);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("click", close);
      window.removeEventListener("keydown", onKey);
    };
  }, [ctxMenu]);

  const { data: filesData, refetch: refetchFiles, isFetching } = useQuery<{
    items: RemoteFileItem[];
    detailed?: boolean;
  }>({
    queryKey: ["files", endpoint, filePath],
    queryFn: () =>
      apiFetch<{ items: RemoteFileItem[]; detailed?: boolean }>(
        `/api/v1/sessions/${encodeURIComponent(endpoint)}/files?path=${encodeURIComponent(filePath)}`
      ),
    enabled: !!endpoint,
  });

  const items = useMemo(() => {
    const raw = filesData?.items || [];
    const q = filterQuery.trim().toLowerCase();
    if (!q) return raw;
    return raw.filter((it) => it.name.toLowerCase().includes(q));
  }, [filesData, filterQuery]);

  const selectedSet = useMemo(() => new Set(selectedPaths), [selectedPaths]);
  const allChecked = items.length > 0 && items.every((i) => selectedSet.has(i.path));

  const toggleSelect = (p: string) => {
    setSelectedPaths((prev) => (prev.includes(p) ? prev.filter((x) => x !== p) : [...prev, p]));
  };

  const toggleSelectAll = () => {
    if (allChecked) {
      setSelectedPaths([]);
    } else {
      setSelectedPaths(items.map((i) => i.path));
    }
  };

  const breadcrumbs = useMemo(() => {
    const parts = filePath.split("/").filter(Boolean);
    const out: { label: string; path: string }[] = [{ label: "/", path: "" }];
    let acc = "";
    for (const part of parts) {
      acc = acc ? `${acc}/${part}` : part;
      out.push({ label: part, path: acc });
    }
    return out;
  }, [filePath]);

  const uploadFiles = async (fileList: FileList | File[] | null) => {
    if (!fileList || fileList.length === 0) return;
    setUploading(true);
    try {
      for (const f of Array.from(fileList)) {
        const fd = new FormData();
        fd.append("dir_path", filePath);
        fd.append("file", f);
        await apiFetch(`/api/v1/sessions/${encodeURIComponent(endpoint)}/files/upload`, {
          method: "POST",
          body: fd,
        });
      }
      refetchFiles();
      showToast(`已上传 ${fileList.length} 个文件`);
    } catch (e: any) {
      alert(e.message || "上传失败");
    } finally {
      setUploading(false);
    }
  };

  const openPreview = async (item: RemoteFileItem) => {
    try {
      const data = await apiFetch(
        `/api/v1/sessions/${encodeURIComponent(endpoint)}/files/preview?path=${encodeURIComponent(item.path)}`
      );
      setPreviewFile(data);
      setEditDraft(data.content || "");
      setIsEditing(false);
    } catch (e: any) {
      alert(e.message || "预览失败");
    }
  };

  const savePreviewEdit = async () => {
    if (!previewFile) return;
    setSavingEdit(true);
    try {
      await apiFetch(`/api/v1/sessions/${encodeURIComponent(endpoint)}/files/content`, {
        method: "PUT",
        body: JSON.stringify({ path: previewFile.path, content: editDraft }),
      });
      setPreviewFile({ ...previewFile, content: editDraft, size: new Blob([editDraft]).size });
      setIsEditing(false);
      refetchFiles();
      showToast("文件已保存");
    } catch (e: any) {
      alert(e.message || "保存失败");
    } finally {
      setSavingEdit(false);
    }
  };

  const submitRename = async () => {
    if (!renameTarget || !renameValue.trim()) return;
    setRenaming(true);
    try {
      await apiFetch(`/api/v1/sessions/${encodeURIComponent(endpoint)}/files/rename`, {
        method: "POST",
        body: JSON.stringify({ path: renameTarget.path, new_name: renameValue.trim() }),
      });
      setRenameTarget(null);
      refetchFiles();
      showToast("重命名成功");
    } catch (e: any) {
      alert(e.message || "重命名失败");
    } finally {
      setRenaming(false);
    }
  };

  const openChmodModal = (targets: RemoteFileItem[]) => {
    if (targets.length === 0) return;
    setChmodTargets(targets);
    const firstMode = targets[0].mode || (targets[0].type === "directory" ? "0755" : "0644");
    setChmodMode(firstMode);
    setChmodRecursive(false);
  };

  const submitChmod = async () => {
    if (!chmodTargets || chmodTargets.length === 0) return;
    setChmodSaving(true);
    try {
      await apiFetch(`/api/v1/sessions/${encodeURIComponent(endpoint)}/files/chmod`, {
        method: "POST",
        body: JSON.stringify({
          paths: chmodTargets.map((t) => t.path),
          mode: chmodMode.trim(),
          recursive: chmodRecursive,
        }),
      });
      setChmodTargets(null);
      refetchFiles();
      showToast(`已将 ${chmodTargets.length} 项权限修改为 ${chmodMode}`);
    } catch (e: any) {
      alert(e.message || "修改权限失败");
    } finally {
      setChmodSaving(false);
    }
  };

  const handleBatchDelete = async (targets: RemoteFileItem[]) => {
    if (targets.length === 0) return;
    const msg =
      targets.length === 1
        ? `确认删除 /${targets[0].path}？`
        : `确认批量删除选中的 ${targets.length} 项文件/目录？此操作不可撤销。`;
    if (!window.confirm(msg)) return;
    try {
      const res = await apiFetch<{ deleted: string[]; errors: { path: string; error: string }[] }>(
        `/api/v1/sessions/${encodeURIComponent(endpoint)}/files/batch-delete`,
        {
          method: "POST",
          body: JSON.stringify({ paths: targets.map((t) => t.path) }),
        }
      );
      setSelectedPaths([]);
      refetchFiles();
      if (res.errors.length > 0) {
        alert(`已删除 ${res.deleted.length} 项，失败 ${res.errors.length} 项：\n` + res.errors.map((e) => `${e.path}: ${e.error}`).join("\n"));
      } else {
        showToast(`已删除 ${res.deleted.length} 项`);
      }
    } catch (e: any) {
      alert(e.message || "删除失败");
    }
  };

  const saveAsLocalTemplate = async (item: RemoteFileItem) => {
    try {
      await apiFetch("/api/v1/templates/import-source", {
        method: "POST",
        body: JSON.stringify({
          source_type: "drive_mount",
          source_ref: item.path,
          endpoint,
          name: item.name.replace(/\.[^.]+$/, ""),
        }),
      });
      qc.invalidateQueries({ queryKey: ["templates"] });
      showToast(`已将 ${item.name} 存入本地模板库`);
    } catch (e: any) {
      alert(e.message || "保存模板失败");
    }
  };

  const copyAbsPath = async (item: RemoteFileItem) => {
    const abs = "/" + item.path;
    try {
      await navigator.clipboard.writeText(abs);
      showToast(`已复制路径 ${abs}`);
    } catch {
      window.prompt("复制路径", abs);
    }
  };

  const selectedItems = useMemo(
    () => items.filter((i) => selectedSet.has(i.path)),
    [items, selectedSet]
  );

  const isTemplateCandidate = (name: string) => {
    const low = name.toLowerCase();
    return low.endsWith(".ipynb") || low.endsWith(".py") || low.endsWith(".sh");
  };

  return (
    <Card className="space-y-3">
      {/* Top bar: Breadcrumbs + Path jump + Actions */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-1.5 text-xs">
          <Button
            size="sm"
            variant="secondary"
            onClick={() => {
              const parts = filePath.split("/").filter(Boolean);
              parts.pop();
              setFilePath(parts.join("/"));
            }}
          >
            上级目录
          </Button>
          <div className="flex flex-wrap items-center gap-0.5 rounded-lg bg-slate-100 px-2 py-1 font-mono text-xs dark:bg-slate-900">
            {breadcrumbs.map((bc, idx) => (
              <React.Fragment key={bc.path || "root"}>
                {idx > 0 && <span className="text-slate-500">/</span>}
                <button
                  type="button"
                  onClick={() => setFilePath(bc.path)}
                  className="rounded px-1 text-indigo-600 hover:bg-indigo-500/15 dark:text-indigo-300 cursor-pointer"
                >
                  {bc.label === "/" ? "root" : bc.label}
                </button>
              </React.Fragment>
            ))}
          </div>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              setFilePath(pathInput.trim().replace(/^\/+/, ""));
            }}
            className="hidden items-center gap-1 sm:flex"
          >
            <input
              value={pathInput}
              onChange={(e) => setPathInput(e.target.value)}
              placeholder="/content"
              className="w-44 rounded border border-slate-300 bg-white px-2 py-1 font-mono text-xs text-slate-800 dark:border-slate-700 dark:bg-slate-950 dark:text-slate-100"
            />
            <Button type="submit" size="sm" variant="ghost">
              跳转
            </Button>
          </form>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="relative">
            <Search className="pointer-events-none absolute left-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-400" />
            <input
              value={filterQuery}
              onChange={(e) => setFilterQuery(e.target.value)}
              placeholder="筛选文件名..."
              className="w-36 rounded border border-slate-300 bg-white py-1 pl-7 pr-2 text-xs text-slate-800 dark:border-slate-700 dark:bg-slate-950 dark:text-white"
            />
          </div>
          <input
            value={newFolder}
            onChange={(e) => setNewFolder(e.target.value)}
            placeholder="新文件夹名"
            className="w-28 rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-800 dark:border-slate-700 dark:bg-slate-950 dark:text-white"
          />
          <Button
            size="sm"
            variant="secondary"
            onClick={async () => {
              if (!newFolder.trim()) return;
              await apiFetch(`/api/v1/sessions/${encodeURIComponent(endpoint)}/files/mkdir`, {
                method: "POST",
                body: JSON.stringify({ dir_path: filePath, folder_name: newFolder }),
              });
              setNewFolder("");
              refetchFiles();
              showToast("文件夹已创建");
            }}
          >
            <FolderPlus className="h-3.5 w-3.5" /> 新建
          </Button>
          <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-500">
            <Upload className="h-3.5 w-3.5" /> {uploading ? "上传中..." : "上传文件"}
            <input
              type="file"
              multiple
              className="hidden"
              onChange={(e) => {
                void uploadFiles(e.target.files);
                e.target.value = "";
              }}
            />
          </label>
          <Button size="sm" variant="ghost" onClick={() => refetchFiles()} title="刷新">
            <RefreshCw className={`h-3.5 w-3.5 ${isFetching ? "animate-spin" : ""}`} />
          </Button>
        </div>
      </div>

      {/* Multi-select batch toolbar & Toast */}
      {(selectedItems.length > 0 || toast) && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-indigo-500/30 bg-indigo-500/10 px-3 py-2 text-xs">
          <div className="flex flex-wrap items-center gap-2">
            {selectedItems.length > 0 && (
              <>
                <span className="font-semibold text-indigo-300">已选择 {selectedItems.length} 项</span>
                <Button size="sm" variant="secondary" onClick={() => openChmodModal(selectedItems)}>
                  <KeyRound className="h-3.5 w-3.5" /> 批量改权限
                </Button>
                <Button size="sm" variant="danger" onClick={() => handleBatchDelete(selectedItems)}>
                  <Trash2 className="h-3.5 w-3.5" /> 批量删除
                </Button>
                <Button size="sm" variant="ghost" onClick={() => setSelectedPaths([])}>
                  取消选择
                </Button>
              </>
            )}
          </div>
          {toast && (
            <span className="inline-flex items-center gap-1 font-medium text-emerald-400">
              <Check className="h-3.5 w-3.5" /> {toast}
            </span>
          )}
        </div>
      )}

      {/* Drag & Drop File Table */}
      <div
        onDragOver={(e) => {
          e.preventDefault();
          setDragOver(true);
        }}
        onDragLeave={() => setDragOver(false)}
        onDrop={(e) => {
          e.preventDefault();
          setDragOver(false);
          void uploadFiles(e.dataTransfer.files);
        }}
        className={`relative overflow-x-auto rounded-lg border transition ${
          dragOver ? "border-indigo-500 bg-indigo-500/5" : "border-slate-200 dark:border-slate-800"
        }`}
      >
        <table className="w-full text-left text-xs">
          <thead className="border-b border-slate-200 bg-slate-50 text-slate-500 dark:border-slate-800 dark:bg-slate-900/60 dark:text-slate-400">
            <tr>
              <th className="w-8 p-2">
                <input
                  type="checkbox"
                  checked={allChecked}
                  onChange={toggleSelectAll}
                  className="rounded border-slate-600 cursor-pointer"
                />
              </th>
              <th className="p-2">名称（右键更多操作）</th>
              <th className="p-2">权限</th>
              <th className="hidden p-2 md:table-cell">属主</th>
              <th className="p-2">大小</th>
              <th className="hidden p-2 sm:table-cell">修改时间</th>
              <th className="p-2 text-right">操作</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-200/70 dark:divide-slate-800/70">
            {items.map((f) => {
              const checked = selectedSet.has(f.path);
              const isCode = isTemplateCandidate(f.name);
              return (
                <tr
                  key={f.path}
                  onContextMenu={(e) => {
                    e.preventDefault();
                    setCtxMenu({ x: e.clientX, y: e.clientY, item: f });
                  }}
                  className={`transition ${
                    checked
                      ? "bg-indigo-500/10"
                      : "hover:bg-slate-100/70 dark:hover:bg-slate-800/40"
                  }`}
                >
                  <td className="p-2">
                    <input
                      type="checkbox"
                      checked={checked}
                      onChange={() => toggleSelect(f.path)}
                      className="rounded border-slate-600 cursor-pointer"
                    />
                  </td>
                  <td className="p-2">
                    {f.type === "directory" ? (
                      <button
                        type="button"
                        onClick={() => setFilePath(f.path)}
                        className="flex items-center gap-1.5 font-medium text-sky-500 hover:underline dark:text-sky-400 cursor-pointer"
                      >
                        <Folder className="h-4 w-4 shrink-0" />
                        <span>{f.name}/</span>
                        {f.is_symlink && f.symlink_target && (
                          <span className="font-mono text-[10px] text-slate-500">→ {f.symlink_target}</span>
                        )}
                      </button>
                    ) : (
                      <button
                        type="button"
                        onClick={() => openPreview(f)}
                        className="flex items-center gap-1.5 text-left text-slate-800 hover:text-indigo-500 dark:text-slate-200 dark:hover:text-indigo-400 cursor-pointer"
                      >
                        {isCode ? (
                          <FileCode2 className="h-4 w-4 shrink-0 text-indigo-400" />
                        ) : (
                          <FileText className="h-4 w-4 shrink-0 text-slate-400" />
                        )}
                        <span>{f.name}</span>
                        {f.is_symlink && f.symlink_target && (
                          <span className="font-mono text-[10px] text-slate-500">→ {f.symlink_target}</span>
                        )}
                      </button>
                    )}
                  </td>
                  <td className="p-2">
                    {f.perms || f.mode ? (
                      <button
                        type="button"
                        onClick={() => openChmodModal([f])}
                        title="点击修改权限 (chmod)"
                        className="inline-flex items-center gap-1 rounded bg-slate-200/70 px-1.5 py-0.5 font-mono text-[11px] text-slate-700 hover:bg-indigo-500/20 hover:text-indigo-300 dark:bg-slate-800 dark:text-slate-300 cursor-pointer"
                      >
                        <span>{f.perms || ""}</span>
                        {f.mode && <span className="text-indigo-400">{f.mode}</span>}
                      </button>
                    ) : (
                      <span className="text-slate-500">--</span>
                    )}
                  </td>
                  <td className="hidden p-2 font-mono text-[11px] text-slate-500 md:table-cell">
                    {f.owner ? `${f.owner}:${f.group || f.owner}` : "--"}
                  </td>
                  <td className="p-2 font-mono text-slate-500 dark:text-slate-400">
                    {f.type === "directory" ? "-" : formatBytes(f.size)}
                  </td>
                  <td className="hidden p-2 font-mono text-[11px] text-slate-500 sm:table-cell">
                    {f.last_modified ? new Date(f.last_modified).toLocaleString() : "--"}
                  </td>
                  <td className="p-2 text-right">
                    <div className="inline-flex items-center gap-0.5">
                      <Button
                        size="sm"
                        variant="ghost"
                        title="重命名"
                        onClick={() => {
                          setRenameTarget(f);
                          setRenameValue(f.name);
                        }}
                      >
                        <Edit3 className="h-3.5 w-3.5" />
                      </Button>
                      <Button size="sm" variant="ghost" title="修改权限" onClick={() => openChmodModal([f])}>
                        <KeyRound className="h-3.5 w-3.5" />
                      </Button>
                      {f.type === "file" && (
                        <>
                          {isCode && (
                            <Button
                              size="sm"
                              variant="ghost"
                              title="存入本地模板库"
                              onClick={() => saveAsLocalTemplate(f)}
                            >
                              <BookmarkPlus className="h-3.5 w-3.5 text-indigo-400" />
                            </Button>
                          )}
                          <Button size="sm" variant="ghost" onClick={() => onPinLog(f.path)} title="钉选到实时日志">
                            <Pin className="h-3.5 w-3.5 text-amber-400" />
                          </Button>
                          <a
                            href={`/api/v1/sessions/${encodeURIComponent(endpoint)}/files/download?path=${encodeURIComponent(f.path)}`}
                          >
                            <Button size="sm" variant="ghost" title="下载">
                              <Download className="h-3.5 w-3.5" />
                            </Button>
                          </a>
                        </>
                      )}
                      <Button size="sm" variant="ghost" title="删除" onClick={() => handleBatchDelete([f])}>
                        <Trash2 className="h-3.5 w-3.5 text-rose-500" />
                      </Button>
                    </div>
                  </td>
                </tr>
              );
            })}
            {items.length === 0 && (
              <tr>
                <td colSpan={7} className="p-6 text-center text-slate-500">
                  目录为空或无匹配项（支持拖拽文件到此区域直接上传）
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      {/* Right-click Context Menu */}
      {ctxMenu && (
        <div
          style={{
            left: Math.min(ctxMenu.x, window.innerWidth - 200),
            top: Math.min(ctxMenu.y, window.innerHeight - 280),
          }}
          className="fixed z-50 w-48 rounded-lg border border-slate-700 bg-slate-900/95 p-1 text-xs text-slate-200 shadow-2xl backdrop-blur"
          onClick={(e) => e.stopPropagation()}
        >
          <div className="truncate border-b border-slate-800 px-2.5 py-1 text-[11px] font-semibold text-slate-400">
            {ctxMenu.item.name}
          </div>
          {ctxMenu.item.type === "directory" ? (
            <button
              type="button"
              onClick={() => {
                setFilePath(ctxMenu.item.path);
                setCtxMenu(null);
              }}
              className="flex w-full items-center gap-2 rounded px-2.5 py-1.5 text-left hover:bg-slate-800 cursor-pointer"
            >
              <Folder className="h-3.5 w-3.5 text-sky-400" /> 进入目录
            </button>
          ) : (
            <>
              <button
                type="button"
                onClick={() => {
                  const target = ctxMenu.item;
                  setCtxMenu(null);
                  void openPreview(target);
                }}
                className="flex w-full items-center gap-2 rounded px-2.5 py-1.5 text-left hover:bg-slate-800 cursor-pointer"
              >
                <FileText className="h-3.5 w-3.5" /> 预览 / 在线编辑
              </button>
              <a
                href={`/api/v1/sessions/${encodeURIComponent(endpoint)}/files/download?path=${encodeURIComponent(ctxMenu.item.path)}`}
                onClick={() => setCtxMenu(null)}
                className="flex w-full items-center gap-2 rounded px-2.5 py-1.5 text-left hover:bg-slate-800"
              >
                <Download className="h-3.5 w-3.5" /> 下载文件
              </a>
            </>
          )}
          <button
            type="button"
            onClick={() => {
              setRenameTarget(ctxMenu.item);
              setRenameValue(ctxMenu.item.name);
              setCtxMenu(null);
            }}
            className="flex w-full items-center gap-2 rounded px-2.5 py-1.5 text-left hover:bg-slate-800 cursor-pointer"
          >
            <Edit3 className="h-3.5 w-3.5" /> 重命名
          </button>
          <button
            type="button"
            onClick={() => {
              openChmodModal([ctxMenu.item]);
              setCtxMenu(null);
            }}
            className="flex w-full items-center gap-2 rounded px-2.5 py-1.5 text-left hover:bg-slate-800 cursor-pointer"
          >
            <KeyRound className="h-3.5 w-3.5" /> 修改权限 (chmod)
          </button>
          <button
            type="button"
            onClick={() => {
              void copyAbsPath(ctxMenu.item);
              setCtxMenu(null);
            }}
            className="flex w-full items-center gap-2 rounded px-2.5 py-1.5 text-left hover:bg-slate-800 cursor-pointer"
          >
            <Copy className="h-3.5 w-3.5" /> 复制绝对路径
          </button>
          {ctxMenu.item.type === "file" && (
            <>
              <button
                type="button"
                onClick={() => {
                  onPinLog(ctxMenu.item.path);
                  setCtxMenu(null);
                }}
                className="flex w-full items-center gap-2 rounded px-2.5 py-1.5 text-left hover:bg-slate-800 cursor-pointer"
              >
                <Pin className="h-3.5 w-3.5 text-amber-400" /> 钉选到实时日志
              </button>
              {isTemplateCandidate(ctxMenu.item.name) && (
                <button
                  type="button"
                  onClick={() => {
                    const target = ctxMenu.item;
                    setCtxMenu(null);
                    void saveAsLocalTemplate(target);
                  }}
                  className="flex w-full items-center gap-2 rounded px-2.5 py-1.5 text-left hover:bg-slate-800 cursor-pointer"
                >
                  <BookmarkPlus className="h-3.5 w-3.5 text-indigo-400" /> 存入本地模板库
                </button>
              )}
            </>
          )}
          <div className="my-1 border-t border-slate-800" />
          <button
            type="button"
            onClick={() => {
              const target = ctxMenu.item;
              setCtxMenu(null);
              void handleBatchDelete([target]);
            }}
            className="flex w-full items-center gap-2 rounded px-2.5 py-1.5 text-left text-rose-400 hover:bg-rose-500/15 cursor-pointer"
          >
            <Trash2 className="h-3.5 w-3.5" /> 删除
          </button>
        </div>
      )}

      {/* File Preview & Inline Editor Modal */}
      <Modal
        open={!!previewFile}
        title={`文件预览 · /${previewFile?.path || ""}`}
        onClose={() => {
          setPreviewFile(null);
          setIsEditing(false);
        }}
        maxWidth="max-w-4xl"
      >
        {previewFile && (
          <div className="space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <div className="flex items-center gap-2">
                <Badge>{formatBytes(previewFile.size)}</Badge>
                {previewFile.truncated && <Badge tone="amber">仅预览前 512KB</Badge>}
                {previewFile.is_binary && <Badge tone="rose">二进制文件</Badge>}
              </div>
              <div className="flex gap-1.5">
                {!previewFile.is_binary && !previewFile.truncated && !isEditing && (
                  <Button size="sm" variant="secondary" onClick={() => setIsEditing(true)}>
                    <Edit3 className="h-3.5 w-3.5" /> 编辑文件
                  </Button>
                )}
                {isEditing && (
                  <>
                    <Button size="sm" onClick={savePreviewEdit} disabled={savingEdit}>
                      <Save className="h-3.5 w-3.5" /> {savingEdit ? "保存中..." : "保存修改"}
                    </Button>
                    <Button
                      size="sm"
                      variant="secondary"
                      onClick={() => {
                        setEditDraft(previewFile.content || "");
                        setIsEditing(false);
                      }}
                    >
                      取消编辑
                    </Button>
                  </>
                )}
              </div>
            </div>
            {isEditing ? (
              <textarea
                value={editDraft}
                onChange={(e) => setEditDraft(e.target.value)}
                rows={22}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 p-3 font-mono text-xs text-slate-100 focus:border-indigo-500 focus:outline-none"
              />
            ) : (
              <pre className="max-h-[65vh] overflow-auto rounded-lg bg-slate-950 p-3 font-mono text-xs text-slate-200 whitespace-pre-wrap">
                {previewFile.content}
              </pre>
            )}
          </div>
        )}
      </Modal>

      {/* Rename Modal */}
      <Modal
        open={!!renameTarget}
        title="重命名文件 / 目录"
        onClose={() => setRenameTarget(null)}
        maxWidth="max-w-md"
      >
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void submitRename();
          }}
          className="space-y-3 text-xs"
        >
          <div className="font-mono text-slate-400">当前路径：/{renameTarget?.path}</div>
          <div>
            <label className="mb-1 block text-slate-400">新名称</label>
            <input
              value={renameValue}
              onChange={(e) => setRenameValue(e.target.value)}
              autoFocus
              required
              className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-white"
            />
          </div>
          <div className="flex justify-end gap-2">
            <Button type="button" size="sm" variant="secondary" onClick={() => setRenameTarget(null)}>
              取消
            </Button>
            <Button type="submit" size="sm" disabled={renaming || !renameValue.trim()}>
              {renaming ? "重命名中..." : "确认重命名"}
            </Button>
          </div>
        </form>
      </Modal>

      {/* Chmod Modal */}
      <Modal
        open={!!chmodTargets}
        title={`修改权限 (chmod) · 共 ${chmodTargets?.length || 0} 项`}
        onClose={() => setChmodTargets(null)}
        maxWidth="max-w-md"
      >
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void submitChmod();
          }}
          className="space-y-3 text-xs"
        >
          <div className="max-h-24 overflow-y-auto rounded bg-slate-950 p-2 font-mono text-[11px] text-slate-300">
            {(chmodTargets || []).map((t) => (
              <div key={t.path}>/{t.path}</div>
            ))}
          </div>
          <div>
            <label className="mb-1 block text-slate-400">八进制权限值（如 755 / 0644）</label>
            <input
              value={chmodMode}
              onChange={(e) => setChmodMode(e.target.value)}
              pattern="^[0-7]{3,4}$"
              required
              className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-white"
            />
          </div>
          <div className="flex flex-wrap gap-1.5">
            {CHMOD_PRESETS.map((p) => (
              <button
                key={p.mode}
                type="button"
                onClick={() => setChmodMode(p.mode)}
                className={`rounded border px-2 py-1 font-mono text-[11px] cursor-pointer ${
                  chmodMode === p.mode
                    ? "border-indigo-500 bg-indigo-600 text-white"
                    : "border-slate-700 bg-slate-900 text-slate-300 hover:border-indigo-400"
                }`}
              >
                {p.label}
              </button>
            ))}
          </div>
          {(chmodTargets || []).some((t) => t.type === "directory") && (
            <label className="flex cursor-pointer items-center gap-2 text-slate-300">
              <input
                type="checkbox"
                checked={chmodRecursive}
                onChange={(e) => setChmodRecursive(e.target.checked)}
                className="rounded border-slate-600"
              />
              递归应用到目录内所有子文件 (-R)
            </label>
          )}
          <div className="flex justify-end gap-2">
            <Button type="button" size="sm" variant="secondary" onClick={() => setChmodTargets(null)}>
              取消
            </Button>
            <Button type="submit" size="sm" disabled={chmodSaving}>
              {chmodSaving ? "应用中..." : "应用权限"}
            </Button>
          </div>
        </form>
      </Modal>
    </Card>
  );
}
