import { useEffect, useRef, useState, type DragEvent, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { desk, type Run, type RunSummary, type DeskInfo } from "../desk";
import "../workbench.css";

const icons = {
  clip: "M20 11 11 20a6 6 0 0 1-8.5-8.5L12 2a4 4 0 0 1 5.7 5.7L8.5 17a2 2 0 1 1-2.8-2.8L14 6",
  upload: "M12 16V3m-5 5 5-5 5 5M3 15v5h18v-5",
  file: "M5 2h9l5 5v15H5ZM14 2v6h5M9 12h6m-6 4h4",
  table: "M3 4h18v16H3ZM3 10h18M3 15h18M10 10v10",
  send: "M12 21V3m-7 7 7-7 7 7",
  download: "M12 3v13m-5-5 5 5 5-5M4 20h16",
  search: "M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0Zm-2 5 6 6",
  close: "M6 6l12 12M6 18 18 6",
  plus: "M12 4v16M4 12h16",
  local: "M3 3h18v13H3Zm9 13v5m-5 0h10",
  model: "M3 7l9-5 9 5-9 5zM3 12l9 5 9-5M3 17l9 5 9-5",
  history: "M3 10a9 9 0 1 1 2 8M3 4v6h6m3-3v6l3 2",
  arrow: "m9 6 6 6-6 6",
  paste: "M8 5H5v17h14V5h-3M8 2h8v5H8ZM9 12h6m-6 4h5",
};
function Icon({ name, size = 16 }: { name: keyof typeof icons; size?: number }) {
  return <svg aria-hidden="true" width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
    strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d={icons[name]} /></svg>;
}

const samples = {
  meeting: {
    name: "会议记录.txt",
    text: "上线准备会\n议题：发布前的测试与通知\n\n决定：完成验收后先向试用团队开放。\nTODO: 王琳负责整理测试报告，截止 2026-12-16。\nTODO: 陈哲负责确认试用团队名单，截止 2026-12-17。\nTODO: 整理用户反馈模板。",
    prompt: "整理会议并提取行动项，标注负责人、截止时间和来源。",
  },
  table: {
    name: "费用明细.csv",
    text: "日期,部门,项目,金额\n12-01,研发,云服务,1250\n12-02,市场,设计,900\n12-02,市场,设计,900\n12-03,研发,测试,350\n12-04,运营,物料,460",
    prompt: "清洗表格并按部门汇总金额，导出明细和分析报告。",
  },
};
const workflows: Record<string, [string, string]> = {
  auto: ["自动选择", "拖入文件，写下要求，例如「按部门汇总金额」或「提取会议行动项」"],
  meeting: ["会议行动项", "整理会议记录，列出行动项、负责人、期限和出处。"],
  table: ["表格分析", "清洗表格并统计各列。也可以写「按部门汇总金额」。"],
  search: ["跨文件搜索", "输入要搜索的原文关键词"],
  compare: ["版本对比", "选择两份文件，按添加顺序对比原版与新版。"],
  outline: ["文档提纲", "按文件整理提纲，标注原文位置。"],
};
const states = {
  queued: "排队中", running: "执行中", completed: "已完成",
  cancelled: "已取消", failed: "未完成", interrupted: "已中断",
};
const active = (run: RunSummary) => run.state === "queued" || run.state === "running";
const failure = (e: unknown) => e instanceof Error ? e.message : "请求未完成，请稍后重试。";
const size = (n: number) => n < 1024 ? n + " B" :
  n < 1048576 ? Math.ceil(n / 1024) + " KiB" : (n / 1048576).toFixed(1) + " MiB";
const stamp = (time: number) => new Date(time * 1000).toLocaleString("zh-CN", {
  month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false,
});
const logicalName = (name: string) => /\.xlsx$/i.test(name) ? name + ".csv" : name;
const title = (run: RunSummary) => run.prompt || workflows[run.workflow]?.[0] || "文件任务";

function Composer({ info, parent, onRun }: { info: DeskInfo; parent?: Run; onRun: (r: Run) => void }) {
  const [files, setFiles] = useState<File[]>([]);
  const [prompt, setPrompt] = useState(parent && parent.state !== "completed" ? parent.prompt : "");
  const [skillId, setSkillId] = useState("");
  const skills = info.skills.filter(item => item.enabled);
  const chosen = skills.find(item => item.id === skillId);
  const [workflow, setWorkflow] = useState(parent && parent.state !== "completed" &&
    (workflows[parent.workflow] || info.recipes.some(r => r.id === parent.workflow && r.enabled))
    ? parent.workflow : "auto");
  const [mode, setMode] = useState<"local" | "agent">(parent?.mode === "agent" && info.model ? "agent" : "local");
  const [sending, setSending] = useState(false);
  const [error, setError] = useState("");
  const [drag, setDrag] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const uploader = useRef<HTMLInputElement>(null);
  const editor = useRef<HTMLTextAreaElement>(null);
  const posting = useRef(false);
  const previous = parent?.files ?? [];
  const inherited = previous.filter(name => !files.some(f => logicalName(f.name) === name));
  const count = files.length + inherited.length;
  const recipe = info.recipes.find(r => r.id === workflow && r.enabled);
  const model = mode === "agent" && !!info.model;
  const hint = model ? "描述你要的结果，模型可以按需调用已启用的工具" :
    recipe?.description || workflows[workflow]?.[1] || "";
  const ready = !sending && note === null &&
    (model ? !!prompt.trim() : count > 0 && (!!prompt.trim() || !["auto", "search"].includes(workflow)));
  const add = (incoming: File[]) => {
    if (!incoming.length || posting.current) return false;
    const next = new Map(files.map(f => [logicalName(f.name), f]));
    for (const file of incoming) {
      if (!file.size || file.size > 8388608) {
        setError(file.name + (file.size ? " 超过 8 MiB。" : " 是空文件。"));
        return false;
      }
      next.set(logicalName(file.name), file);
    }
    if (new Set([...previous, ...next.keys()]).size > 8) {
      setError("最多可使用 8 份文件，包含上次任务的文件。");
      return false;
    }
    if ([...next.values()].reduce((n, f) => n + f.size, 0) > 12582912) {
      setError("本次添加的文件总大小不能超过 12 MiB。");
      return false;
    }
    setFiles([...next.values()]);
    setError("");
    return true;
  };
  const load = (sample: typeof samples.meeting) => {
    setPrompt(sample.prompt);
    setWorkflow("auto");
    setFiles([new File([sample.text], sample.name)]);
    setError("");
    editor.current?.focus();
  };
  const submit = async () => {
    if (!ready || posting.current) return;
    posting.current = true;
    setSending(true);
    setError("");
    try {
      const run = await desk.run({
        prompt: prompt.trim() || recipe?.name || workflows[workflow]?.[0],
        mode: model ? "agent" : "local", workflow: model ? "auto" : workflow, files, parent_id: parent?.id,
        skill: model ? chosen?.id : undefined, skill_version: model ? chosen?.version : undefined,
        expected_endpoint: model ? info.base_url : undefined,
      });
      onRun(run);
    } catch (e) { setError(failure(e)); }
    finally { posting.current = false; setSending(false); }
  };
  const onDrag = (e: DragEvent) => {
    if (!e.dataTransfer.types.includes("Files")) return;
    e.preventDefault();
    setDrag(true);
  };
  return (
    <div className="dk-composer">
      <div className="dk-mode">
        <div className="dk-tabs" role="group" aria-label="执行方式">
          <button disabled={sending} aria-pressed={!model} onClick={() => setMode("local")}>
            <Icon name="local" />本地工具
          </button>
          {info.model ?
            <button aria-pressed={model} disabled={sending} onClick={() => setMode("agent")}>
              <Icon name="model" />模型 Agent
            </button> :
            <Link to="/config"><Icon name="model" />配置模型 Agent<Icon name="arrow" size={12} /></Link>}
        </div>
        <Link className="dk-plugins" to="/plugins">管理插件</Link>
      </div>
      <div className={"dk-drop" + (drag ? " dk-drag" : "")}
        onDragEnter={onDrag} onDragOver={onDrag}
        onDragLeave={e => { if (!e.currentTarget.contains(e.relatedTarget as Node)) setDrag(false); }}
        onDrop={e => {
          e.preventDefault(); setDrag(false);
          add(Array.from(e.dataTransfer.files));
        }}>
        {drag && <div className="dk-target"><Icon name="upload" size={24} />松开以添加文件</div>}
        {count > 0 && <div className="dk-files">
          {inherited.map(name => <span className="dk-chip" key={name}><Icon name="file" />{name} · 沿用</span>)}
          {files.map(f => (
            <span className="dk-chip" key={f.name}>
              <Icon name={/\.(csv|tsv|xlsx)$/i.test(f.name) ? "table" : "file"} />
              <bdi>{f.name}</bdi> <small>{previous.includes(logicalName(f.name)) ? "替换" : size(f.size)}</small>
              <button disabled={sending} aria-label={"移除 " + f.name}
                onClick={() => setFiles(files.filter(p => p !== f))}><Icon name="close" size={14} /></button>
            </span>
          ))}
        </div>}
        <textarea className="dk-prompt" ref={editor} disabled={sending} rows={parent ? 2 : 3} maxLength={24000}
          aria-label="任务描述" value={prompt} placeholder={hint} onChange={e => setPrompt(e.target.value)}
          onKeyDown={e => {
            if ((e.metaKey || e.ctrlKey) && !e.nativeEvent.isComposing && e.key === "Enter") {
              e.preventDefault();
              void submit();
            }
          }} />
        {note !== null && <div className="dk-note">
          <textarea autoFocus aria-label="粘贴内容" placeholder="在这里粘贴会议记录或其他原文…"
            value={note} onChange={e => setNote(e.target.value)} />
          <div className="dk-actions">
            <button className="dk-quiet" onClick={() => setNote(null)}>取消</button>
            <button disabled={!note.trim()} onClick={() => {
              const name = "粘贴文本-" + Date.now() + ".txt";
              if (add([new File([note], name, {type: "text/plain"})])) setNote(null);
            }}>添加为文本文件</button>
          </div>
        </div>}
        <div className="dk-actions">
          <input type="file" hidden multiple ref={uploader} disabled={sending}
            aria-label="选择文件" onChange={e => {
              add(Array.from(e.currentTarget.files || []));
              e.currentTarget.value = "";
            }} />
          <button className="dk-quiet" disabled={sending} onClick={() => uploader.current?.click()}>
            <Icon name="clip" />添加文件
          </button>
          <button className="dk-quiet" disabled={sending || note !== null} onClick={() => setNote("")}>
            <Icon name="paste" />粘贴文本
          </button>
          {model && <select aria-label="选择模型技能" value={skillId} disabled={sending}
            onChange={e => setSkillId(e.target.value)}>
            <option value="">不使用技能</option>
            {skills.map(item => <option value={item.id} key={item.id}>{item.name}</option>)}
          </select>}
          {!model && <select aria-label="选择工具" value={workflow} disabled={sending}
            onChange={e => setWorkflow(e.target.value)}>
            {Object.entries(workflows).map(([id, [name]]) => <option value={id} key={id}>{name}</option>)}
            {info.recipes.some(r => r.enabled) && <optgroup label="我的插件">
              {info.recipes.filter(r => r.enabled).map(r => <option key={r.id} value={r.id}>{r.name}</option>)}
            </optgroup>}
          </select>}
          <button className="dk-start" disabled={!ready} title="⌘ / Ctrl + Enter" onClick={submit}>
            {sending ? "提交中…" : "开始执行"}<Icon name="send" />
          </button>
        </div>
      </div>
      {error && <p role="alert" className="error">{error}</p>}
      {model && chosen && <details className="dk-skill">
        <summary>{chosen.name} · {chosen.description}</summary>
        <pre>{chosen.instructions}</pre>
      </details>}
      {model ? <p className="dk-disclosure">
        任务描述{chosen && "、所选技能正文"}{parent && "和最近 6 轮上下文"}会发送给 <strong>{info.model}</strong>（{info.base_url}），模型可按需读取文件内容。
        <Link to="/config">检查配置</Link>
      </p> : <div className="dk-hint">
        <span>按本地规则处理，不调用模型</span>
        <details>
          <summary>支持格式与限制</summary>
          支持文本、Markdown、代码、JSON、CSV、TSV、DOCX、XLSX（第一张非空表）和带文字的 PDF。
          最多 8 份，单份 8 MiB，每次上传合计 12 MiB。单份提取文字不超过 1 MiB，合计不超过 400 万字。同名文件以最后添加的为准。
        </details>
      </div>}
      {!model && !parent && note === null && count === 0 && !prompt && <div className="dk-samples">
        <span>载入示例</span>
        <button className="dk-example" onClick={() => load(samples.meeting)}>
          <Icon name="file" />会议示例
        </button>
        <button className="dk-example" onClick={() => load(samples.table)}>
          <Icon name="table" />费用示例
        </button>
      </div>}
    </div>
  );
}

// Render a bounded subset of Markdown as plain React elements. Never interpret
// document content as HTML, image URLs or links to external sites.
const inline = (s: string) => s.split(/(\x60[^\x60]+\x60|\*\*[^*]+\*\*)/).map((part, index) =>
  index % 2 === 0 ? part : part.startsWith("**") ? <strong key={index}>{part.slice(2, -2)}</strong> :
    <code key={index}>{part.slice(1, -1)}</code>);
function PreviewTable({ columns, rows, markdown = false }: { columns: string[]; rows: string[][]; markdown?: boolean }) {
  const render = (s: string) => markdown ? inline(s) : s;
  return <div className="dk-table"><table>
    <thead><tr>{columns.map((s, j) => <th key={j}>{render(s)}</th>)}</tr></thead>
    <tbody>{rows.map((r, j) => <tr key={j}>{r.map((s, k) => <td key={k}>{render(s)}</td>)}</tr>)}</tbody>
  </table></div>;
}

// Outputs are server-normalized CSV/TSV. Only preview complete records, including
// quoted fields with escaped quotes, delimiters or embedded line breaks.
function SheetPreview({ text, delimiter }: {text: string; delimiter: string}) {
  const rows: string[][] = [];
  const data = text.replace(/^\uFEFF/, "");
  let row: string[] = [], field = "", quoted = false, i = 0;
  for (; i < data.length && i < 24000 && rows.length < 51; i++) {
    const c = data[i];
    if (c === '"') {
      if (quoted && data[i + 1] === '"') { field += '"'; i++; }
      else quoted = !quoted;
    } else if (!quoted && (c === delimiter || c === "\n" || c === "\r")) {
      row.push(field);
      field = "";
      if (c !== delimiter) {
        rows.push(row);
        row = [];
        if (c === "\r" && data[i + 1] === "\n") i++;
      }
    } else field += c;
  }
  if (i === data.length && (row.length || field)) rows.push([...row, field]);
  const [head, ...body] = rows;
  if (!head || rows.some(r => r.length > 64)) return <DocumentView plain text={text} />;
  return <div className="dk-prose">
    <PreviewTable columns={head} rows={body} />
    {i < data.length && <p className="dk-muted">仅展示部分数据，下载文件可查看全部。</p>}
  </div>;
}

function DocumentView({ text, plain = false }: { text: string; plain?: boolean }) {
  const all = text.slice(0, 24000).split(/\r?\n/);
  const lines = all.slice(0, 280);
  const parts: ReactNode[] = [];
  const cells = (row: string) => row.trim().slice(1).replace(/\|$/, "").split(/(?<!\\)\|/)
    .map(value => value.replace(/\\\|/g, "|").trim());
  const table = (row: string) => row?.trim().startsWith("|");
  for (let i = 0; !plain && i < lines.length; i++) {
    const row = lines[i], heading = row.match(/^#{1,6}\s+(.+)/);
    if (heading) parts.push(<h3 key={i}>{inline(heading[1])}</h3>);
    else if (table(row) && table(lines[i+1]) && cells(lines[i+1]).every(s => /^:?-+:?$/.test(s))) {
      const columns = cells(row), rows = [];
      i++;
      while (table(lines[i+1])) rows.push(cells(lines[++i]));
      parts.push(<PreviewTable key={i} columns={columns} rows={rows} markdown />);
    } else if (row.startsWith("\x60\x60\x60")) {
      const block = [];
      while (i + 1 < lines.length && !lines[i + 1].startsWith("\x60\x60\x60")) block.push(lines[++i]);
      parts.push(<pre key={++i}>{block.join("\n")}</pre>);
    } else if (row.trim()) parts.push(<p key={i}>{inline(row)}</p>);
  }
  return <div className="dk-prose">
    {plain ? <pre>{lines.join("\n")}</pre> : parts}
    {(text.length > 24000 || all.length > 280) && <p className="dk-muted">仅展示部分内容。
      <button className="dk-quiet" onClick={() => downloadText(text, "完整内容.txt")}>保存全文</button>
    </p>}
  </div>;
}

function downloadText(text: string, name: string) {
  const bom = /\.[ct]sv$/i.test(name) ? "\uFEFF" : "";
  downloadFile(new Blob([bom, text], { type: "text/plain;charset=utf-8" }), name);
}

function downloadFile(blob: Blob, name: string) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 15000);
}

