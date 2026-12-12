"""Live LLM provider — the OpenAI-compatible adapter, plus the wiring factory.

This is a *real* adapter, not a skeleton: ``OpenAICompatProvider.complete()``
issues an HTTP POST to any OpenAI-compatible ``/chat/completions`` endpoint and
parses the response. One adapter covers Ollama (``http://localhost:11434/v1``,
no key), DeepSeek, 智谱, Moonshot, OpenAI, SiliconFlow, and any other service
that speaks the OpenAI chat protocol — the only difference between them is the
``base_url``/``model``/``api_key`` you configure.

Design notes:
* Uses ``httpx`` (pure Python) rather than the ``openai`` SDK, so there is no
  heavyweight dependency and the request/response shape is fully under our
  control. httpx is an opt-in ``[live]`` extra.
* The API key lives in the config file (gitignored) — never in git, never echoed
  back by the config endpoint. An empty key (local Ollama) simply omits the
  Authorization header.
* Tool calls: OpenAI function-calling is spotty across providers (Ollama models
  vary). So the adapter prefers the native ``tool_calls`` field when present, and
  otherwise parses a ``tool: <name> <args...>`` line from the model's text. The
  AgentRuntime's ReAct loop works with either — it just reads ``tool_calls``.
* Failures surface as exceptions the runtime catches into a FAILED task — the
  adapter never fabricates a response (that would break the governance invariant).
"""
from __future__ import annotations

import json
import re
from typing import Any

from taiyi.llm.base import DEFAULT_LIVE_MODEL, LLMMessage, LLMProvider, LLMResponse, ToolCall

# Matches the tool-call convention the system prompt teaches the model to emit:
#   tool: shell:git status
#   tool: notify:feishu --msg hello world
_TOOL_LINE = re.compile(r"^\s*tool:\s*(\S+)(?:\s+(.*))?$", re.MULTILINE)


def _messages_to_openai(messages: list[LLMMessage]) -> list[dict]:
    """taiyi LLMMessage -> OpenAI {role, content}.

    taiyi uses a ``system`` role for both the system prompt and the scenario
    injection; OpenAI accepts multiple system messages, so we pass them through.
    """
    return [{"role": m.role, "content": m.content} for m in messages]


def _parse_tool_calls_from_text(text: str) -> list[ToolCall]:
    """Fall back to text parsing when the provider returns no native tool_calls.

    The system prompt asks the model to emit ``tool: <name> <args...>`` on its own
    line when it wants to call a tool. We split args on whitespace (taiyi tool
    args are string tokens). Only the first such line is honored — the ReAct loop
    calls one tool per turn.
    """
    m = _TOOL_LINE.search(text)
    if not m:
        return []
    tool = m.group(1)
    rest = (m.group(2) or "").strip()
    args = rest.split() if rest else []
    return [ToolCall(tool=tool, args=args)]


class OpenAICompatProvider(LLMProvider):
    """Calls any OpenAI-compatible /chat/completions endpoint via httpx."""

    def __init__(
        self,
        base_url: str,
        model: str | None = None,
        api_key: str | None = None,
        *,
        name: str = "openai_compat",
        timeout: float = 60.0,
        transport: Any = None,  # injected for tests (httpx MockTransport)
    ):
        self.name = name
        self._base_url = base_url.rstrip("/")
        self._model = model or DEFAULT_LIVE_MODEL
        self._api_key = api_key or None
        self._timeout = timeout
        self._transport = transport  # None in production → real network

    def complete(
        self, messages: list[LLMMessage], *, tools: list[str] | None = None
    ) -> LLMResponse:
        import httpx  # local import: offline deployments never need httpx

        url = f"{self._base_url}/chat/completions"
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        body: dict = {
            "model": self._model,
            "messages": _messages_to_openai(messages),
            "temperature": 0,
        }
        # When the caller lists tool names, describe them in the prompt so models
        # without native function-calling can still emit a tool line. (Native
        # tool-calling is attempted only if the provider supports it; we don't
        # send a `tools` schema to keep this portable across Ollama models.)
        if tools:
            body["messages"] = _with_tool_hint(body["messages"], tools)

        try:
            with httpx.Client(transport=self._transport, timeout=self._timeout) as client:
                resp = client.post(url, json=body, headers=headers)
                resp.raise_for_status()
        except httpx.HTTPStatusError as e:
            # The upstream message can reflect both prompts and Authorization.
            raise RuntimeError(f"LLM endpoint returned HTTP {e.response.status_code}") from None
        except httpx.HTTPError as e:
            raise RuntimeError(f"LLM request failed ({type(e).__name__})") from None

        try:
            data = resp.json()
            result = self._to_response(data, self._model)
            if not isinstance(result.text, str) or not (result.text.strip() or result.tool_calls):
                raise ValueError
            return result
        except (ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError):
            raise RuntimeError("Invalid or empty LLM response") from None

    @property
    def model(self) -> str:
        return self._model

    @property
    def base_url(self) -> str:
        return self._base_url

    @property
    def api_key_set(self) -> bool:
        return bool(self._api_key)

    def with_model(self, model: str, *, route: str) -> "OpenAICompatProvider":
        """Clone endpoint/auth settings while selecting a route-specific model."""

        return OpenAICompatProvider(
            base_url=self._base_url,
            model=model,
            api_key=self._api_key,
            name=f"{self.name}:{route}",
            timeout=self._timeout,
            transport=self._transport,
        )

    @staticmethod
    def _to_response(data: dict, model: str) -> LLMResponse:
        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message", {}) or {}
        text = msg.get("content") or ""
        tool_calls: list[ToolCall] = []

        # Prefer native tool_calls when the provider returns them.
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function", {}) or {}
            name = fn.get("name")
            if not name:
                continue
            raw_args = fn.get("arguments", "")
            args = _coerce_args(raw_args)
            tool_calls.append(ToolCall(tool=name, args=args))

        # Fall back to parsing a `tool:` line from the text.
        if not tool_calls and text:
            tool_calls = _parse_tool_calls_from_text(text)

        return LLMResponse(text=text, tool_calls=tool_calls, model=model)


