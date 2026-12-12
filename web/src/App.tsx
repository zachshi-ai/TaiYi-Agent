import { useEffect, useState } from "react";
import { api, getToken, setToken, Unauthorized, type GatewayConfig } from "./api";
import { NavLink, Routes, Route, Navigate } from "react-router-dom";
import Workbench from "./pages/Workbench";
import Plugins from "./pages/Plugins";
import Chat from "./pages/Chat";
import Approvals from "./pages/Approvals";
import Ooda from "./pages/Ooda";
import Observe from "./pages/Observe";
import Config from "./pages/Config";

const navigation = [
  ["/", "工作台", "M3 4h18v16H3zM3 10h18m-12 0v10"],
  ["/plugins", "插件", "M3 4h6a3 3 0 1 1 6 0h5v6a3 3 0 1 1 0 6v5h-6a3 3 0 1 0-6 0H3v-6a3 3 0 1 0 0-6z"],
  ["/chat", "对话", "M3 5h18v13H9l-6 4zM7 10h10m-10 4h6"],
  ["/approvals", "人工审批", "M9 4H5v17h14V4h-4M9 2h6v5H9zm-1 12 3 3 5-6"],
  ["/ooda", "OODA 审查", "M4 9a8 8 0 0 1 15-2l2 3m0-6v6h-6m5 5a8 8 0 0 1-15 2l-2-3m0 6v-6h6"],
  ["/observe", "记忆 / 指标", "M3 3v18h18M8 16v-4m5 4V6m5 10V9"],
  ["/config", "配置", "M3 7h4m4 0h10M3 17h10m4 0h4M11 7a2 2 0 1 1-4 0 2 2 0 1 1 4 0m6 10a2 2 0 1 1-4 0 2 2 0 1 1 4 0"],
] as const;

export default function App() {
  const [config, setConfig] = useState<GatewayConfig | null>(null);

  useEffect(() => {
    const lock = () => setConfig(null);
    window.addEventListener("taiyi:unauthorized", lock);
    return () => window.removeEventListener("taiyi:unauthorized", lock);
  }, []);

  if (!config) return <Connect onConnect={setConfig} />;
  return (
    <div className="app">
      <aside className="sidebar">
        <div className="brand">
          <svg aria-hidden="true" viewBox="0 0 36 36" width="36" height="36">
            <rect width="36" height="36" rx="11" fill="#155948" />
            <path d="M7 16h22M18 7c0 10-2 15-10 20m10-14c0 6 5 11 10 14" fill="none" stroke="#fff" strokeWidth="2.4" strokeLinecap="round" />
            <circle cx="18" cy="26" r="2.4" fill="#f4c68c" />
          </svg>
          <span>太一 <small>TAIYI</small></span>
        </div>
        <nav aria-label="主导航">
          {navigation.map(([path, label, icon]) => (
            <NavLink to={path} key={path} end className={({ isActive }) => "navlink" + (isActive ? " active" : "")}>
              <svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none"
                stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round">
                <path d={icon} />
              </svg>
              {label}
            </NavLink>
          ))}
        </nav>
        {getToken() && (
          <button className="secondary signout" onClick={() => { setToken(""); setConfig(null); }}>
            退出登录
          </button>
        )}
      </aside>
      <main className="main">
        <Routes>
          <Route path="/" element={<Workbench />} />
          <Route path="/plugins" element={<Plugins />} />
          <Route path="/chat" element={<Chat config={config} />} />
          <Route path="/approvals" element={<Approvals />} />
          <Route path="/ooda" element={<Ooda />} />
          <Route path="/observe" element={<Observe />} />
          <Route path="/config" element={<Config config={config} onReload={setConfig} />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </main>
    </div>
  );
}

// Probe the authenticated config route before mounting pages or sending tasks.
function Connect({ onConnect }: { onConnect: (config: GatewayConfig) => void }) {
  const [token, setInput] = useState("");
  const [locked, setLocked] = useState(false);
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState("");

  const connect = async (candidate: string, signal?: AbortSignal) => {
    setBusy(true);
    setError("");
    try {
      const config = await api.getConfig(candidate, signal);
      if (signal?.aborted) return;
      setToken(candidate);
      onConnect(config);
    } catch (e) {
      if (signal?.aborted) return;
      if (e instanceof Unauthorized) {
        setLocked(true);
        if (candidate) setError("访问令牌无效或已过期，请重新输入。");
      } else {
        setError("暂时无法连接太一，请确认服务已启动。");
      }
      setBusy(false);
    }
  };

  useEffect(() => {
    const controller = new AbortController();
    connect(getToken(), controller.signal);
    return () => controller.abort();
  }, []);

  return (
    <main className="connect">
      <form className="card" onSubmit={(e) => {
        e.preventDefault();
        if (!busy) connect(locked ? token.trim() : getToken());
      }}>
        <div className="brand">太一<small>Taiyi · Agent OS</small></div>
        {locked && (
          <>
            <h1><label htmlFor="token">输入访问令牌</label></h1>
            <p className="subtitle">使用启动服务时设置的 Bearer token。验证通过后，仅在当前标签页保留。</p>
            <input id="token" type="password" autoComplete="off" autoFocus required
              value={token} onChange={(e) => setInput(e.target.value)} disabled={busy} />
          </>
        )}
        {error && <p role="alert" className="error">{error}</p>}
        <button disabled={busy || (locked && !token.trim())}>
          {busy ? "连接中…" : locked ? "验证并进入" : "重新连接"}
        </button>
      </form>
    </main>
  );
}