function Artifact({ id, file }: { id: string; file: Run["outputs"][number] }) {
  const [content, setContent] = useState<string>();
  const [error, setError] = useState("");
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const office = /\.[ct]sv$/i.test(file.name) ? "Excel" : /\.(md|txt)$/i.test(file.name) ? "Word" : "";
  const convert = async () => {
    setBusy(true);
    setError("");
    try {
      const data = await desk.office(id, file.name);
      const bytes = Uint8Array.from(atob(data.data), c => c.charCodeAt(0));
      downloadFile(new Blob([bytes], { type: "application/octet-stream" }), data.name);
    } catch (e) { setError(failure(e)); }
    finally { setBusy(false); }
  };
  const perform = async (download: boolean) => {
    setBusy(true);
    setError("");
    try {
      const data = content ?? (await desk.artifact(id, file.name)).content;
      setContent(data);
      if (!download) { setOpen(!open); return; }
      downloadText(data, file.name);
    } catch (e) { setError(failure(e)); }
    finally { setBusy(false); }
  };
  return <div className="dk-artifact">
    <div className="dk-filebar">
      <button className="dk-quiet" aria-expanded={open} disabled={busy} onClick={() => perform(false)}>
        <Icon name={/\.[ct]sv$/i.test(file.name) ? "table" : "file"} />
        <bdi>{file.name}</bdi> <small>{size(file.size)}</small> <span>{open ? "收起" : "预览"}</span>
      </button>
      {office && <button className="dk-download" disabled={busy} aria-label={"导出 " + office + " " + file.name} onClick={convert}>
        <Icon name="download" />{office}
      </button>}
      <button className="dk-download" disabled={busy} aria-label={"下载 " + file.name} onClick={() => perform(true)}>
        <Icon name="download" />下载
      </button>
    </div>
    {error && <p role="alert" className="error">{error}</p>}
    {open && content != null && (/\.[ct]sv$/i.test(file.name) ?
      <SheetPreview text={content} delimiter={/\.csv$/i.test(file.name) ? "," : "\t"} /> :
      <DocumentView text={content} plain={!/\.md$/i.test(file.name)} />)}
  </div>;
}