def _coerce_args(raw: Any) -> list[str]:
    """Normalise OpenAI function arguments (a JSON string) to taiyi's list[str]."""
    if isinstance(raw, list):
        return [str(a) for a in raw]
    if isinstance(raw, str) and raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return [str(a) for a in parsed]
            if isinstance(parsed, dict):
                # A single-object arg: flatten values to positional tokens.
                return [str(v) for v in parsed.values()]
            return [str(parsed)]
        except json.JSONDecodeError:
            return raw.split()
    return []


def _with_tool_hint(messages: list[dict], tools: list[str]) -> list[dict]:
    """Append a system note describing available tools and the call syntax.

    Kept as a separate message so the model's own system/scenario context is
    untouched. This is what makes the adapter portable: a model that supports
    native function-calling ignores the hint and returns tool_calls; one that
    doesn't follows the hint and emits a `tool:` line we parse.
    """
    hint = (
        "When you want to call a tool, reply with a single line in the form "
        "`tool: <name> <arg1> <arg2> ...` and nothing else. Available tools: "
        + ", ".join(tools)
        + ". If you have the answer (no tool needed), reply with the answer text."
    )
    return messages + [{"role": "system", "content": hint}]


def make_provider(cfg) -> LLMProvider | None:
    """Construct the LLM provider selected by ``cfg``.

    Returns ``None`` for ``offline`` (the default) — the gateway then falls back
    to the keyword planner and offline providers, so the whole agent loop still
    runs with zero tokens and zero network.

    For ``openai_compat`` / ``ollama`` it returns a live ``OpenAICompatProvider``
    wired to ``cfg.base_url`` / ``cfg.model`` / ``cfg.api_key`` (or the env var
    named by ``cfg.api_key_env``).

    A live provider that is misconfigured (missing base_url) or whose transport
    is unavailable (httpx not installed) DEGRADES to offline with a warning,
    rather than crashing the gateway at startup — a bad LLM config should never
    make the whole agent unstartable. The offline fallback still serves the web
    UI and the governance/audit machinery.
    """
    provider = (getattr(cfg, "provider", "offline") or "offline").lower()
    if provider == "offline":
        return None

    if provider in ("openai_compat", "ollama"):
        base_url = getattr(cfg, "base_url", None)
        if not base_url:
            _warn(f"provider={provider!r} but base_url is unset — degrading to offline. "
                  f"Set base_url (e.g. http://localhost:11434/v1) in taiyi.yaml and restart.")
            return None
        # Verify the transport is importable NOW (not lazily at first call), so a
        # missing [live] extra surfaces at startup with a clear message instead of
        # a bare ModuleNotFoundError deep in a task.
        try:
            import httpx  # noqa: F401
        except ImportError:
            _warn(f"provider={provider!r} needs httpx — run `pip install -e '.[live]'` "
                  f"and restart. Degrading to offline for now.")
            return None
        model = getattr(cfg, "model", None)
        # api_key_env (a variable name) takes precedence over api_key (a value),
        # so a deployment can avoid storing the key in the file.
        import os

        key = getattr(cfg, "api_key", None)
        env_name = getattr(cfg, "api_key_env", None)
        if env_name:
            key = os.environ.get(env_name) or key
        return OpenAICompatProvider(
            base_url=base_url, model=model, api_key=key,
            name=f"live:{provider}",
        )

    # Unknown provider — degrade with a warning rather than crash.
    _warn(f"unknown provider {provider!r} — use offline | openai_compat | ollama. "
          f"Degrading to offline.")
    return None


def make_provider_router(cfg, default: LLMProvider | None = None):
    """Build the three-strategy router from one OpenAI-compatible endpoint.

    ``model`` remains the universal fallback. Optional quality/balanced/
    efficiency model ids create explicit routes on the same endpoint. Programmatic
    users can construct :class:`ProviderRouter` directly for cross-provider pools.
    """

    from taiyi.llm.router import ProviderRouter

    default = default or make_provider(cfg)
    if default is None:
        return None

    routes = {}
    if isinstance(default, OpenAICompatProvider):
        for field, strategy, route in (
            ("quality_model", "strongest_capable", "quality"),
            ("balanced_model", "adaptive", "balanced"),
            ("efficiency_model", "fastest_capable", "efficiency"),
        ):
            model = getattr(cfg, field, None)
            if model:
                routes[strategy] = default.with_model(str(model), route=route)
    return ProviderRouter(default, **routes)


def _warn(msg: str) -> None:
    import sys

    print(f"[taiyi] WARNING: {msg}", file=sys.stderr)


__all__ = ["OpenAICompatProvider", "make_provider", "make_provider_router"]
