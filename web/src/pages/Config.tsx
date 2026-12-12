import { useState } from "react";
import { api, type GatewayConfig } from "../api";

interface Props {
  config: GatewayConfig;
  onReload: (config: GatewayConfig) => void;
}

export default function Config({ config, onReload }: Props) {
  return (
    <div>
      <h1>配置</h1>
      <p className="subtitle">保存配置后需退出并重启太一。环境变量和启动参数会覆盖文件中的对应设置。</p>
      <section className="card">
        <h2 style={{ marginTop: 0 }}>当前运行状态</h2>
        <div className="row">
          <span className="badge">对话工具 · {config.executor === "mock" ? "模拟执行" : "真实执行"}</span>
          <span className="badge">{config.runtime_mode}</span>
          <span className="badge">{config.operating_mode}</span>
          <span className="badge">{config.provider}</span>
          {config.model && <span className="badge">{config.model}</span>}
          {config.base_url && <span className="mono">{config.base_url}</span>}
        </div>
        <p className="muted">
          数据目录　{config.base_dir || "内存"} · API 密钥{config.api_key_set ? "已设置" : "未设置"}
        </p>
        <div className="row">
          <span className="muted">独立验证</span>
          {config.validation_authorities.length === 0 ? (
            <span className="badge warn">未配置（仅内部检查）</span>
          ) : config.validation_authorities.map((a) => (
            <span className="badge ok" key={a.name + a.environment}>
              {a.name} · {a.environment} · {a.network_access ? "网络只读" : "本地只读"}
              {a.expected_login && ` · 预期账号 ${a.expected_login}`}
            </span>
          ))}
        </div>
      </section>

      {config.config_path && config.saved ? (
        <ModelForm initial={config.saved} path={config.config_path} onReload={onReload} />
      ) : config.config_path ? (
        <div className="notice">无法读取配置文件，请检查文件格式与权限。当前运行不受影响。</div>
      ) : (
        <div className="notice">
          当前配置只读。如需在网页中修改，请先用 <code>taiyi init</code> 创建配置文件，
          再用 <code>taiyi serve --config taiyi.yaml</code> 启动。
        </div>
      )}
    </div>
  );
}

type Settings = NonNullable<GatewayConfig["saved"]>;
const routes = [
  ["quality_model", "质量"],
  ["balanced_model", "平衡"],
  ["efficiency_model", "效率"],
] as const;

