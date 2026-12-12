# 太一 / The One (Taiyi)

**0.3.0rc1 · single-user preview** · [Install and upgrade (中文)](./安装使用指南.md) · [Download tested builds](https://github.com/zachshi-ai/TaiYi-Agent/actions/workflows/install.yml) · [Mac guide](./deploy/macos/README.md)

Download the Apple Silicon DMG or Python wheel from a successful build. The DMG lacks Developer ID signing and notarization. After a Python install, run `taiyi start` to create a local profile and open the UI. The home page processes selected files offline. Try the expense example and download the cleaned Excel workbook and Word report. Configure an OpenAI-compatible model, restart and select 模型 Agent for a tool-calling loop with follow-ups. The plugin page supports JSON tool sequences and single-file instruction skills. The separate Chat executor still defaults to simulation.

> © 2026 zachshi-ai · 保留所有权利 · 仅限学术研究与非商业性使用,禁止任何商业用途;商业授权需作者书面许可。

> An Agent harness / Agent OS prototype for *deterministic* production tasks
> (code, transactions, compliance, process execution). Its reason to exist is one design
> decision: **governance authority and scheduling authority are physically
> separated.** A module that both does the work and signs off on the work has an
> incentive to skip the sign-off — Taiyi removes that incentive by design.
>
> 中文说明见 [`README_zh.md`](./README_zh.md)。

The project started from a real incident: an agent reported "task complete" while
silently swapping the git commit author, recording the user's code under someone
else's name. Surface success ≠ actually correct. Taiyi's goal is to make the
*implicit* acceptance criteria — authorship, compliance, safety — into code the
model **cannot bypass**, rather than rules it is merely asked to remember.

## Where things are — organized as 学 · 研 · 产 · 用 (learning · research · production · practices)

| Path | What |
|---|---|
| **Production (产)** — the Agent itself, stays at root | |
| `src/taiyi/` | **Production code** — 17 modules, built module by module |
| `tests/` | Tests covering governance, operating modes, and executable Skill gates |
| `web/` | Bundled React web UI (build output in `web/dist`) |
| `deploy/` | Dockerfile + docker-compose |
| `pyproject.toml` · `taiyi.example.yaml` | Packaging + config template |
| **Learning (学)** — why it's designed this way (`learning/`) | |
| [`learning/docs/`](./learning/docs/) | Design philosophy + five-layer architecture |
| [`learning/prd/`](./learning/prd/) | Product requirements & version plan |
| [`learning/tech/`](./learning/tech/) | Components, interfaces, deployment |
| [`learning/research/`](./learning/research/) | Borrowed-pattern analysis (how others do it) |
| [`learning/assets/`](./learning/assets/) | Interactive architecture diagram |
| [`learning/DEVELOPMENT_PLAN.md`](./learning/DEVELOPMENT_PLAN.md) | The modular build order |
| **Research (研)** — turning theory into a path; test & demo (`research/`) | |
| [`research/examples/`](./research/examples/) | Runnable examples against the production package |
| [`research/demo/`](./research/demo/) | Phase 0 throwaway demo (mock everything; reference only) |
| **Practices (用)** — production-baked best practices (`practices/`) | |
| [`practices/`](./practices/) | Field-tested skills, prompts, ops notes (growing) |

## Current status

The file workbench runs bounded local workflows or up to 12 model rounds on selected documents. It records tool use, supports cancellation and stores results in a private local SQLite database. An interrupted job requires a manual restart. The model interface is tested with a local HTTP fixture. Provider quality and model-generated conclusions need independent review.

The sections below describe the separate governed task runtime. The business connectors remain incomplete. A request entering the task runtime via CLI, HTTP or the Chat page is anchored to a
business goal, matched to a scenario, planned (rule- or LLM-driven), gated
step-by-step by governance, given a second-opinion review by the expert
committee, executed by the configured backend only when cleared, independently
validated (a failed check bounces it back), scored for value contribution,
traced/metered, remembered, and fed to the OODA outer loop — which turns a
recurring failure into a permanent governance check and sediments repeated work
into a gated skill. The loop is real: trajectories persist across restarts,
suggestions are filed automatically every task, and a human approves them into
the read-only rule/skill set on the next start. Every request also resolves a
quality/balanced/efficiency policy, freezes a Task Contract, and records per-
criterion evidence bound to the immutable contract, checker kind, and current
artifact digest before the independent completion controller can say done. The
contract also freezes operation parameters (for example Git remote/ref and refund
amount), and validation observes full tool calls rather than tool names alone. See
[`learning/docs/05_Immutable_Acceptance_Contracts.md`](./learning/docs/05_Immutable_Acceptance_Contracts.md).

Completion truth is independent from operating mode. A tool action run by the
side-effect-free mock executor ends in `SIMULATED`, even when every Harness check
passes; only a non-mock execution can end in `COMPLETED`. Simulations are not
remembered, value-scored, or mined into new Skills as delivered work.

Skill admission is no longer inferred from a complete Markdown file. Every
Skill needs at least three automatic cases; the nine cases shipped with the
three built-in Skills execute through the current
governance, scheduling, and validation path, produce an artifact-bound release
lock, and rerun when the gateway loads. Their evidence environment is explicitly
`mock`, and successful action cases end in `SIMULATED`: they prove Harness
behaviour, not live SQL, notification, refund, or Git
connector readiness. See
[`learning/docs/03_Executable_Skill_Quality_Gates.md`](./learning/docs/03_Executable_Skill_Quality_Gates.md).

### Three operating modes

- **Quality** — clarify material ambiguity, exhaustive evidence, up to 3 validation attempts.
- **Balanced** — ask on high-impact ambiguity, standard evidence, risk-triggered independent review, up to 2 attempts.
- **Efficiency** — AI-led reversible defaults, critical evidence, 1 attempt.

In Agent Runtime and model-backed Workflow Runtime the modes route to `quality_model`, `balanced_model`, and
`efficiency_model`. An unset route falls back to the default `model` and records
`fallback=true` in task evidence. All modes share the same governance and
authorization floor. See
[`learning/docs/02_Operating_Modes.md`](./learning/docs/02_Operating_Modes.md) and
[`learning/docs/04_Provider_Routing.md`](./learning/docs/04_Provider_Routing.md).

Quality mode also requires at least one objective-specific checker. Baseline
hygiene such as non-empty output cannot certify an unknown task as correct;
low-risk efficiency work may use that path only with an explicit
`coverage=baseline_only` label.

### Durable run protocol

All three modes share one persistence and recovery floor. `TaskState` describes
the user-visible outcome while an independent `RunPhase` reports whether the
harness is waiting for the model, requesting a permit, running a tool,
validating, waiting for approval, recovering, or truly `SETTLED`. A timeout in
`TOOL_RUNNING` therefore cannot be mislabeled as an LLM timeout, and a suspended
approval cannot be mistaken for a fully finished run.

With `base_dir` configured, every task writes fsync'd typed events and an atomic
checkpoint. Workflow and ReAct approvals persist the frozen contract, prior
steps, plan or conversation, and continuation point; a new process restores the
approval queue and still re-checks governance before execution. TaiYi does not
yet auto-rerun an operation found in `TOOL_RUNNING` after a crash because its
external effect may be ambiguous. Durable job ids, idempotency, and post-crash
authority verification are the next safety boundary. See
[`learning/docs/07_Durable_Runtime_Protocol.md`](./learning/docs/07_Durable_Runtime_Protocol.md).

With `executor: sandbox`, Taiyi can also enable a read-only Git authority. It
snapshots HEAD and repository-local identity before execution, then independently
proves that a new commit exists and that both author and committer match the
frozen identity. See
[`learning/docs/06_External_Authority_Checks.md`](./learning/docs/06_External_Authority_Checks.md).

An opt-in Git remote authority freezes the intended commit, remote URL digest,
and branch before a push, then runs a separate read-only `git ls-remote` check.
A successful executor receipt cannot certify a remote branch that did not move.

For GitHub remotes, an additional opt-in platform authority queries GitHub after
the push. It separately proves that the GitHub branch points to the frozen SHA
and that GitHub maps both author and committer to the configured expected login.
This closes the gap between a locally correct email and the account attribution
shown by GitHub.

Sandbox business tools fail closed when no SQL, notification, or refund Connector
is configured; a `[deferred:...]` result is never treated as successful execution.
Task responses expose `execution_environment=mock|workspace|custom` so simulated
work cannot be mistaken for workspace execution; mock tool actions have the
distinct terminal state `SIMULATED` rather than `COMPLETED`.

The layers: M1
Governance Core (rules-as-data, fail-closed, audit log); M2 Scheduler + boundary
(no execution capability; permits only); M3 Task Runtime (PDCA loop + state
machine); M4 LLM layer (a model **cannot bypass governance**; the
**OpenAI-compatible adapter is wired and verified** — Ollama / DeepSeek / 智谱 /
Moonshot / OpenAI all work via one `base_url`); M5 Tool Runtime (sandboxed
execution, credential isolation, SSRF, **macOS `sandbox-exec` deny-all
isolation**); M6 Validation Engine (cheapest-first checklists, isolated/
calibrated model judge, bounce-back); M7 Memory (5-layer SQLite/FTS5/vector/
Honcho, **multi-turn session history**); M8 Scenario + Skill engine (scenarios
as data; runtime admission requires executable cases, an artifact-bound release
lock, and a current-process rerun); M9
Gateway (stdlib HTTP + CLI, auth/rate-limit, OpenAI-compatible endpoint,
**bundled React web UI served same-origin**); M10 Value Stream (dual-mode goal
anchoring, value-contribution scoring, bottleneck detection); M11 Observability
(per-task traces, Prometheus `/metrics`, structured logs); M12 Iteration/OODA
(**closed loop**: SQLite-persisted trajectories, auto-filed suggestions,
human-approved rule/skill patches, validator regression set); M13 Multi-agent
(expert matrix with red-line veto and precedence arbitration — **wired as a
second permit gate that only tightens**, never loosens a governance decision);
M14 MCP server + channel adapter + Skill market (Taiyi callable by MCP clients,
still governed; gated skill installs); M15 Configuration & deployment
(taiyi.yaml + Docker); M16 Iterative agent loop (reason → act → observe, the
default "highest decision-maker" path); M17 Human approval & resume (HITL, with
**resume re-checking the permit** so a rule tightened during suspend is honored).
### Run it yourself

Install the candidate branch with pipx and Python 3.11+ or use a wheel from a specific build.

```bash
pipx install "taiyi[live] @ git+https://github.com/zachshi-ai/TaiYi-Agent.git@feat/installable-runtime"
taiyi doctor
taiyi start
```

This creates a private profile under `~/Library/Application Support/Taiyi/` on macOS or `~/.taiyi/` on Linux. Use `taiyi start --port 0` for a free port. Run only one gateway per data directory. The UI distinguishes active settings from saved settings. Restart after changing the model.

For development, use a separate virtual environment in the repository root.

```bash
python -m pip install -e ".[dev]"
taiyi init -y
taiyi serve --config taiyi.yaml
```

For Compose, export a private `TAIYI_AUTH_TOKENS` value, then run `docker compose -f deploy/docker-compose.yml up --build --wait`. The host port is bound to loopback. The default container uses a mock executor and a persistent volume.

The gateway handles one task or approval mutation at a time. A competing mutation receives 503 without being queued. Keep this deployment private. Bearer tokens share one permission scope. Both real execution over HTTP and non-loopback binds require a token. The local command backend runs with the host user's permissions. Set `sandbox_backend: sandbox_exec` explicitly on a supported Mac for OS-level restrictions on child processes. See [the configuration template](./taiyi.example.yaml) for provider and authority settings.

### Explore the layers

```bash
# Taiyi as an MCP server — governed tools for Claude Code / Cursor / etc.
python3 research/examples/mcp_demo.py        # or:  PYTHONPATH=src python3 -m taiyi.cli mcp

# Multi-agent review: red-line veto + precedence arbitration (contract review)
python3 research/examples/multi_agent_demo.py

# Iteration/OODA: a failure becomes a permanent check; repeated work becomes a skill
python3 research/examples/iteration_demo.py

# Observability: per-task traces, Prometheus metrics, structured logs
python3 research/examples/observability_demo.py

# Value-stream alignment: goal anchoring, scoring, bottleneck detection
python3 research/examples/value_stream_demo.py

# Run a task from the CLI (scenario auto-matched)
PYTHONPATH=src python3 -m taiyi.cli run "commit my changes"
# ...or start the HTTP gateway:  PYTHONPATH=src python3 -m taiyi.cli serve

# The gateway over HTTP-agnostic handlers (tasks, OpenAI-compatible chat, auth)
python3 research/examples/gateway_demo.py

# Scenario matching + the skill quality gate (ungated skills are refused)
python3 research/examples/skills_demo.py

# Memory: short-term, full-text (FTS5), semantic (vector), Honcho user model
python3 research/examples/memory_demo.py

# Validation: cheapest-first checks, isolated model judge, bounce-back into PDCA
python3 research/examples/validation_demo.py

# The founding case, for real: a governed commit in a throwaway git repo
python3 research/examples/sandbox_demo.py

# A model proposes tool calls; a prompt-injected one is still denied (no tokens)
python3 research/examples/llm_offline_demo.py

# Whole tasks through the PDCA loop, and the layers individually:
python3 research/examples/runtime_demo.py
python3 research/examples/governance_demo.py   # the governance engine on the founding cases
python3 research/examples/scheduler_demo.py    # planning + the governance boundary

# Run the test suite
pip install -e ".[dev]"
pytest
taiyi verify-skills  # execute the 9 built-in Skill gate cases
```

Expected from the example:

```
Identity override (founding incident)      -> DENY          authorship.git_identity.no_override
rm -rf /                                   -> DENY          safety.recursive_delete.no_critical_path
git push                                   -> NEEDS_REVIEW  dev.git.push_needs_review
Refund 200                                 -> NEEDS_REVIEW  customer_service.refund.amount_over_threshold
```

## Rules are data, not prose

Red lines and scenario constraints live in `src/taiyi/rules/*.yaml`, so they are
reviewable via `git diff`, testable as fixtures, and loadable without re-parsing
a prompt. Adding a rule is a reviewed file change, never a runtime call from the
scheduler:

```yaml
id: authorship.git_identity.no_override
domain: authorship
severity: red_line
applies_to: ["shell:git*"]
trigger: pre_execution
check:
  type: deterministic
  match: args_any
  patterns: ["-c user.name=", "-c user.email=", "--author="]
on_fail:
  action: block
  message: "Overriding the git committer/author identity is forbidden."
precedence: 90
owner: platform-security
```

## Credits

Theory and original engineering reflection by **zachshi** (the
[@zachshi-ai](https://github.com/zachshi-ai) article under `research/`). AI
collaboration on docs/architecture: Mavis (MiniMax), Doubao (ByteDance), Claude
(Anthropic). Engineering references (implementation only): OpenClaw, NousResearch
(Hermes).

> The one that goes far is always the one that walks steady.
