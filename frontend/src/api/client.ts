/** Typed HTTP, SSE, and WebSocket API client for Colab Hub. */

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

export async function apiFetch<T = any>(
  path: string,
  options: RequestInit = {}
): Promise<T> {
  const headers = new Headers(options.headers || {});
  if (
    options.body &&
    !(options.body instanceof FormData) &&
    !headers.has("Content-Type")
  ) {
    headers.set("Content-Type", "application/json");
  }
  const resp = await fetch(path, {
    ...options,
    headers,
    credentials: "include",
  });
  if (!resp.ok) {
    let msg = `HTTP ${resp.status}`;
    try {
      const err = await resp.json();
      msg = err.detail || err.error || JSON.stringify(err);
    } catch {
      const txt = await resp.text().catch(() => "");
      if (txt) msg = txt.slice(0, 300);
    }
    throw new ApiError(resp.status, msg);
  }
  if (resp.status === 204) return undefined as T;
  return resp.json() as Promise<T>;
}

export function buildWsUrl(path: string): string {
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  return `${proto}//${window.location.host}${path}`;
}

export interface User {
  id: string;
  username: string;
  display_name: string;
  role: "admin" | "user";
  is_active: boolean;
  created_at: string;
  last_login_at?: string | null;
}

export interface GoogleAccount {
  id: string;
  email: string;
  label: string;
  status: string;
  last_error?: string | null;
  balance_cu?: number | null;
  rate_cu_per_hour?: number | null;
  assignments_count: number;
  runway_hours?: number | null;
  low_balance_threshold_cu?: number | null;
  balance_floor_cu?: number | null;
  use_public_api: boolean;
  last_polled_at?: string | null;
}

export interface RuntimeMetrics {
  sampled_at?: string;
  ram_used_gib: number;
  ram_total_gib: number;
  vram_used_gib: number;
  vram_total_gib: number;
  gpu_util_pct?: number | null;
  disk_used_gib: number;
  disk_total_gib: number;
  proxy_latency_ms?: number | null;
  kernel_busy: boolean;
}

export interface SessionItem {
  id: string;
  endpoint: string;
  google_account_id: string;
  account_email?: string | null;
  alias: string;
  group_name: string;
  tags: string[];
  notes: string;
  accelerator: string;
  variant: string;
  machine_shape: string;
  gpu_name?: string | null;
  vram_mib?: number | null;
  status: "running" | "idle" | "stopping" | "orphan" | "stopped";
  managed: boolean;
  uptime_sec: number;
  idle_sec: number;
  estimated_rate_cu_h?: number | null;
  spend_accrued_cu: number;
  keep_alive_enabled: boolean;
  keep_alive_interval_min: number;
  auto_stop_idle_min?: number | null;
  max_runtime_min?: number | null;
  spend_cap_cu?: number | null;
  watchdog_armed: boolean;
  watchdog_deadline_at?: string | null;
  pinned_logs: string[];
  colab_url: string;
  latest_metrics?: RuntimeMetrics | null;
  metrics_history?: RuntimeMetrics[];
  created_at?: string | null;
  started_at?: string | null;
  stopped_at?: string | null;
}

export interface PortForwardItem {
  id: string;
  slug?: string | null;
  endpoint: string;
  label: string;
  remote_port: number;
  local_host: string;
  local_port?: number | null;
  protocol: "http" | "tcp";
  status: string;
  proxy_url?: string | null;
  subdomain_url?: string | null;
  last_error?: string | null;
  created_at?: string | null;
}

export interface JobRunItem {
  id: string;
  endpoint?: string | null;
  source_type: string;
  source_ref: string;
  kind: string;
  setup_script_ref?: string | null;
  parameters: Record<string, any>;
  status: string;
  remote_log_path?: string | null;
  output_files: string[];
  progress_pct?: number | null;
  latest_metrics: Record<string, number>;
  error_message?: string | null;
  created_at?: string | null;
  started_at?: string | null;
  finished_at?: string | null;
}

export interface WebhookItem {
  id: string;
  name: string;
  provider: string;
  url: string;
  has_secret: boolean;
  events: string[];
  is_active: boolean;
  cooldown_sec: number;
  created_at?: string | null;
}
