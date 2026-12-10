import React, { useEffect, useState } from "react";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { apiFetch, User } from "./api/client";
import { Layout } from "./components/Layout";
import { UiProvider } from "./i18n";
import { AccountsPage } from "./pages/AccountsPage";
import { AuditPage } from "./pages/AuditPage";
import { LoginPage, SetupPage } from "./pages/AuthPages";
import { DashboardPage } from "./pages/DashboardPage";
import { ForwardsPage } from "./pages/ForwardsPage";
import { SessionDetailPage } from "./pages/SessionDetailPage";
import { SessionsPage } from "./pages/SessionsPage";
import { SettingsPage } from "./pages/SettingsPage";
import { SourcesPage } from "./pages/SourcesPage";
import { WebhooksPage } from "./pages/WebhooksPage";

const queryClient = new QueryClient({
  defaultOptions: {
    queries: { retry: 1, staleTime: 5000 },
  },
});

function AppInner() {
  const [booting, setBooting] = useState(true);
  const [initialized, setInitialized] = useState(true);
  const [demoMode, setDemoMode] = useState(false);
  const [proxyBaseDomain, setProxyBaseDomain] = useState<string | null>(null);
  const [user, setUser] = useState<User | null>(null);

  useEffect(() => {
    (async () => {
      try {
        const st = await apiFetch<{ initialized: boolean; demo_mode: boolean; proxy_base_domain?: string | null }>(
          "/api/v1/auth/status"
        );
        setInitialized(st.initialized);
        setDemoMode(st.demo_mode);
        setProxyBaseDomain(st.proxy_base_domain ?? null);
        if (st.initialized) {
          try {
            const me = await apiFetch<User>("/api/v1/auth/me");
            setUser(me);
          } catch {
            setUser(null);
          }
        }
      } finally {
        setBooting(false);
      }
    })();
  }, []);

  if (booting) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-950 text-sm text-slate-400">
        正在连接 Colab Hub...
      </div>
    );
  }

  if (!initialized) {
    return (
      <SetupPage
        onComplete={(u) => {
          setInitialized(true);
          setUser(u);
        }}
      />
    );
  }

  if (!user) {
    return <LoginPage proxyBaseDomain={proxyBaseDomain} onLogin={(u) => setUser(u)} />;
  }

  return (
    <BrowserRouter>
      <Routes>
        <Route element={<Layout user={user} demoMode={demoMode} onLogout={() => setUser(null)} />}>
          <Route path="/" element={<DashboardPage />} />
          <Route path="/sessions" element={<SessionsPage />} />
          <Route path="/sessions/:endpoint" element={<SessionDetailPage />} />
          <Route path="/sources" element={<SourcesPage />} />
          <Route path="/accounts" element={<AccountsPage />} />
          <Route path="/forwards" element={<ForwardsPage />} />
          <Route path="/webhooks" element={<WebhooksPage />} />
          <Route path="/audit" element={<AuditPage />} />
          <Route path="/settings" element={<SettingsPage currentUser={user} />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Route>
      </Routes>
    </BrowserRouter>
  );
}

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <UiProvider>
        <AppInner />
      </UiProvider>
    </QueryClientProvider>
  );
}
