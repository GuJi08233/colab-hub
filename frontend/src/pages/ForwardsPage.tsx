import React from "react";
import { useQuery } from "@tanstack/react-query";
import { apiFetch, SessionItem } from "../api/client";
import { PortForwardsPanel } from "../components/PortForwardsPanel";

export function ForwardsPage() {
  const { data: sessions = [] } = useQuery<SessionItem[]>({
    queryKey: ["sessions", "active"],
    queryFn: () => apiFetch<SessionItem[]>("/api/v1/sessions"),
  });

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-xl font-bold">端口转发与分享代理</h1>
        <p className="text-xs text-slate-500 dark:text-slate-400">
          自动扫描 Colab VM 中运行的服务端口，一键映射为{" "}
          <code className="text-indigo-400">{window.location.origin}/p/路径名/</code> 或独立子域名，支持按需切换{" "}
          <span className="font-medium text-slate-300">仅面板认证 / 公开免登录分享 / 自定义认证请求头</span>，方便分享给朋友或供外部 API 调用。
        </p>
      </div>

      <PortForwardsPanel sessions={sessions} />
    </div>
  );
}
