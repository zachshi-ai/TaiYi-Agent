// Never migrate a legacy bearer token into a new session.
const tokenKey = "taiyi_token";
let sessionToken = "";
try {
  localStorage.removeItem(tokenKey);
  sessionToken = sessionStorage.getItem(tokenKey) || "";
} catch { /* Storage disabled. Keep credentials in memory only. */ }

export const getToken = () => sessionToken;

export function setToken(token: string) {
  sessionToken = token;
  try {
    if (token) sessionStorage.setItem(tokenKey, token);
    else sessionStorage.removeItem(tokenKey);
  } catch { /* In-memory fallback. */ }
}

export class Unauthorized extends Error {}

export type OperatingMode = "quality" | "balanced" | "efficiency";
interface ModelSettings {
  runtime_mode: string;
  operating_mode: OperatingMode;
  provider: string;
  executor: string;
  model: string | null;
  quality_model: string | null;
  balanced_model: string | null;
  efficiency_model: string | null;
  base_url: string | null;
  api_key_set: boolean;
}

export interface GatewayConfig extends ModelSettings {
  base_dir: string | null;
  config_path: string | null;
  validation_authorities: { name: string; environment: string; network_access: boolean; expected_login?: string }[];
  saved: (ModelSettings & { api_key_managed: boolean }) | null;
}

export async function req(path: string, opts: RequestInit = {}, token = getToken()): Promise<any> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...(opts.headers as Record<string, string>),
  };
  if (token) headers["Authorization"] = `Bearer ${token}`;
  const resp = await fetch(path, { ...opts, headers, cache: "no-store", redirect: "error" });
  if (resp.status === 401) {
    if (token === getToken()) {
      setToken("");
      window.dispatchEvent(new Event("taiyi:unauthorized"));
    }
    throw new Unauthorized();
  }
  const text = await resp.text();
  let body: any = text;
  try {
    body = JSON.parse(text);
  } catch {
    /* keep raw text (e.g. /metrics) */
  }
  if (!resp.ok) {
    const msg = body?.error || resp.statusText;
    throw new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
  }
  return body;
}

export const api = {
  // tasks / chat
  submitTask: (
    prompt: string,
    scenario?: string,
    sessionId?: string,
    operatingMode?: OperatingMode,
    expectedExecutor?: string,
  ) =>
    req("/v1/tasks", {
      method: "POST",
      body: JSON.stringify({
        prompt,
        scenario,
        session_id: sessionId,
        operating_mode: operatingMode,
        expected_executor: expectedExecutor,
      }),
    }),

  // approvals
  listApprovals: () => req("/v1/approvals"),
  resolveApproval: (approvalId: string, decision: "approve" | "reject") =>
    req("/v1/approvals/resolve", {
      method: "POST",
      body: JSON.stringify({ approval_id: approvalId, decision }),
    }),

  // OODA review
  listPending: () => req("/v1/review/pending"),
  resolveReview: (id: number, action: "approve" | "reject") =>
    req(`/v1/review/${id}/${action}`, { method: "POST", body: "{}" }),
  trajectories: () => req("/v1/trajectories"),
  report: () => req("/v1/report"),

  // observe
  sessions: () => req("/v1/sessions"),
  sessionMessages: (id: string) => req(`/v1/sessions/${encodeURIComponent(id)}/messages`),
  memories: () => req("/v1/memories"),
  skills: () => req("/v1/skills"),
  metricsJson: () => req("/v1/metrics.json"),

  // config
  getConfig: (token?: string, signal?: AbortSignal): Promise<GatewayConfig> =>
    req("/v1/config", { signal }, token),
  putConfig: (updates: Record<string, any>) =>
    req("/v1/config", { method: "PUT", body: JSON.stringify(updates) }),
  testConfig: (cfg: Record<string, any>) =>
    req("/v1/config/test", { method: "POST", body: JSON.stringify(cfg) }),
};
