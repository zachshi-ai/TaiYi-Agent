import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { desk, type DeskInfo, type Recipe, type Skill, type Tool } from "../desk";
import "../plugins.css";

const example = {
  version: 1, id: "meeting-kit", name: "会议核查",
  description: "整理第一份会议记录的提纲与行动项，保留原文行号。",
  steps: [
    { tool: "outline", args: { name: "{{file}}" } },
    { tool: "extract_actions", args: { name: "{{file}}" } },
  ],
};
const limit = 64 * 1024;
const explain = (e: unknown) => e instanceof Error ? e.message : "操作未完成，请重试。";
const object = (v: unknown): v is Record<string, unknown> =>
  typeof v === "object" && v !== null && !Array.isArray(v);

// This checks the preview shape. Installation validates the full schema on the server.
function preview(raw: string, info: DeskInfo): Recipe {
  if (new Blob([raw]).size > limit) throw new Error("插件清单不能超过 64 KB。");
  let data: unknown;
  try { data = JSON.parse(raw); }
  catch { throw new Error("无法解析 JSON，请检查双引号、逗号和括号。"); }
  if (!object(data) || data.version !== 1 || typeof data.id !== "string" ||
      typeof data.name !== "string" || typeof data.description !== "string" ||
      !Array.isArray(data.steps) || data.steps.length < 1 || data.steps.length > 8) {
    throw new Error("需要版本 1 的太一插件清单，包含 ID、名称、说明和 1 至 8 个步骤。");
  }
  if (Object.keys(data).some(k => !["version", "id", "name", "description", "steps", "enabled"].includes(k))) {
    throw new Error("清单含有额外字段，请对照示例检查。");
  }
  if (info.recipes.some(r => r.id === data.id)) throw new Error("此 ID 已安装。请改用新 ID 或先卸载旧版。");
  for (const [i, step] of data.steps.entries()) {
    if (!object(step) || Object.keys(step).length !== 2 || !object(step.args) || step.tool === "save_artifact" ||
        !info.tools.some(t => t.id === step.tool)) {
      throw new Error("第 " + (i + 1) + " 步应指定内置文档工具和 args 参数对象。");
    }
    if (Object.values(step.args).some(v => typeof v !== "string" && !Number.isSafeInteger(v))) {
      throw new Error("第 " + (i + 1) + " 步的参数值只能是文本或整数。");
    }
  }
  return data as unknown as Recipe;
}

