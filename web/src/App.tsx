import { useEffect, useState } from "react";
import { api, getToken, setToken, Unauthorized, type GatewayConfig } from "./api";
import { NavLink, Routes, Route, Navigate } from "react-router-dom";
import Chat from "./pages/Chat";
import Approvals from "./pages/Approvals";
import Ooda from "./pages/Ooda";
import Observe from "./pages/Observe";
import Config from "./pages/Config";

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
          太一
          <small>Taiyi · Agent OS</small>
        </div>
        <NavLink to="/" end className={({ isActive }) => "navlink" + (isActive ? " active" : "")}>
          对话
        </NavLink>
        <NavLink to="/approvals" className={({ isActive }) => "navlink" + (isActive ? " active" : "")}>
          人工审批
        </NavLink>
        <NavLink to="/ooda" className={({ isActive }) => "navlink" + (isActive ? " active" : "")}>
          OODA 审查
        </NavLink>
        <NavLink to="/observe" className={({ isActive }) => "navlink" + (isActive ? " active" : "")}>
          记忆 / 指标
        </NavLink>
        <NavLink to="/config" className={({ isActive }) => "navlink" + (isActive ? " active" : "")}>
          配置
        </NavLink>
        {getToken() && (
          <button className="secondary signout" onClick={() => { setToken(""); setConfig(null); }}>
            退出登录
          </button>
        )}
      </aside>
      <main className="main">
        <Routes>
          <Route path="/" element={<Chat config={config} />} />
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