function ModelForm({ initial, path, onReload }: {
  initial: Settings;
  path: string;
  onReload: Props["onReload"];
}) {
  const [draft, setDraft] = useState(initial);
  const [apiKey, setApiKey] = useState("");
  const [clearKey, setClearKey] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [pending, setPending] = useState<"save" | "test" | null>(null);

  const live = draft.provider !== "offline";
  const needsKey = draft.provider === "openai_compat";
  const managed = initial.api_key_managed;
  const endpointChanged = draft.provider !== initial.provider ||
    (draft.base_url || "").trim() !== (initial.base_url || "");
  const replacingSecret = initial.api_key_set && !managed && endpointChanged && !apiKey.trim();
  const needsUrl = live && !managed && !draft.base_url?.trim();

  const changeProvider = (provider: string) => {
    const original = provider === initial.provider;
    setDraft({
      ...draft, provider,
      base_url: original ? initial.base_url : provider === "ollama" ? "http://localhost:11434/v1" : "",
      model: original ? initial.model : "",
      quality_model: original ? initial.quality_model : "",
      balanced_model: original ? initial.balanced_model : "",
      efficiency_model: original ? initial.efficiency_model : "",
    });
    setApiKey("");
    setClearKey(false);
  };

  const useDeepSeek = () => {
    setDraft({ ...draft, provider: "openai_compat", base_url: "https://api.deepseek.com",
      model: "deepseek-flash", quality_model: "", balanced_model: "", efficiency_model: "" });
    setApiKey("");
    setClearKey(false);
    setError("");
    setMessage("已填入 DeepSeek 默认地址和模型。请核对密钥和模型设置，保存后重启生效。");
  };

  const submit = async (action: "save" | "test") => {
    if (pending) return;
    setPending(action);
    setError("");
    setMessage("");
    try {
      if (action === "test") {
        const result = await api.testConfig({
          provider: draft.provider, base_url: draft.base_url?.trim(),
          model: draft.model?.trim() || null, api_key: needsKey ? apiKey.trim() : null,
        });
        if (result.ok) setMessage(`连接成功 · ${result.model || draft.provider}`);
        else setError(result.error || "连接失败");
        return;
      }
      const updates: Record<string, string | null> = {
        runtime_mode: draft.runtime_mode,
        operating_mode: draft.operating_mode,
        model: draft.model?.trim() || "",
      };
      for (const [key] of routes) updates[key] = draft[key]?.trim() || "";
      if (!managed) {
        updates.provider = draft.provider;
        updates.base_url = draft.base_url?.trim() || "";
        if (needsKey && apiKey.trim()) updates.api_key = apiKey.trim();
        else if (clearKey) updates.api_key = null;
      }
      await api.putConfig(updates);
      setApiKey("");
      setClearKey(false);
      try {
        const current = await api.getConfig();
        onReload(current);
        if (current.saved) setDraft(current.saved);
        setMessage("已保存到配置文件。请重启太一并刷新页面。");
      } catch {
        setError("文件已保存，但无法读取最新配置。请刷新页面。");
      }
    } catch (e: any) {
      setError(e.message);
    } finally {
      setPending(null);
    }
  };

  return (
    <section className="card">
      <h2 style={{ marginTop: 0 }}>配置文件</h2>
      <p className="subtitle">{path}</p>
      <fieldset disabled={!!pending} onChange={() => { setMessage(""); setError(""); }}>
        <p>工作台的「模型 Agent」使用下方的模型服务和默认模型。可保留对话工具的模拟执行设置。</p>
        {!managed && <button type="button" className="secondary" onClick={useDeepSeek}>填入 DeepSeek 配置</button>}
        <div className="row service-selects" style={{ marginTop: 16 }}>
          <label htmlFor="runtime">对话运行方式</label>
          <select id="runtime" value={draft.runtime_mode} onChange={e => setDraft({ ...draft, runtime_mode: e.target.value })}>
            <option value="agent">Agent（ReAct）</option>
            <option value="workflow">工作流（一次规划）</option>
          </select>
          <label htmlFor="mode">对话策略</label>
          <select id="mode" value={draft.operating_mode}
            onChange={e => setDraft({ ...draft, operating_mode: e.target.value as Settings["operating_mode"] })}>
            <option value="quality">质量优先</option>
            <option value="balanced">平衡</option>
            <option value="efficiency">效率优先</option>
          </select>
          <label htmlFor="provider">模型服务</label>
          <select id="provider" disabled={managed} value={draft.provider} onChange={e => changeProvider(e.target.value)}>
            <option value="offline">离线规则</option>
            <option value="ollama">Ollama</option>
            <option value="openai_compat">OpenAI 兼容接口</option>
          </select>
        </div>
        {!live && <p className="muted">离线时由规则规划任务，接入模型后才会使用所选的运行方式。</p>}
        {managed && <p className="muted">服务地址或密钥由环境变量管理，请在部署环境中修改。</p>}
        {live && (
          <>
            <div className="row">
              <label htmlFor="url">服务地址</label>
              <input id="url" type="text" value={draft.base_url || ""} disabled={managed}
                placeholder={needsKey ? "https://api.deepseek.com" : "http://localhost:11434/v1"}
                onChange={e => {
                  setDraft({ ...draft, base_url: e.target.value });
                  setApiKey("");
                  setClearKey(false);
                }} />
            </div>
            <div className="row">
              <label htmlFor="model">默认模型</label>
              <input id="model" type="text" value={draft.model || ""}
                placeholder={needsKey ? "deepseek-flash" : "qwen2.5:7b"}
                onChange={e => setDraft({ ...draft, model: e.target.value })} />
            </div>
            {needsKey && !managed && (
              <div className="row">
                <label htmlFor="key">API 密钥</label>
                <input id="key" type="password" autoComplete="off" value={apiKey}
                  placeholder={initial.api_key_set && !endpointChanged ? "已设置，留空保留原密钥" : "输入当前服务的密钥"}
                  onChange={e => { setApiKey(e.target.value); setClearKey(false); }} />
              </div>
            )}
            <p className="muted">各策略可单独指定模型，留空使用默认模型。</p>
            <div className="row">
              {routes.map(([key, label]) => (
                <label className="row route" key={key}>{label}
                  <input type="text" value={draft[key] || ""} placeholder="默认模型"
                    onChange={e => setDraft({ ...draft, [key]: e.target.value })} />
                </label>
              ))}
            </div>
            {needsKey && !managed && <p className="muted">测试连接仅使用本次输入的密钥。</p>}
          </>
        )}
        {initial.api_key_set && !managed && !apiKey.trim() && (
          <label className="row">
            <input type="checkbox" checked={clearKey} onChange={e => setClearKey(e.target.checked)} />
            {replacingSecret ? "已切换服务，确认保存时清除旧密钥" : "保存时清除文件中的密钥"}
          </label>
        )}
        <div className="row">
          <button onClick={() => submit("save")} disabled={needsUrl || (replacingSecret && !clearKey)}>
            {pending === "save" ? "保存中…" : "保存配置"}
          </button>
          {live && !managed && (
            <button className="secondary" onClick={() => submit("test")} disabled={needsUrl || (needsKey && initial.api_key_set && !apiKey.trim())}>
              {pending === "test" ? "测试中…" : "测试连接"}
            </button>
          )}
        </div>
      </fieldset>
      {error && <div role="alert" className="error">{error}</div>}
      {message && <div role="status" className="run-info">{message}</div>}
    </section>
  );
}
