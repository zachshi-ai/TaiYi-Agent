"""Transport-agnostic request handling.

`GatewayApp.handle(method, path, headers, body)` returns `(status, dict)` and is
the same whether the request arrived over stdlib http.server, a test harness, or
(later) FastAPI. Keeping routing/auth here, separate from any HTTP framework, is
why the gateway is testable without binding a socket.
"""
from __future__ import annotations

import json
from threading import Lock
from urllib.parse import unquote

from taiyi.gateway.auth import AuthPolicy, RateLimiter
from taiyi.gateway.core import Gateway
from taiyi.gateway.openai_compat import last_user_message, to_openai_response
from taiyi.runtime import TaskContext


def task_summary(ctx: TaskContext) -> dict:
    return {
        "task_id": ctx.task_id,
        "state": ctx.state.value,
        "phase": ctx.phase.value,
        "settled": ctx.settled,
        "attempt_id": ctx.attempt_id,
        "failure_kind": ctx.failure_kind,
        "scenario": ctx.scenario,
        "skill": ctx.selected_skill or (ctx.plan.skill_name if ctx.plan else None),
        "approval_id": ctx.approval_id,
        "executed_action_count": ctx.executed_action_count,
        "final_output": ctx.final_output,
        "error": ctx.error,
        "validation_summary": ctx.validation_summary,
        "operating_mode": ctx.operating_mode,
        "execution_environment": ctx.execution_environment,
        "policy": ctx.policy.to_dict() if ctx.policy else None,
        "provider_route": ctx.provider_route,
        "contract": ctx.contract.to_dict() if ctx.contract else None,
        "evidence": ctx.evidence.to_dict(),
        "steps": [s.to_dict() for s in ctx.step_results],
        "goal": ctx.goal.to_dict() if ctx.goal else None,
        "value_contribution": ctx.value_contribution.to_dict() if ctx.value_contribution else None,
    }


