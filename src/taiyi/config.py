"""Configuration for a self-operated Taiyi deployment.

One place to declare how an instance runs: persistence, network, auth, the
executor, validation rounds, and any custom rule/scenario/skill directories that
merge with the built-ins. Loaded from a YAML file and/or ``TAIYI_*`` environment
variables (env overrides the file), so the same image runs anywhere.
"""
from __future__ import annotations

import ipaddress
import os
import tempfile
import threading
from dataclasses import dataclass, field, fields, replace
from pathlib import Path
from urllib.parse import urlsplit

import yaml

_LIST_FIELDS = {"auth_tokens", "rules_dirs", "scenarios_dirs", "skills_dirs"}


@dataclass
class TaiyiConfig:
    base_dir: str | None = None          # persistence root (audit/memory/markdown)
    host: str = "127.0.0.1"
    port: int = 8080
    auth_tokens: tuple[str, ...] = field(default=(), repr=False)
    executor: str = "mock"               # mock | sandbox
    sandbox_dir: str | None = None       # working dir for the sandbox executor
    sandbox_backend: str = "local"       # local | sandbox_exec (macOS deny-all isolation)
    external_git_validation: bool = True # sandbox Git tasks get independent read-only verification
    external_git_remote_validation: bool = False # opt-in read-only remote-ref verification
    external_github_validation: bool = False # opt-in GitHub ref/account verification
    github_expected_login: str | None = None # required when GitHub verification is enabled
    max_rounds: int | None = None        # explicit override; None → operating-mode profile
    rules_dirs: tuple[str, ...] = ()     # extra rule dirs, merged with built-ins
    scenarios_dirs: tuple[str, ...] = ()
    skills_dirs: tuple[str, ...] = ()
    log_level: str = "info"
    # --- web UI ----------------------------------------------------------------
    static_dir: str | None = None       # directory of built web assets (web/dist); None disables UI
    config_path: str | None = None      # path the config was loaded from (for write-back via /v1/config)
    # --- control plane -------------------------------------------------------
    runtime_mode: str = "agent"          # agent (ReAct) | workflow (plan-once)
    operating_mode: str = "balanced"     # quality | balanced | efficiency
    mode: str | None = None              # deprecated alias for runtime_mode
    # --- LLM provider seam (opt-in; offline until a live adapter is wired) ---
    provider: str = "offline"            # offline | openai_compat | ollama
    model: str | None = None             # model id; None → provider default
    quality_model: str | None = None     # strongest-capable route; None → model
    balanced_model: str | None = None    # adaptive route; None → model
    efficiency_model: str | None = None  # fastest-capable route; None → model
    base_url: str | None = None          # OpenAI-compatible endpoint, e.g. http://localhost:11434/v1
    api_key: str | None = field(default=None, repr=False)
    api_key_env: str | None = None       # alt: name of env var holding the key (overrides api_key)


# The browser can change models, but cannot enable real execution, expose the
# server, or turn an arbitrary environment variable into a provider credential.
WRITABLE_FIELDS = {
    "provider", "model", "quality_model", "balanced_model", "efficiency_model",
    "runtime_mode", "operating_mode", "mode", "base_url", "api_key", "max_rounds",
}
_CHOICES = {
    "executor": ("mock", "sandbox"),
    "sandbox_backend": ("local", "sandbox_exec"),
    "provider": ("offline", "openai_compat", "ollama"),
    "runtime_mode": ("agent", "workflow"),
    "operating_mode": ("quality", "balanced", "efficiency"),
}
_SAVE_LOCK = threading.Lock()


class _ConfigLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        data = super().construct_mapping(node, deep=deep)
        if len(data) != len(node.value):
            raise ValueError("duplicate configuration key")
        return data


def _parse(text: str) -> dict:
    try:
        data = yaml.load(text, Loader=_ConfigLoader)
    except (yaml.YAMLError, ValueError, RecursionError, OverflowError):
        # PyYAML diagnostics can include a whole line containing a credential.
        raise ValueError("invalid YAML or duplicate configuration key") from None
    if not isinstance(data, dict):
        raise ValueError("configuration must be a YAML mapping")
    return data


