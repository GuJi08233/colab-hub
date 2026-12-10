import React, { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Download } from "lucide-react";
import { apiFetch } from "../api/client";
import { Badge, Button, Card } from "../components/UiKit";

export function AuditPage() {
  const [actionFilter, setActionFilter] = useState("");
  const [actorType, setActorType] = useState("");
  const [statusFilter, setStatusFilter] = useState("");

  const qs = new URLSearchParams({ limit: "100" });
  if (actionFilter) qs.set("action", actionFilter);
  if (actorType) qs.set("actor_type", actorType);
  if (statusFilter) qs.set("status", statusFilter);

  const { data } = useQuery({
    queryKey: ["audit", actionFilter, actorType, statusFilter],
    queryFn: () => apiFetch<{ total: number; items: any[] }>(`/api/v1/audit?${qs.toString()}`),
    refetchInterval: 15000,
  });

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-bold">操作审计日志</h1>
          <p className="text-xs text-slate-500 dark:text-slate-400">
            完整记录 Web 端、REST API、MCP Agent 与自动护栏的每一次敏感操作（敏感字段已自动脱敏）
          </p>
        </div>
        <div className="flex gap-2">
          <a href="/api/v1/audit/export?fmt=csv">
            <Button size="sm" variant="secondary">
              <Download className="h-3.5 w-3.5" /> 导出 CSV
            </Button>
          </a>
          <a href="/api/v1/audit/export?fmt=json">
            <Button size="sm" variant="secondary">
              <Download className="h-3.5 w-3.5" /> 导出 JSON
            </Button>
          </a>
        </div>
      </div>

      <Card className="flex flex-wrap gap-2 text-xs">
        <input
          value={actionFilter}
          onChange={(e) => setActionFilter(e.target.value)}
          placeholder="按动作过滤（如 session / file / auth）"
          className="w-60 rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
        />
        <select
          value={actorType}
          onChange={(e) => setActorType(e.target.value)}
          className="rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
        >
          <option value="">全部来源</option>
          <option value="web">web</option>
          <option value="api_key">api_key</option>
          <option value="mcp">mcp</option>
          <option value="guardrail">guardrail</option>
        </select>
        <select
          value={statusFilter}
          onChange={(e) => setStatusFilter(e.target.value)}
          className="rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-white"
        >
          <option value="">全部状态</option>
          <option value="success">success</option>
          <option value="failure">failure</option>
        </select>
        <span className="ml-auto self-center text-slate-400">共 {data?.total ?? 0} 条</span>
      </Card>

      <Card className="overflow-x-auto p-0">
        <table className="w-full text-left text-xs">
          <thead className="border-b border-slate-800 bg-slate-900 text-slate-400">
            <tr>
              <th className="p-3">时间</th>
              <th className="p-3">操作者 / 来源</th>
              <th className="p-3">动作</th>
              <th className="p-3">目标</th>
              <th className="p-3">IP</th>
              <th className="p-3">状态</th>
              <th className="p-3">详情</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-800/70">
            {(data?.items || []).map((row) => (
              <tr key={row.id} className="hover:bg-slate-800/30">
                <td className="p-3 whitespace-nowrap text-slate-400">
                  {new Date(row.timestamp).toLocaleString()}
                </td>
                <td className="p-3 whitespace-nowrap">
                  <span className="font-medium">{row.actor_username}</span>{" "}
                  <Badge tone={row.actor_type === "mcp" ? "indigo" : row.actor_type === "guardrail" ? "amber" : "slate"}>
                    {row.actor_type}
                  </Badge>
                </td>
                <td className="p-3 font-mono text-indigo-300">{row.action}</td>
                <td className="p-3 font-mono text-[11px] text-slate-400">
                  {row.target_type ? `${row.target_type}:${row.target_id || ""}` : "-"}
                </td>
                <td className="p-3 font-mono text-[11px] text-slate-400">{row.client_ip || "-"}</td>
                <td className="p-3">
                  <Badge tone={row.status === "success" ? "emerald" : "rose"}>{row.status}</Badge>
                </td>
                <td className="p-3 max-w-xs truncate font-mono text-[11px] text-slate-400" title={JSON.stringify(row.details)}>
                  {JSON.stringify(row.details)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>
    </div>
  );
}