function download(recipe: Recipe) {
  const { enabled: _enabled, ...data } = recipe;
  const file = new Blob([JSON.stringify(data, null, 2) + "\n"], { type: "application/json" });
  const link = document.createElement("a");
  link.download = recipe.id + ".json";
  link.href = URL.createObjectURL(file);
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

function Sequence({ item, tools }: { item: Recipe; tools: Tool[] }) {
  return (
    <ol className="pl-sequence">
      {item.steps.map((s, i) => {
        const tool = tools.find(t => t.id === s.tool);
        return <li key={i}>
          <b>{tool?.name ?? s.tool}</b>
          <code>{s.tool} {JSON.stringify(s.args)}</code>
        </li>;
      })}
      <li><b>导出报告</b><code>{item.id}.md</code></li>
    </ol>
  );
}

function Dependencies({ item, tools }: { item: Recipe; tools: Tool[] }) {
  const missing = tools.filter(t => !t.enabled && item.steps.some(s => s.tool === t.id));
  return missing.length ?
    <p className="pl-warning">运行前请启用{missing.map(t => "「" + t.name + "」").join("、")}。</p> : null;
}

function FieldHelp({ tool }: { tool: Tool }) {
  const fields = Object.entries<Record<string, any>>(tool.parameters?.properties ?? {});
  const required: string[] = tool.parameters?.required ?? [];
  return <details>
    <summary>{fields.length ? "查看参数" : "查看用法"}</summary>
    <div className="pl-fields">
      <code>{tool.id}</code>
      {fields.length === 0 && <p>无需参数，使用空对象 <code>{"{}"}</code>。</p>}
      {fields.map(([name, field]) => <div key={name}>
        <code>{name}</code> · {field.type === "integer" ? "整数" : "文本"} · {required.includes(name) ? "必填" : "可选"}
        <p>{field.description}
          {field.enum && "（" + field.enum.join(" / ") + "）"}
          {field.maximum && "（" + field.minimum + "–" + field.maximum + "）"}
        </p>
      </div>)}
    </div>
  </details>;
}

const skillExample = `---
name: meeting-review
description: 复盘会议，区分已定事项、待办和待确认问题。
---
# 会议复盘

1. 先用一句话概括会议目标，再列出已确认的决定。
2. 用表格列出行动项、负责人、截止时间和原文依据。
3. 原文没有写明的负责人或日期标为「待确认」，不要自行推断。
4. 最后列出仍需跟进的问题。`;

function ModelSkills({ skills, busy, setBusy, onUpdate }: {
  skills: Skill[]; busy: boolean; setBusy: (value: boolean) => void;
  onUpdate: (info: DeskInfo) => void;
}) {
  const file = useRef<HTMLInputElement>(null);
  const [source, setSource] = useState("");
  const [preview, setPreview] = useState<Skill | null>(null);
  const [remove, setRemove] = useState("");
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");

  async function perform(action: () => Promise<void>) {
    if (busy) return;
    setBusy(true); setError(""); setMessage("");
    try { await action(); setRemove(""); }
    catch (e) { setError(explain(e)); }
    finally { setBusy(false); }
  }

  function inspect(input: File | string) {
    return perform(async () => {
      let text: string;
      if (typeof input === "string") text = input;
      else {
        if (input.size > 48000) throw new Error("SKILL.md 不能超过 12,000 个字符。");
        try { text = new TextDecoder("utf-8", { fatal: true }).decode(await input.arrayBuffer()); }
        catch { throw new Error("无法读取此文件，请选择 UTF-8 编码的 SKILL.md。"); }
      }
      setSource(text);
      if (text.length > 24000 || [...text].length > 12000) throw new Error("SKILL.md 不能超过 12,000 个字符。");
      setPreview(await desk.previewSkill(text));
    });
  }

  const duplicate = preview && skills.some(s => s.id === preview.id);
  return <section id="model-skills" aria-labelledby="model-skills-title">
    <h2 id="model-skills-title">模型技能 <small>{skills.length}</small></h2>
    <p>将常用的分析方法和输出格式保存为技能。只有你在工作台的模型模式下手动选用，技能正文才会随任务发送给模型。</p>
    {message && <div role="status" className="pl-notice">{message}</div>}
    {skills.map(skill => <article key={skill.id}>
      <div className="pl-title">
        <h3>{skill.name}</h3>
        <button className="pl-toggle" role="switch" aria-checked={skill.enabled}
          aria-label={"技能 " + skill.name} disabled={busy} onClick={() => perform(async () => {
            onUpdate(await desk.toggleSkill(skill.id, !skill.enabled));
            setMessage(skill.name + (skill.enabled ? " 已停用" : " 已启用"));
          })}><span aria-hidden="true" /></button>
      </div>
      <p>{skill.description}</p>
      <details><summary>查看技能详情</summary><pre>{skill.instructions}</pre></details>
      <div className="pl-actions">
        {remove === skill.id ? <>
          <span>卸载技能「{skill.name}」？</span>
          <button className="danger" disabled={busy} onClick={() => perform(async () => {
            onUpdate(await desk.uninstallSkill(skill.id));
            setMessage("已卸载技能「" + skill.name + "」");
          })}>确认卸载技能</button>
          <button className="secondary" disabled={busy} onClick={() => setRemove("")}>取消卸载技能</button>
        </> : <button className="pl-link pl-danger" disabled={busy} onClick={() => setRemove(skill.id)}>卸载技能</button>}
      </div>
    </article>)}
    <article>
      <h3>{preview ? "核对技能内容" : "导入 SKILL.md"}</h3>
      {preview ? <>
        <div className="pl-preview">
          <b>{preview.name}</b>
          <p>{preview.description}</p>
          <pre>{preview.instructions}</pre>
          {duplicate ? <p className="pl-warning">该技能已安装。请修改名称或先卸载已有版本。</p> :
            <p>安装后自动启用，可在工作台选择。请检查全文，确认来源可信且没有密钥等敏感信息。</p>}
        </div>
        <div className="pl-actions">
          <button disabled={busy || !!duplicate} onClick={() => perform(async () => {
            onUpdate(await desk.installSkill(source));
            setMessage("已安装技能「" + preview.name + "」");
            setSource(""); setPreview(null);
          })}>确认安装技能</button>
          <button className="secondary" disabled={busy} onClick={() => {
            setPreview(null); setError("");
          }}>返回编辑技能</button>
        </div>
      </> : <>
        <p>仅支持单个 Markdown 文件，最多 12,000 字符。文件头只填写 name 和 description。不会加载附带文件或运行脚本。</p>
        <div className="pl-actions">
          <button className="secondary" disabled={busy} onClick={() => inspect(skillExample)}>预览技能示例</button>
          <input type="file" hidden ref={file} aria-label="选择 SKILL.md 文件" accept=".md,text/markdown" disabled={busy}
            onChange={event => {
              const input = event.currentTarget.files?.[0];
              event.currentTarget.value = "";
              if (input) inspect(input);
            }} />
          <button className="pl-link" disabled={busy} onClick={() => file.current?.click()}>选择 SKILL.md 文件</button>
        </div>
        <textarea aria-label="技能 Markdown" spellCheck={false} disabled={busy} rows={source ? 10 : 3}
          value={source} placeholder="也可粘贴完整的 SKILL.md 文本。"
          onChange={e => { setSource(e.target.value); setError(""); setMessage(""); }} />
        <div className="pl-actions">
          <button disabled={busy || !source.trim()} onClick={() => inspect(source)}>预览技能</button>
        </div>
      </>}
      {error && <div role="alert" className="error">{error}</div>}
    </article>
  </section>;
}

export default function Plugins() {
  const [info, setInfo] = useState<DeskInfo | null>(null);
  const [raw, setRaw] = useState("");
  const [candidate, setCandidate] = useState<Recipe | null>(null);
  const [remove, setRemove] = useState("");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [problem, setProblem] = useState("");
  const file = useRef<HTMLInputElement>(null);

  useEffect(() => {
    let ignore = false;
    desk.info().then(data => { if (!ignore) setInfo(data); })
      .catch(e => { if (!ignore) setError(explain(e)); });
    return () => { ignore = true; };
  }, []);

  async function change(operation: () => Promise<DeskInfo>, success: string, install = false) {
    if (busy) return;
    setBusy(true); setError(""); setNotice(""); setProblem("");
    try {
      setInfo(await operation());
      setRemove(""); setNotice(success);
      if (install) { setCandidate(null); setRaw(""); }
    } catch (e) {
      if (install) { setProblem(explain(e)); setCandidate(null); }
      else setError(explain(e));
    } finally { setBusy(false); }
  }

  function edit(text: string) {
    setRaw(text); setCandidate(null); setProblem(""); setNotice("");
  }

  function toggle(item: Recipe | Tool) {
    return <button className="pl-toggle" role="switch" aria-checked={item.enabled}
      aria-label={item.name} disabled={busy}
      onClick={() => change(() => desk.toggle(item.id, !item.enabled),
        item.name + (item.enabled ? "已停用" : "已启用"))}>
      <span aria-hidden="true" />
    </button>;
  }

  const tools = info?.tools ?? [];
  return <div className="plugins">
    <header>
      <div>
        <h1>插件管理</h1>
        <p>用插件组合文件处理步骤，用<a href="#model-skills">模型技能</a>复用分析方法。</p>
      </div>
      <Link to="/">返回工作台 <span aria-hidden="true">↗</span></Link>
    </header>
    {error && <div role="alert" className="error">{error}
      {!info && <button disabled={busy} onClick={() => change(desk.info, "")}>重试</button>}
    </div>}
    {notice && <div role="status" className="pl-notice">{notice}</div>}
    {!info && !error && <p>正在加载插件…</p>}
    {info && <>
      {!info.persistent && <p className="pl-warning">当前未开启持久化，重启后插件、技能和开关设置将丢失。请保留原始文件。</p>}
      <div className="pl-columns">
        <div className="pl-stack">
          <section>
            <h2>我的插件 <small>{info.recipes.length}</small></h2>
            {info.recipes.length ? <p>在工作台的「本地工具」中选择插件运行。模型也能按需调用已启用的插件。</p> :
              <p>还没有安装插件。可以先试用「会议核查」示例，在工作台处理一份会议记录。</p>}
            {info.recipes.map(r => <article key={r.id}>
              <div className="pl-title"><h3>{r.name}</h3>{toggle(r)}</div>
              <p>{r.description}</p>
              <Dependencies item={r} tools={tools} />
              <details><summary>{r.steps.length} 个步骤 · {r.id}</summary><Sequence item={r} tools={tools} /></details>
              <div className="pl-actions">
                {remove === r.id ? <>
                  <span>卸载「{r.name}」？</span>
                  <button className="danger" disabled={busy}
                    onClick={() => change(() => desk.uninstall(r.id), "已卸载「" + r.name + "」")}>确认卸载</button>
                  <button className="secondary" disabled={busy} onClick={() => setRemove("")}>取消</button>
                </> : <>
                  <button className="pl-link" onClick={() => download(r)}>导出</button>
                  <button className="pl-link pl-danger" disabled={busy} onClick={() => setRemove(r.id)}>卸载</button>
                </>}
              </div>
            </article>)}
          </section>
          <section className="pl-import">
            <h2>安装插件</h2>
            <p>仅支持太一 v1 JSON 清单，按顺序调用内置工具，最后生成 Markdown 报告。无法直接导入 DeepSeek Harness 插件、MCP 服务或脚本。</p>
            {!candidate ? <>
              <div className="pl-actions">
                <button disabled={busy} className="secondary"
                  onClick={() => edit(JSON.stringify(example, null, 2))}>填入示例</button>
                <input type="file" hidden ref={file} aria-label="选择 JSON 文件" accept=".json,application/json"
                  onChange={async e => {
                    const input = e.currentTarget.files?.[0];
                    e.currentTarget.value = "";
                    if (!input) return;
                    if (input.size > limit) { setProblem("插件清单不能超过 64 KB。"); return; }
                    setBusy(true);
                    try { edit(await input.text()); }
                    catch { setProblem("无法读取此文件，请重新选择。"); }
                    finally { setBusy(false); }
                  }} />
                <button disabled={busy} className="pl-link" onClick={() => file.current?.click()}>选择 JSON 文件</button>
              </div>
              <textarea aria-label="插件 JSON" spellCheck={false} value={raw}
                disabled={busy} placeholder="在这里粘贴 JSON 清单，也可以从上方载入示例。"
                rows={raw ? 12 : 5} onChange={e => edit(e.target.value)} />
              <details className="pl-help">
                <summary>编写清单和使用占位符</summary>
                <p>ID 为 2–40 位小写字母、数字或连字符，以字母开头。每个插件可编排 1–8 步。每步填写工具 ID 和参数对象，可展开内置工具查看字段。</p>
                <p><code>{"{{file}}"}</code> 第一份文件，<code>{"{{other}}"}</code> 第二份文件。文件名参数也可填写任务中已选择的完整文件名。</p>
                <p><code>{"{{query}}"}</code> 任务描述。可用于检索关键词等文本参数，限单行、512 字以内。</p>
              </details>
              {problem && <div role="alert" className="error">{problem}</div>}
              <button disabled={busy || !raw.trim()} onClick={() => {
                try { setCandidate(preview(raw, info)); setProblem(""); }
                catch (e) { setProblem(explain(e)); }
              }}>预览步骤</button>
            </> : <>
              <div className="pl-preview">
                <h3><bdi>{candidate.name}</bdi></h3>
                <p><bdi>{candidate.description}</bdi></p>
                <Sequence item={candidate} tools={tools} />
                <Dependencies item={candidate} tools={tools} />
                <p>安装后自动启用。请先核对参数，只安装来源可信的插件。</p>
              </div>
              <div className="pl-actions">
                <button disabled={busy} onClick={() => change(() => desk.install(candidate),
                  "已安装「" + candidate.name + "」，可在工作台选择使用。", true)}>确认安装</button>
                <button className="secondary" disabled={busy} onClick={() => setCandidate(null)}>返回编辑</button>
              </div>
            </>}
          </section>
          <ModelSkills skills={info.skills ?? []} busy={busy} setBusy={setBusy}
            onUpdate={value => { setInfo(value); setNotice(""); setError(""); }} />
        </div>
        <section>
          <h2>内置工具 <small>{tools.filter(t => t.enabled).length} / {tools.length} 已启用</small></h2>
          <p>停用会影响使用该工具的任务和插件。</p>
          {tools.map(tool => <article key={tool.id}>
            <div className="pl-title"><h3>{tool.name}</h3>{toggle(tool)}</div>
            <p>{tool.description}</p>
            <FieldHelp tool={tool} />
          </article>)}
        </section>
      </div>
    </>}
  </div>;
}