def validate_base_url(value: str) -> None:
    """Reject credentials in URLs. This URL is displayed by the web UI."""
    try:
        url = urlsplit(value)
        valid = (
            url.scheme in {"http", "https"} and url.hostname and url.port != 0
            and url.username is None and not url.query and not url.fragment
            and "\\" not in value and not any(c.isspace() for c in value)
        )
    except (TypeError, ValueError, AttributeError):
        valid = False
    if not valid:
        raise ValueError("base_url must be an HTTP(S) URL without credentials, query or fragment")


def _validate_fields(cfg: TaiyiConfig) -> None:
    """A file can be partial when remaining fields come from the environment."""
    for f in fields(cfg):
        value = getattr(cfg, f.name)
        if value is None and f.default is None:
            continue
        if f.name in _LIST_FIELDS:
            if not isinstance(value, tuple) or any(
                not isinstance(item, str) or not item.strip() for item in value
            ):
                raise ValueError(f"{f.name} must be a list of non-empty strings")
        elif isinstance(f.default, bool):
            if not isinstance(value, bool):
                raise ValueError(f"{f.name} must be a boolean")
        elif f.name in {"port", "max_rounds"}:
            if type(value) is not int:
                raise ValueError(f"{f.name} must be an integer")
        elif not isinstance(value, str) or any(c in value for c in "\n\r\0"):
            raise ValueError(f"{f.name} must be a single-line string")
    for name, choices in _CHOICES.items():
        if getattr(cfg, name) not in choices:
            raise ValueError(f"{name} must be one of {', '.join(choices)}")
    if not cfg.host.strip() or not 0 <= cfg.port <= 65535:
        raise ValueError("host is required and port must be between 0 and 65535")
    if cfg.max_rounds is not None and cfg.max_rounds < 1:
        raise ValueError("max_rounds must be positive")
    if any(not t.isascii() or not t.isprintable() or " " in t for t in cfg.auth_tokens):
        raise ValueError("auth_tokens must contain ASCII tokens without whitespace")
    if cfg.base_url:
        validate_base_url(cfg.base_url)


def validate_config(cfg: TaiyiConfig) -> None:
    """Validate the effective configuration, including CLI overrides."""
    _validate_fields(cfg)
    if cfg.provider != "offline" and not cfg.base_url:
        raise ValueError("base_url is required for a live provider")
    if cfg.external_github_validation and not cfg.github_expected_login:
        raise ValueError("github_expected_login is required for GitHub validation")


def validate_runtime(cfg: TaiyiConfig) -> None:
    """A configured deployment must not silently switch providers or isolation."""
    validate_config(cfg)
    if cfg.provider != "offline":
        try:
            import httpx  # noqa: F401
        except ImportError:
            raise ValueError("Live provider needs httpx. Install Taiyi with the [live] extra.") from None
        if cfg.api_key_env and not os.getenv(cfg.api_key_env):
            raise ValueError("The configured api_key_env variable is missing or empty.")
    if cfg.executor == "sandbox":
        from taiyi.tools import SandboxExecutor

        SandboxExecutor.check_backend(cfg.sandbox_backend)


def validate_listener(cfg: TaiyiConfig) -> None:
    """The only token-free deployment is a mock executor on IPv4 loopback."""
    try:
        local = cfg.host == "localhost" or ipaddress.IPv4Address(cfg.host).is_loopback
    except ipaddress.AddressValueError:
        local = False
    if not cfg.auth_tokens and (not local or cfg.executor != "mock"):
        raise ValueError("External listeners and real execution require TAIYI_AUTH_TOKENS or --token.")


def _from_mapping(data: dict) -> TaiyiConfig:
    valid = {f.name for f in fields(TaiyiConfig)} - {"config_path"}
    kwargs = {key: value for key, value in data.items() if key in valid}
    for name in _LIST_FIELDS:
        if name in kwargs and isinstance(kwargs[name], list):
            kwargs[name] = tuple(kwargs[name])
    # Backward compatibility with v0.1, where mode meant execution shape.
    if "runtime_mode" not in kwargs and kwargs.get("mode") is not None:
        kwargs["runtime_mode"] = kwargs["mode"]
    return TaiyiConfig(**kwargs)


