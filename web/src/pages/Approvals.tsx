import { useEffect, useState } from "react";
import { api } from "../api";

interface Approval {
  approval_id: string;
  task_id: string;
  prompt: string;
  tool: string;
  args: string[];
  execution_environment: "mock" | "workspace" | "custom";
  recovered: boolean;
  reason: string;
  scenario: string;
  held_step: number;
  total_steps: number | null;
}

const outcomes: Record<string, string> = {
  SIMULATED: "模拟完成，未执行真实操作",
  COMPLETED: "任务已完成",
  REJECTED: "任务已拒绝",
  NEEDS_REVIEW: "下一步仍需审批",
  FAILED: "任务执行失败",
};

export default function Approvals() {
  const [approvals, setApprovals] = useState<Approval[] | null>(null);
  const [loadError, setLoadError] = useState("");
  const [error, setError] = useState("");
  const [status, setStatus] = useState("");
  const [busy, setBusy] = useState("");

  useEffect(() => {
    if (busy) return;
    let current = true;
    let timer: number;
    const load = async () => {
      try {
        const d = await api.listApprovals();
        if (!current) return;
        setApprovals(d.pending);
        setLoadError("");
      } catch (e: any) {
        if (current) setLoadError(e.message);
      }
      if (current) timer = window.setTimeout(load, 3000);
    };
    load();
    return () => { current = false; clearTimeout(timer); };
  }, [busy]);

  const resolve = async (approval: Approval, decision: "approve" | "reject") => {
    if (busy) return;
    setBusy(approval.approval_id);
    setError("");
    setStatus("");
    try {
      const result = await api.resolveApproval(approval.approval_id, decision);
      setApprovals(items => items?.filter(a => a.approval_id !== approval.approval_id) ?? null);
      setStatus(`${approval.tool} · ${outcomes[result.state] || "任务状态"}（${result.state}）`);
    } catch (e: any) {
      setError(`未能确认审批结果，请核对最新列表。 ${e.message}`);
    } finally {
      setBusy("");
    }
  };

  return (
    <div>
      <h1>人工审批</h1>
      <p className="subtitle">请核对任务、操作参数和执行环境。批准后，系统会再次检查当前规则。</p>
      {loadError && <p role="alert" className="error">无法刷新列表，已暂停审批。{loadError}</p>}
      {error && <p role="alert" className="error">{error}</p>}
      {status && <p role="status" className="run-info">{status}</p>}
      {!loadError && !approvals && <p className="muted">正在读取待审批任务…</p>}
      {!loadError && approvals?.length === 0 && <p className="muted">没有待审批任务。</p>}
      {approvals?.map((a) => {
        const simulated = a.execution_environment === "mock";
        return (
          <section className="card" key={a.approval_id}>
            <div className="row">
              <span className={simulated ? "badge ok" : "badge danger"}>
                {simulated ? "模拟执行" : "真实执行"}
              </span>
              {a.recovered && <span className="badge warn">重启后恢复</span>}
              <span className="badge">{a.scenario}</span>
              <span className="muted">
                第 {a.held_step + 1} 步{a.total_steps ? `，共 ${a.total_steps} 步` : ""}
              </span>
            </div>
            <h2 style={{ marginTop: 14, whiteSpace: "pre-wrap" }}>{a.prompt}</h2>
            <div className="steps">
              <strong>{a.tool}</strong>
              <div style={{ whiteSpace: "pre-wrap" }}>{JSON.stringify(a.args)}</div>
            </div>
            <p>{simulated ? "批准后仅模拟此操作。" : "批准后可能修改工作区或向外部服务发送数据。"}</p>
            <details className="muted">
              <summary>审批原因与编号</summary>
              <p>{a.reason}</p>
              <p className="mono">{a.task_id} · {a.approval_id}</p>
            </details>
            <div className="row gap" style={{ marginTop: 14 }}>
              <button onClick={() => resolve(a, "approve")} disabled={!!busy || !!loadError}>
                {simulated ? "批准模拟" : "批准执行"}
              </button>
              <button className="danger" onClick={() => resolve(a, "reject")} disabled={!!busy || !!loadError}>
                拒绝
              </button>
              {busy === a.approval_id && <span role="status">正在提交…</span>}
            </div>
          </section>
        );
      })}
    </div>
  );
}