class GatewayApp:
    def __init__(
        self,
        gateway: Gateway,
        *,
        auth: AuthPolicy | None = None,
        rate_limiter: RateLimiter | None = None,
    ):
        self.gateway = gateway
        self.auth = auth or AuthPolicy()
        self.rate = rate_limiter
        # One local runtime owns one pair of SQLite connections. Do not queue
        # additional mutations that might run after an HTTP client has timed out.
        self._execution = Lock()
        self._workbench = None
        self._workbench_lock = Lock()
        # config_path is set by the CLI when the gateway was built from a config
        # file; PUT /v1/config writes back to it. None means "no config file to
        # write back to" (e.g. built from defaults/flags).
        self.config_path: str | None = None

    def handle(self, method: str, path: str, headers, body):
        if method == "GET" and path == "/healthz":
            return 200, {"status": "ok"}
        if not self.auth.authorize(headers):
            return 401, {"error": "unauthorized"}
        if self.rate is not None and not self.rate.allow(self._identity(headers)):
            return 429, {"error": "rate limited"}

        if method == "GET" and path == "/metrics":
            if self.gateway.obs is None:
                return 404, {"error": "metrics not enabled"}
            return 200, self.gateway.obs.render_metrics()  # text/plain payload
        if method == "GET" and path == "/v1/metrics.json":
            return self._metrics_json()

        try:
            payload = json.loads(body) if body else {}
        except (ValueError, RecursionError):
            return 400, {"error": "invalid json"}
        if not isinstance(payload, dict):
            return 400, {"error": "request body must be a JSON object"}

        if path.startswith("/v1/workbench/"):
            with self._workbench_lock:
                if self._workbench is None:
                    from taiyi.workbench.service import Workbench
                    self._workbench = Workbench(self.gateway)
            return self._workbench.handle(method, path.removeprefix("/v1/workbench"), payload)

        if method == "POST" and path in ("/v1/tasks", "/v1/chat/completions"):
            for key in ("scenario", "operating_mode", "session_id", "user_id"):
                if key in payload and not isinstance(payload[key], str):
                    if key in ("operating_mode", "scenario") and payload[key] is None:
                        continue
                    return 400, {"error": f"{key} must be a string"}
        if method == "POST" and (
            path in ("/v1/tasks", "/v1/chat/completions", "/v1/approvals/resolve")
            or path.startswith("/v1/review/")
        ):
            if not self._execution.acquire(blocking=False):
                return 503, {"error": "太一正在处理另一个任务。本次请求未执行，请稍后重试。"}
            try:
                if path == "/v1/tasks":
                    return self._tasks(payload)
                if path == "/v1/chat/completions":
                    return self._chat(payload)
                if path == "/v1/approvals/resolve":
                    return self._resolve_approval(payload)
                return self._resolve_review(path, payload)
            finally:
                self._execution.release()
        if method == "POST" and path == "/v1/review":
            return self._review(payload)
        if method == "GET" and path == "/v1/approvals":
            return self._list_approvals()
        # OODA Act gate: list pending rule/skill suggestions and resolve them.
        if method == "GET" and path == "/v1/review/pending":
            return self._list_review()
        # --- read-only browse endpoints for the web UI -------------------------
        if method == "GET" and path == "/v1/sessions":
            return self._list_sessions()
        if method == "GET" and path.startswith("/v1/sessions/") and path.endswith("/messages"):
            return self._session_messages(path)
        if method == "GET" and path == "/v1/memories":
            return self._list_memories()
        if method == "GET" and path == "/v1/skills":
            return self._list_skills()
        if method == "GET" and path == "/v1/trajectories":
            return self._list_trajectories()
        if method == "GET" and path.startswith("/v1/trajectories/"):
            return self._get_trajectory(path)
        if method == "GET" and path == "/v1/report":
            return self._report()
        if method == "GET" and path == "/v1/config":
            return self._get_config()
        if method == "PUT" and path == "/v1/config":
            return self._put_config(payload)
        if method == "POST" and path == "/v1/config/test":
            return self._test_config(payload)
        return 404, {"error": "not found"}

    # --- routes --------------------------------------------------------------
    def _executor_name(self) -> str:
        environment = getattr(self.gateway.runtime.executor, "environment", "custom")
        return "sandbox" if environment == "workspace" else environment

    def _tasks(self, payload: dict) -> tuple[int, dict]:
        expected = payload.get("expected_executor")
        if expected is not None and expected != self._executor_name():
            return 409, {"error": "执行环境已变更，请刷新页面并确认执行方式后再提交。"}
        prompt = payload.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            return 400, {"error": "prompt must be a non-empty string"}
        try:
            ctx = self.gateway.submit(
                prompt,
                scenario=payload.get("scenario"),
                user_id=payload.get("user_id", "u1"),
                session_id=payload.get("session_id", "s1"),
                operating_mode=payload.get("operating_mode"),
            )
        except ValueError as e:
            return 400, {"error": str(e)}
        return 200, task_summary(ctx)

    def _chat(self, payload: dict) -> tuple[int, dict]:
        messages = payload.get("messages")
        if not isinstance(messages, list) or not all(isinstance(m, dict) for m in messages):
            return 400, {"error": "messages must be a list of objects"}
        prompt = last_user_message(messages)
        if not isinstance(prompt, str) or not prompt.strip():
            return 400, {"error": "no user message"}
        # Pass session_id through so multi-turn OpenAI-compatible clients can keep
        # context across requests (the runtime reads history by session_id).
        try:
            ctx = self.gateway.submit(
                prompt,
                scenario=payload.get("scenario"),
                session_id=payload.get("session_id", "s1"),
                operating_mode=payload.get("operating_mode"),
            )
        except ValueError as e:
            return 400, {"error": str(e)}
        return 200, to_openai_response(ctx, payload.get("model", "taiyi"))

    def _review(self, payload: dict) -> tuple[int, dict]:
        if self.gateway.committee is None:
            return 404, {"error": "multi-agent review not enabled"}
        subject = payload.get("subject")
        if not subject:
            return 400, {"error": "missing subject"}
        result = self.gateway.committee.review(subject, payload.get("context") or {})
        return 200, result.to_dict()

    def _list_approvals(self) -> tuple[int, dict]:
        if self.gateway.approvals is None:
            return 404, {"error": "approvals not enabled"}
        return 200, {"pending": [p.summary() for p in self.gateway.approvals.list()]}

    def _resolve_approval(self, payload: dict) -> tuple[int, dict]:
        if self.gateway.approvals is None:
            return 404, {"error": "approvals not enabled"}
        approval_id = payload.get("approval_id")
        decision = payload.get("decision")
        if not isinstance(approval_id, str) or not approval_id or decision not in ("approve", "reject"):
            return 400, {"error": "need approval_id and decision=approve|reject"}
        try:
            ctx = self.gateway.runtime.resume(approval_id, approve=(decision == "approve"))
        except KeyError:
            return 404, {"error": f"unknown approval: {approval_id}"}
        return 200, task_summary(ctx)

    def _list_review(self) -> tuple[int, dict]:
        if self.gateway.iteration is None:
            return 404, {"error": "iteration not enabled"}
        return 200, {"pending": [s.summary() for s in self.gateway.iteration.list_pending()]}

    def _resolve_review(self, path: str, payload: dict) -> tuple[int, dict]:
        if self.gateway.iteration is None:
            return 404, {"error": "iteration not enabled"}
        # path is /v1/review/{id}/approve | /v1/review/{id}/reject
        parts = path.strip("/").split("/")
        if len(parts) != 4 or parts[0] != "v1" or parts[1] != "review":
            return 404, {"error": "not found"}
        try:
            suggestion_id = int(parts[2])
        except ValueError:
            return 400, {"error": "suggestion id must be an integer"}
        action = parts[3]
        if action not in ("approve", "reject"):
            return 400, {"error": "action must be approve or reject"}
        try:
            path_written = self.gateway.resolve_review(suggestion_id, approve=(action == "approve"))
        except KeyError:
            return 404, {"error": f"unknown suggestion: {suggestion_id}"}
        except RuntimeError as e:
            return 409, {"error": str(e)}
        return 200, {"suggestion_id": suggestion_id, "action": action,
                     "written_to": str(path_written) if path_written else None}

    # --- browse / config endpoints for the web UI ---------------------------
    def _list_sessions(self) -> tuple[int, dict]:
        if self.gateway.memory is None:
            return 404, {"error": "memory not enabled"}
        return 200, {"sessions": self.gateway.memory.list_sessions()}

    def _session_messages(self, path: str) -> tuple[int, dict]:
        if self.gateway.memory is None:
            return 404, {"error": "memory not enabled"}
        # path is /v1/sessions/{id}/messages
        parts = path.strip("/").split("/")
        if len(parts) != 4 or parts[0] != "v1" or parts[1] != "sessions" or parts[3] != "messages":
            return 404, {"error": "not found"}
        session_id = unquote(parts[2])
        return 200, {"session_id": session_id,
                     "messages": self.gateway.memory.get_messages(session_id)}

    def _list_memories(self) -> tuple[int, dict]:
        if self.gateway.memory is None:
            return 404, {"error": "memory not enabled"}
        return 200, {"memories": self.gateway.memory.list_memories()}

    def _list_skills(self) -> tuple[int, dict]:
        skills = []
        for skill in sorted(self.gateway.skills.all(), key=lambda s: s.name):
            report = skill.runtime_verification
            skills.append({
                "name": skill.name,
                "summary": skill.applicability or "",
                "tags": list(skill.triggers),
                "category": skill.category,
                "release_eligible": skill.release_eligible,
                "runtime_eligible": skill.production_eligible,
                "live_ready": skill.live_ready,
                "verification_environment": skill.verification_environment,
                "verification_cases": len(skill.gate.verification) if skill.gate else 0,
                "current_run": report.to_dict() if report is not None else None,
                "problems": skill.production_problems,
            })
        return 200, {"skills": skills}

    def _list_trajectories(self) -> tuple[int, dict]:
        if self.gateway.iteration is None:
            return 404, {"error": "iteration not enabled"}
        return 200, {"trajectories": self.gateway.iteration.list_trajectories()}

    def _get_trajectory(self, path: str) -> tuple[int, dict]:
        if self.gateway.iteration is None:
            return 404, {"error": "iteration not enabled"}
        # path is /v1/trajectories/{task_id}
        parts = path.strip("/").split("/")
        if len(parts) != 3 or parts[0] != "v1" or parts[1] != "trajectories":
            return 404, {"error": "not found"}
        task_id = parts[2]
        rec = self.gateway.iteration.get_trajectory(task_id)
        if rec is None:
            return 404, {"error": f"unknown task: {task_id}"}
        return 200, rec

    def _report(self) -> tuple[int, dict]:
        if self.gateway.iteration is None:
            return 404, {"error": "iteration not enabled"}
        return 200, self.gateway.iteration.report()

    def _metrics_json(self) -> tuple[int, dict]:
        if self.gateway.obs is None:
            return 404, {"error": "metrics not enabled"}
        # Render the Prometheus text and parse the simple lines into JSON for
        # the web UI (avoids needing a Prometheus parser client-side).
        return 200, self.gateway.obs.metrics.as_json()

    def _get_config(self) -> tuple[int, dict]:
        """Read-only view of the running config. Never echoes the API key value —
        only whether one is set, so the UI can show a placeholder without leaking."""
        from taiyi.config import WRITABLE_FIELDS, saved_settings, validate_base_url

        saved = None
        if self.config_path:
            try:
                saved = saved_settings(self.config_path)
            except (OSError, ValueError):
                # A hand-edited file can be incomplete during a reload. Keep the
                # active runtime usable and disable the form until the file is valid.
                pass
        prov = getattr(self.gateway.runtime, "provider", None)
        router = getattr(self.gateway.runtime, "provider_router", None)
        if prov is None and router is not None:
            prov = router.default_provider
        provider_name = getattr(prov, "name", None) if prov else "offline"
        base_url = getattr(prov, "base_url", None)
        if base_url:
            try:
                validate_base_url(base_url)
            except ValueError:  # programmatic providers can bypass the config loader
                base_url = None
        has_key = bool(getattr(prov, "api_key_set", False))
        provider_routes = router.configured_routes() if router else {}
        validator = getattr(self.gateway.runtime, "validator", None)
        validation_authorities = (
            validator.configured_authorities()
            if validator is not None and hasattr(validator, "configured_authorities")
            else []
        )
        return 200, {
            "config_path": self.config_path,
            "runtime_mode": "agent" if type(self.gateway.runtime).__name__ == "AgentRuntime" else "workflow",
            "mode": "agent" if type(self.gateway.runtime).__name__ == "AgentRuntime" else "workflow",
            "operating_mode": getattr(
                getattr(self.gateway.runtime, "default_operating_mode", None),
                "value",
                "balanced",
            ),
            "provider": provider_name,
            "model": getattr(prov, "model", None) if prov else None,
            "quality_model": (
                None if provider_routes.get("strongest_capable", {}).get("fallback")
                else provider_routes.get("strongest_capable", {}).get("model")
            ),
            "balanced_model": (
                None if provider_routes.get("adaptive", {}).get("fallback")
                else provider_routes.get("adaptive", {}).get("model")
            ),
            "efficiency_model": (
                None if provider_routes.get("fastest_capable", {}).get("fallback")
                else provider_routes.get("fastest_capable", {}).get("model")
            ),
            "provider_routes": provider_routes,
            "validation_authorities": validation_authorities,
            "external_git_validation": any(
                a.get("name") == "git-cli" for a in validation_authorities
            ),
            "external_git_remote_validation": any(
                a.get("name") == "git-remote-cli" for a in validation_authorities
            ),
            "external_github_validation": any(
                a.get("name") == "github-cli" for a in validation_authorities
            ),
            "saved": saved,
            "executor": self._executor_name(),
            "base_url": base_url,
            "api_key_set": has_key,
            "base_dir": self.gateway.base_dir,
            "writable_fields": sorted(WRITABLE_FIELDS),
            "restart_required_after_write": True,
        }

    def _put_config(self, payload: dict) -> tuple[int, dict]:
        """Write selected fields back to the config file. Does NOT hot-swap the
        runtime — a restart is required to load the new config (by design: the
        governance and skill sets load once, read-only)."""
        if not self.config_path:
            return 409, {"error": "no config file path known (gateway not built from a config file)"}
        from taiyi.config import WRITABLE_FIELDS, save_config
        if not payload or payload.keys() - WRITABLE_FIELDS:
            return 400, {"error": f"expected writable fields only; allowed: {sorted(WRITABLE_FIELDS)}"}
        updates = dict(payload)
        if updates.get("api_key") == "":
            del updates["api_key"]
        try:
            save_config(self.config_path, updates)
        except UnicodeError:
            return 400, {"error": "invalid configuration encoding"}
        except ValueError as exc:
            return 400, {"error": str(exc)}
        except OSError:
            return 500, {"error": "cannot save configuration; check file permissions and disk space"}
        return 200, {"restart_required": True, "applied": sorted(updates),
                     "config_path": self.config_path}

    def _test_config(self, payload: dict) -> tuple[int, dict]:
        """Probe a candidate endpoint using only credentials supplied for this request."""
        from taiyi.config import validate_base_url
        from taiyi.llm import OpenAICompatProvider
        from taiyi.llm.base import LLMMessage

        provider = payload.get("provider", "openai_compat")
        if provider == "offline":
            return 200, {"ok": True, "note": "offline provider needs no connection"}
        if provider not in ("ollama", "openai_compat"):
            return 400, {"error": "unsupported provider"}
        base_url = payload.get("base_url")
        model, key = payload.get("model"), payload.get("api_key")
        if any(v is not None and not isinstance(v, str) for v in (model, key)):
            return 400, {"error": "model and api_key must be strings"}
        try:
            validate_base_url(base_url)
        except ValueError as exc:
            return 400, {"error": str(exc)}
        try:
            prov = OpenAICompatProvider(base_url=base_url, model=model, api_key=key, timeout=10.0)
            prov.complete([LLMMessage("user", "ping")])
            return 200, {"ok": True, "model": prov.model}
        except ImportError:
            return 200, {"ok": False, "error": "install taiyi[live] to connect to a model"}
        except Exception:
            # Error details and remote text can contain a reflected Authorization header.
            return 200, {"ok": False, "error": "connection failed; check endpoint, model and API key"}

    @staticmethod
    def _identity(headers) -> str:
        value = headers.get("Authorization") or headers.get("authorization") or ""
        return value[7:] if value.startswith("Bearer ") else "anonymous"