def _apply_env(cfg: TaiyiConfig) -> TaiyiConfig:
    over = {}
    for f in fields(cfg):
        if f.name in {"config_path", "mode"}:
            continue
        name = "TAIYI_" + f.name.upper()
        value = os.environ.get(name)
        if f.name == "runtime_mode" and not value:
            value = os.environ.get("TAIYI_MODE")
        if not value:
            continue
        if f.name in _LIST_FIELDS:
            value = tuple(item.strip() for item in value.split(","))
        elif isinstance(f.default, bool):
            value = value.strip().lower()
            if value not in {"1", "true", "yes", "on", "0", "false", "no", "off"}:
                raise ValueError(f"{name} must be a boolean")
            value = value in {"1", "true", "yes", "on"}
        elif f.name in {"port", "max_rounds"}:
            try:
                value = int(value)
            except ValueError:
                raise ValueError(f"{name} must be an integer") from None
        over[f.name] = value
    return replace(cfg, **over)


def load_config(path: str | Path | None = None) -> TaiyiConfig:
    data = _parse(Path(path).read_text(encoding="utf-8")) if path else {}
    cfg = _apply_env(_from_mapping(data))
    validate_config(cfg)
    if path:
        cfg.config_path = str(path)
    return cfg


def write_config_text(path: str | Path, text: str, *, overwrite: bool = False) -> None:
    """Publish a complete private config in one step, without exposing a partial write."""
    p = Path(path)
    if not overwrite and p.exists():
        raise FileExistsError(p)
    cfg = _from_mapping(_parse(text))
    _validate_fields(cfg)
    validate_config(_apply_env(cfg))
    p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # mkstemp creates a private file (0600 on POSIX) on the same filesystem.
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".taiyi-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        if overwrite:
            os.replace(tmp, p)
        else:
            os.link(tmp, p)  # atomic create-if-absent, including racing initializers
    finally:
        Path(tmp).unlink(missing_ok=True)


def _managed_key(cfg: TaiyiConfig) -> bool:
    return bool(
        cfg.api_key_env or os.getenv("TAIYI_API_KEY_ENV")
        or os.getenv("TAIYI_API_KEY") or os.getenv("TAIYI_BASE_URL")
    )


def saved_settings(path: str | Path) -> dict:
    """File values for the editable form, separate from the effective runtime."""
    cfg = _from_mapping(_parse(Path(path).read_text(encoding="utf-8")))
    _validate_fields(cfg)
    visible = (
        "provider", "base_url", "model", "quality_model", "balanced_model",
        "efficiency_model", "runtime_mode", "operating_mode", "max_rounds",
    )
    return {
        **{name: getattr(cfg, name) for name in visible},
        "executor": cfg.executor,
        "api_key_set": bool(cfg.api_key),
        "api_key_managed": _managed_key(cfg),
    }


def save_config(path: str | Path, updates: dict) -> None:
    """Serialize gateway edits and preserve unknown YAML fields. Restart to apply."""
    p = Path(path)
    with _SAVE_LOCK:
        if p.is_symlink():
            raise ValueError("edit symlinked configuration outside the web UI")
        data = _parse(p.read_text(encoding="utf-8")) if p.exists() else {}
        original = _from_mapping(data)
        updates = {k: v for k, v in updates.items() if k in WRITABLE_FIELDS}
        if "mode" in updates:
            updates.setdefault("runtime_mode", updates.pop("mode"))
        # Existing clients send a blank password field on every form submission.
        # Omitted or blank keeps the key, explicit JSON null clears it.
        if updates.get("api_key") == "":
            del updates["api_key"]
        data.update(updates)
        if data.get("provider") == "ollama" and not data.get("base_url"):
            data["base_url"] = "http://localhost:11434/v1"
        candidate = _from_mapping(data)
        _validate_fields(candidate)
        changed_url = (candidate.base_url or "").rstrip("/") != (original.base_url or "").rstrip("/")
        if _managed_key(original) and (changed_url or "api_key" in updates):
            raise ValueError("edit base_url and environment-managed API keys outside the web UI")
        if changed_url and original.api_key and "api_key" not in updates:
            raise ValueError("provide a new api_key or explicitly clear it before changing base_url")
        write_config_text(
            p, yaml.safe_dump(data, sort_keys=False, allow_unicode=True), overwrite=True,
        )