function Status({ run }: {run: RunSummary}) {
  return <span className={"dk-status dk-" + run.state}>{states[run.state]}</span>;
}

function Task({ run, info, pending, onRun, onRemoved }: {
  run: Run; info: DeskInfo; pending: boolean; onRun: (run: Run) => void; onRemoved: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [error, setError] = useState("");
  const [follow, setFollow] = useState(false);
  const act = async (forget: boolean) => {
    setBusy(true);
    setError("");
    try {
      if (forget) { await desk.forget(run.id); onRemoved(); }
      else { await desk.cancel(run.id); setCancelling(true); }
    } catch (e) { setError(failure(e)); }
    finally { setBusy(false); setConfirm(false); }
  };
  return <section className="dk-task">
    <div className="dk-meta">
      <span role="status"><Status run={run} /></span>
      <span>{run.mode === "local" ? "本地工具" : run.model}</span>
      {run.skill && <span>技能 · {run.skill}</span>}
      <span>{stamp(run.created_at)}</span>
      {run.parent_id && <Link to={"?run=" + encodeURIComponent(run.parent_id)}>上次任务</Link>}
    </div>
    <h2>{title(run)}</h2>
    {run.files.length > 0 && <div className="dk-files">
      {run.files.map(name => <span key={name} className="dk-chip"><Icon name="file" /><bdi>{name}</bdi></span>)}
    </div>}
    <details className="dk-log" key={pending ? "live" : "done"} open={pending}>
      <summary>执行过程 · {run.events.length} 条记录</summary>
      <ol>{run.events.map((event, i) => <li key={i}>
        <time>{new Date(event.time * 1000).toLocaleTimeString("zh-CN", { hour12: false })}</time>
        <div>{event.message} {event.tool && <code>{event.tool}</code>}
          {event.detail && <pre>{event.detail.slice(0, 1200)}</pre>}
        </div>
      </li>)}</ol>
    </details>
    {run.error && <p role="alert" className="error">{run.error}</p>}
    {run.answer && <DocumentView text={run.answer} />}
    {run.outputs.length > 0 && <section className="dk-outputs">
      <h3>输出文件</h3>
      {run.outputs.map(file => <Artifact key={file.name} id={run.id} file={file} />)}
    </section>}
    {error && <p role="alert" className="error">{error}</p>}
    {pending ? <div className="dk-actions">
      <span className="dk-muted">可离开此页，稍后从任务记录查看进度。</span>
      <button className="dk-quiet" disabled={busy || cancelling} onClick={() => act(false)}>
        {cancelling ? "正在取消…" : "取消任务"}
      </button>
    </div> : <div className="dk-actions">
      {confirm ? <>
        <span>删除本次任务的记录、附件和输出文件？原文件和其他任务不受影响。</span>
        <button className="dk-quiet" disabled={busy} onClick={() => setConfirm(false)}>取消</button>
        <button className="dk-erase" disabled={busy} onClick={() => act(true)}>确认删除</button>
      </> : <>
        <button aria-expanded={follow} onClick={() => setFollow(!follow)}>
          {follow ? "收起" : run.state === "completed" ? "继续处理" : "修改后重试"}<Icon name="arrow" />
        </button>
        <button className="dk-quiet" onClick={() => setConfirm(true)}>删除记录</button>
      </>}
    </div>}
    {follow && <Composer parent={run} info={info} onRun={onRun} />}
  </section>;
}

function History({ items, selected }: {items: RunSummary[]; selected: string | null}) {
  const [filter, setFilter] = useState("");
  const [limit, setLimit] = useState(8);
  const rows = items.filter(item => [item.prompt, ...item.files].join(" ").toLowerCase().includes(filter.trim().toLowerCase()));
  if (!items.length) return null;
  return <section className="dk-history">
    <div className="dk-historybar">
      <h2><Icon name="history" size={17} />任务记录</h2>
      <label><Icon name="search" size={15} /><input type="search" placeholder="搜索任务或文件"
        aria-label="搜索任务或文件" value={filter} onChange={e => setFilter(e.target.value)} /></label>
    </div>
    {!rows.length && <p className="dk-muted">没有匹配的记录。</p>}
    {rows.slice(0, limit).map(row => <Link key={row.id} className="dk-row"
      aria-current={selected === row.id ? "page" : undefined} to={"?run=" + encodeURIComponent(row.id)}>
      <div>
        <strong>{title(row)}</strong>
        <small>{[row.mode === "agent" ? row.model : "本地工具", ...row.files].join(" · ")}</small>
      </div>
      <Status run={row} />
      <time>{stamp(row.created_at)}</time>
      <Icon name="arrow" />
    </Link>)}
    {rows.length > limit && <button className="dk-quiet" onClick={() => setLimit(limit + 12)}>查看更多</button>}
  </section>;
}

export default function Workbench() {
  const [params, setParams] = useSearchParams();
  const selected = params.get("run");
  const [info, setInfo] = useState<DeskInfo>();
  const [items, setItems] = useState<RunSummary[]>([]);
  const [run, setRun] = useState<Run>();
  const [error, setError] = useState("");
  const anchor = useRef<HTMLDivElement>(null);
  const current = run?.id === selected ? run : undefined;
  const pending = current ? active(current) : false;
  useEffect(() => { if (selected) anchor.current?.scrollIntoView({ block: "start" }); }, [selected]);
  useEffect(() => {
    let live = true;
    let timer: number;
    setError("");
    const poll = async () => {
      try {
        const runs = await desk.list();
        if (!live) return;
        setItems(runs);
        if (runs.some(active)) timer = window.setTimeout(poll, 3200);
      } catch (e) { if (live) setError(failure(e)); }
    };
    desk.info().then(value => { if (live) setInfo(value); })
      .catch(e => { if (live) setError(failure(e)); });
    void poll();
    return () => { live = false; window.clearTimeout(timer); };
  }, [selected, pending]);

  useEffect(() => {
    if (!selected) return;
    let live = true;
    let timer: number;
    const poll = async () => {
      try {
        if (!/^[a-f0-9]{32}$/.test(selected)) throw new Error("任务编号无效。");
        const result = await desk.get(selected);
        if (!live) return;
        setRun(result);
        if (active(result)) timer = window.setTimeout(poll, 950);
      } catch (e) { if (live) setError(failure(e)); }
    };
    void poll();
    return () => { live = false; window.clearTimeout(timer); };
  }, [selected]);

  const show = (value: Run) => {
    setRun(value);
    setParams({run: value.id});
  };
  const home = () => {
    setParams({});
    setRun(undefined);
  };

  return <div className="desk" ref={anchor}>
    <header className="dk-header">
      <h1>工作台</h1>
      {selected && <button className="dk-quiet" onClick={home}><Icon name="plus" />新任务</button>}
    </header>
    {error && <div role="alert" className="error">{error}
      <button className="dk-quiet" onClick={() => location.reload()}>重新加载</button>
    </div>}
    {!info && !error && <p className="dk-muted">正在连接工作台…</p>}
    {info && !selected && <section className={"dk-entry" + (items.length ? " dk-recent" : "")}>
      <div className="dk-intro">
        <svg aria-hidden="true" width="52" height="47" viewBox="0 0 52 47">
          <rect x="10" y="6" width="32" height="35" rx="6" fill="#BFD9CC" transform="rotate(-20 26 23)" />
          <rect x="11" y="6" width="32" height="35" rx="6" fill="#F1CF9D" transform="rotate(14 26 23)" />
          <rect x="10" y="6" width="32" height="35" rx="6" fill="currentColor" />
          <path d="M18 17h16m-16 6h16m-16 6h9" fill="none" stroke="white" strokeLinecap="round" strokeWidth="2" />
        </svg>
        <h2>今天想处理什么？</h2>
        <p>整理会议记录、分析表格，或在多份文档中查找依据。</p>
      </div>
      <Composer info={info} onRun={show} />
    </section>}
    {selected && !current && !error && <p className="dk-muted">正在读取任务…</p>}
    {info && current && <Task run={current} key={current.id} info={info} pending={pending}
      onRun={show} onRemoved={home} />}
    <History items={items} selected={selected} />
    {info && !info.persistent && <p className="dk-muted">当前未配置存储目录，退出服务前请下载所需文件。</p>}
  </div>;
}
