"""Taiyi CLI — the first channel.

    taiyi run "commit my changes" [--scenario dev.git] [--base-dir ./state]
    taiyi serve [--host 127.0.0.1] [--port 8080] [--token SECRET ...]
"""
from __future__ import annotations

import argparse
import getpass
import ipaddress
import json
import os
import signal
import sys
import threading
from dataclasses import asdict
from pathlib import Path

from taiyi import __version__
from taiyi.config import TaiyiConfig, load_config, validate_config, write_config_text
from taiyi.gateway import AuthPolicy, GatewayApp, build_gateway_from_config
from taiyi.gateway.server import make_server


def _settings(args) -> TaiyiConfig:
    """Explicit flags take precedence over environment, then file and defaults."""
    cfg = load_config(getattr(args, "config", None))
    for field in ("host", "port", "base_dir", "static_dir", "operating_mode"):
        value = getattr(args, field, None)
        if value is not None:
            setattr(cfg, field, value)
    if getattr(args, "token", None):
        cfg.auth_tokens = tuple(args.token)
    validate_config(cfg)
    return cfg


def _gateway(args):
    return build_gateway_from_config(_settings(args))


def _run(args) -> int:
    gw = _gateway(args)
    ctx = gw.submit(
        args.prompt,
        scenario=args.scenario,
        operating_mode=args.operating_mode,
    )
    print(f"state:    {ctx.state.value}")
    print(f"scenario: {ctx.scenario}")
    print(f"mode:     {ctx.operating_mode}")
    if ctx.plan and ctx.plan.skill_name:
        print(f"skill:    {ctx.plan.skill_name}")
    executed = [s.step.tool for s in ctx.executed_steps]
    if executed:
        print(f"steps:    {' -> '.join(executed)}")
    if ctx.approval_id:
        print(f"approval: {ctx.approval_id}")
    if ctx.final_output:
        print("---")
        print(ctx.final_output)
    return 0 if ctx.state.value in ("COMPLETED", "SIMULATED", "NEEDS_REVIEW") else 1


def bundled_ui() -> Path:
    """Resolve packaged assets first. Editable installs use the Vite output."""
    package = Path(__file__).resolve().parent
    dist = package / "_web"
    if package.parent.name == "src" and not dist.is_dir():
        dist = package.parents[1] / "web" / "dist"
    if not (dist / "index.html").is_file():
        raise FileNotFoundError("Missing Taiyi web UI. Reinstall Taiyi or specify --static-dir.")
    return dist


def _home() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Taiyi"
    return Path.home() / ".taiyi"


def _local_config(args, *, create: bool) -> TaiyiConfig:
    home = _home()
    path = home / "taiyi.yaml"
    if create and not path.exists():
        try:
            write_config_text(path, default_config_text(str(home)))
        except FileExistsError:  # another first launch just published it
            pass
    if path.exists():
        args.config = str(path)
    cfg = _settings(args)
    cfg.base_dir = str(home / Path(cfg.base_dir or ".").expanduser())
    for name in ("sandbox_dir", "static_dir"):
        value = getattr(cfg, name)
        if value:
            setattr(cfg, name, str(home / Path(value).expanduser()))
    for name in ("rules_dirs", "scenarios_dirs", "skills_dirs"):
        setattr(cfg, name, tuple(str(home / Path(p).expanduser()) for p in getattr(cfg, name)))
    if cfg.host not in ("127.0.0.1", "localhost"):
        raise ValueError("taiyi start is local only. Use 127.0.0.1 or run taiyi serve with authentication.")
    cfg.host = "127.0.0.1"
    return cfg


def _check_listener(cfg: TaiyiConfig) -> None:
    if cfg.host == "localhost":
        cfg.host = "127.0.0.1"
    try:
        local = ipaddress.IPv4Address(cfg.host).is_loopback
    except ipaddress.AddressValueError:
        local = False
    if not local and not cfg.auth_tokens:
        raise ValueError("Non-loopback listeners require TAIYI_AUTH_TOKENS or --token.")


def _web_root(cfg: TaiyiConfig) -> Path:
    root = Path(cfg.static_dir) if cfg.static_dir else bundled_ui()
    if not (root / "index.html").is_file():
        raise ValueError("static_dir must contain index.html")
    return root


def _serve(args) -> int:
    desktop = args.cmd == "start"
    cfg = _local_config(args, create=True) if desktop else _settings(args)
    _check_listener(cfg)
    static_dir = _web_root(cfg)
    app = GatewayApp(build_gateway_from_config(cfg), auth=AuthPolicy(cfg.auth_tokens))
    app.config_path = cfg.config_path
    with make_server(app, host=cfg.host, port=cfg.port, static_dir=static_dir) as server:
        url = f"http://{cfg.host}:{server.server_port}/"
        print(f"taiyi gateway listening on {url}  (auth {'on' if app.auth.enabled else 'off'}, "
              f"provider {cfg.provider}, executor {cfg.executor})", flush=True)
        if cfg.config_path:
            print(f"config: {cfg.config_path}", flush=True)
        if desktop and not args.no_browser:
            import webbrowser

            threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()
        previous = signal.signal(signal.SIGTERM, signal.default_int_handler)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("shutting down")
        finally:
            signal.signal(signal.SIGTERM, previous)
    return 0


def _doctor(args) -> int:
    """Check a local install without executing tasks, loading plugins or calling a model."""
    import re
    import sqlite3
    from importlib.util import find_spec

    from taiyi.core.audit import AuditLog
    from taiyi.skills import SkillRegistry

    cfg = _settings(args) if args.config else _local_config(args, create=False)
    _check_listener(cfg)
    print(f"Taiyi {__version__} / Python {sys.version.split()[0]}")
    print(f"config: {cfg.config_path or 'first launch defaults'}")
    print(f"provider: {cfg.provider} / executor: {cfg.executor} / mode: {cfg.operating_mode}")
    print(f"auth: {'on' if cfg.auth_tokens else 'off'} / port: {cfg.port}")
    ui = _web_root(cfg)
    assets = re.findall(r'(?:src|href)="(/assets/[^"]+)"', (ui / "index.html").read_text("utf-8"))
    if (not cfg.static_dir and not assets) or any(not (ui / a[1:]).is_file() for a in assets):
        raise ValueError("Missing UI assets. Reinstall Taiyi.")
    if cfg.provider != "offline" and find_spec("httpx") is None:
        raise ValueError("Live provider needs httpx. Install Taiyi with the [live] extra.")
    if cfg.provider != "offline" and cfg.api_key_env and not os.getenv(cfg.api_key_env):
        raise ValueError("The configured api_key_env variable is missing or empty.")
    db = sqlite3.connect(":memory:")
    try:
        db.execute("CREATE VIRTUAL TABLE probe USING fts5(body)")
    finally:
        db.close()
    if cfg.base_dir:
        base = Path(cfg.base_dir)
        parent = next(p for p in (base, *base.absolute().parents) if p.exists())
        if not parent.is_dir() or not os.access(parent, os.W_OK | os.X_OK):
            raise ValueError("State directory is not writable.")
        if not AuditLog(base / "audit.jsonl").verify()[0]:
            raise ValueError("Audit chain verification failed.")
        print(f"data: {base}")
    registry = SkillRegistry.load_dir()
    registry.verify_release_candidates()
    skills = registry.all()
    if not skills or not all(skill.production_eligible for skill in skills):
        raise ValueError("Built-in skill verification failed. Run taiyi verify-skills for details.")
    print(f"PASS: local checks, web assets, SQLite FTS5 and {len(skills)} built-in skills (mock)")
    return 0


def _mcp(args) -> int:
    from taiyi.mcp import MCPServer

    MCPServer(_gateway(args)).serve_stdio()
    return 0


def _review(args) -> int:
    """OODA Act gate: list / approve / reject auto-suggested rules & skills."""
    gw = _gateway(args)
    if gw.iteration is None:
        print("iteration engine not configured")
        return 1

    if args.action == "list":
        pending = gw.iteration.list_pending()
        if not pending:
            print("no pending suggestions")
            return 0
        for p in pending:
            s = p.summary()
            print(f"[{p.id}] {p.kind:6} {s.get('rule_id') or s.get('name')}")
            if p.kind == "rule":
                print(f"      scenario={s.get('scenario')} tool={s.get('tool')} "
                      f"occurrences={s.get('occurrences')}")
                print(f"      {s.get('rationale')}")
            else:
                print(f"      scenario={s.get('scenario')} tools={s.get('tools')} "
                      f"occurrences={s.get('occurrences')}")
        return 0

    # approve / reject <id>
    try:
        if args.action == "approve":
            path = gw.resolve_review(args.id, approve=True)
            print(f"approved #{args.id} → written to {path}")
            print("(restart taiyi for governance/skills to load the new rule/skill)")
        else:
            gw.resolve_review(args.id, approve=False)
            print(f"rejected #{args.id}")
    except KeyError:
        print(f"unknown suggestion: #{args.id}")
        return 1
    except RuntimeError as e:
        print(f"cannot approve: {e}")
        return 1
    return 0


def _verify_skills(args) -> int:
    """Execute Skill quality-gate cases and optionally write fresh release locks."""
    from taiyi.skills import DEFAULT_SKILLS_DIR, SkillRegistry
    from taiyi.skills.verification import SkillGateRunner

    registry = SkillRegistry.load_dir(args.skills_dir or DEFAULT_SKILLS_DIR)
    selected = registry.all()
    if args.skill:
        wanted = set(args.skill)
        selected = [s for s in selected if s.name in wanted]
        missing = sorted(wanted - {s.name for s in selected})
        if missing:
            print(f"unknown skill(s): {', '.join(missing)}", file=sys.stderr)
            return 2
    if not selected:
        print("no skills found", file=sys.stderr)
        return 2

    runner = SkillGateRunner()
    reports = [runner.run(skill) for skill in selected]
    if args.write_lock:
        for skill, report in zip(selected, reports):
            if report.passes and skill.path is not None:
                report.write_lock(skill.path)

    if args.json:
        print(json.dumps(
            {"outcome": "PASS" if all(r.passes for r in reports) else "FAIL",
             "reports": [r.to_dict() for r in reports]},
            ensure_ascii=False,
            indent=2,
        ))
    else:
        for report in reports:
            mark = "PASS" if report.passes else "FAIL"
            print(f"[{mark}] {report.skill} ({report.environment})")
            for case in report.results:
                print(f"  {case.outcome:4} {case.case_id}: {case.detail}")
        if args.write_lock:
            print("release locks updated for passing skills")
    return 0 if all(r.passes for r in reports) else 1


def _prompt(question: str, default: str = "", *, choices=None) -> str:
    """Ask on stdin with a default shown in brackets. Empty input keeps default."""
    hint = f" [{default}]" if default else ""
    while True:
        raw = input(f"{question}{hint}: ").strip()
        val = raw or default
        if choices and val not in choices:
            print(f"  choose one of: {', '.join(choices)}")
            continue
        return val


def _render_config(cfg: dict) -> str:
    """Render a commented taiyi.yaml from the collected answers."""
    def y(v):
        # JSON scalars and arrays are valid YAML, including quotes, # and :.
        return json.dumps(v, ensure_ascii=False)

    return f"""\
# Taiyi / The One — generated by `taiyi init`. Edit freely.
# Every value can also be set via TAIYI_* env vars (env overrides the file).
# Run with:  taiyi serve --config taiyi.yaml

base_dir: {y(cfg['base_dir'])}          # persistence root: audit log, SQLite memory, markdown
host: {cfg['host']}
port: {cfg['port']}

# Bearer auth. Empty list = open (local use). Add tokens to require auth.
auth_tokens: {y(cfg['auth_tokens'])}

# Execution backend:  mock (side-effect-free) | sandbox (real, governed + isolated)
executor: {cfg['executor']}
sandbox_dir: {y(cfg['sandbox_dir'])}
sandbox_backend: {cfg['sandbox_backend']}   # local | sandbox_exec (macOS deny-all)
external_git_validation: {str(cfg['external_git_validation']).lower()}  # read-only Git authority
external_git_remote_validation: {str(cfg['external_git_remote_validation']).lower()}  # opt-in remote ref authority
external_github_validation: {str(cfg['external_github_validation']).lower()}  # opt-in GitHub platform authority
github_expected_login: {y(cfg['github_expected_login'])}

# null uses the operating-mode profile (quality=3, balanced=2, efficiency=1).
max_rounds: {y(cfg['max_rounds'])}
runtime_mode: {cfg['runtime_mode']}        # agent (ReAct) | workflow (plan-once)
operating_mode: {cfg['operating_mode']}   # quality | balanced | efficiency

# LLM provider. offline = deterministic, zero tokens/network. For a real model,
# set provider + base_url + model (+ api_key). Requires:  pip install "taiyi[live] @ ..."
provider: {cfg['provider']}
base_url: {y(cfg['base_url'])}
model: {y(cfg['model'])}
# Optional per-mode models on the same endpoint. null falls back to model.
quality_model: {y(cfg['quality_model'])}
balanced_model: {y(cfg['balanced_model'])}
efficiency_model: {y(cfg['efficiency_model'])}
api_key: {y(cfg['api_key'])}
api_key_env: {y(cfg['api_key_env'])}

# Custom rules/scenarios/skills, merged with the built-ins (same id/name overrides).
rules_dirs: []
scenarios_dirs: []
skills_dirs: []

log_level: {cfg['log_level']}
"""


def _defaults(base_dir: str) -> dict:
    return asdict(TaiyiConfig(base_dir=base_dir, sandbox_dir=str(Path(base_dir) / "sandbox")))


def default_config_text(base_dir: str = "./state") -> str:
    return _render_config(_defaults(base_dir))


def _init(args) -> int:
    """Interactively generate a taiyi.yaml (or write defaults non-interactively)."""
    out = Path(args.output)
    if out.exists() and not args.force:
        print(f"{out} already exists — pass --force to overwrite.")
        return 1

    cfg = _defaults("./state")
    interactive = not args.yes and sys.stdin.isatty()
    if interactive:
        print("Taiyi setup — press Enter to accept the default in [brackets].\n")
        provider = _prompt("LLM provider (offline/ollama/openai_compat)", "offline",
                           choices=["offline", "ollama", "openai_compat"])
        cfg["provider"] = provider
        if provider == "ollama":
            cfg["base_url"] = _prompt("Ollama base_url", "http://localhost:11434/v1")
            cfg["model"] = _prompt("model (as you `ollama pull`ed)", "qwen2.5:7b")
        elif provider == "openai_compat":
            cfg["base_url"] = _prompt("base_url", "https://api.deepseek.com/v1")
            cfg["model"] = _prompt("model", "deepseek-chat")
            key = getpass.getpass("api_key (blank to skip / set later): ").strip()
            cfg["api_key"] = key or None
        cfg["executor"] = _prompt("executor (mock/sandbox)", "mock",
                                  choices=["mock", "sandbox"])
        cfg["operating_mode"] = _prompt(
            "default operating mode (quality/balanced/efficiency)", "balanced",
            choices=["quality", "balanced", "efficiency"],
        )
        if cfg["executor"] == "sandbox" and sys.platform == "darwin":
            cfg["sandbox_backend"] = _prompt(
                "sandbox_backend (local/sandbox_exec)", "sandbox_exec",
                choices=["local", "sandbox_exec"])
        token = getpass.getpass("bearer token (blank = local access): ").strip()
        if token:
            cfg["auth_tokens"] = [token]
        print()

    write_config_text(out, _render_config(cfg), overwrite=args.force)
    print(f"wrote {out}")
    if cfg["provider"] != "offline":
        print("live model configured — make sure httpx is installed:")
        print('  pip install "taiyi[live] @ git+https://github.com/zachshi-ai/TaiYi-Agent.git"')
    print(f"start it:  taiyi serve --config {out}")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="taiyi", description="Taiyi / The One — Agent OS")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="cmd", required=True)

    run = sub.add_parser("run", help="run a single task")
    run.add_argument("prompt")
    run.add_argument("--scenario", default=None)
    run.add_argument(
        "--operating-mode",
        choices=["quality", "balanced", "efficiency"],
        default=None,
        help="per-task execution strategy (default: config or balanced)",
    )
    run.add_argument("--base-dir", default=None)
    run.add_argument("--config", default=None, help="path to taiyi.yaml")
    run.set_defaults(func=_run)

    start = sub.add_parser("start", help="initialize a local profile, serve Taiyi and open the browser")
    start.add_argument("--no-browser", action="store_true", help="print the URL without opening it")
    start.add_argument("--port", type=int, help="override the local port (0 picks a free port)")
    start.set_defaults(func=_serve)

    doctor = sub.add_parser("doctor", help="check the local profile or an explicit deployment config")
    doctor.add_argument("--config", help="check this YAML file instead of the local profile")
    doctor.set_defaults(func=_doctor)

    serve = sub.add_parser("serve", help="start the HTTP gateway")
    serve.add_argument("--host", default=None, help="bind host (default: config or 127.0.0.1)")
    serve.add_argument("--port", type=int, default=None, help="bind port (default: config or 8080)")
    serve.add_argument("--token", action="append", help="valid bearer token (repeatable)")
    serve.add_argument("--base-dir", default=None)
    serve.add_argument(
        "--operating-mode",
        choices=["quality", "balanced", "efficiency"],
        default=None,
        help="override the default execution strategy",
    )
    serve.add_argument("--config", default=None, help="path to taiyi.yaml")
    serve.add_argument("--static-dir", default=None, help="directory of built web assets (default: web/dist)")
    serve.set_defaults(func=_serve)

    mcp = sub.add_parser("mcp", help="run the MCP server over stdio")
    mcp.add_argument("--base-dir", default=None)
    mcp.add_argument("--config", default=None, help="path to taiyi.yaml")
    mcp.set_defaults(func=_mcp)

    review = sub.add_parser("review", help="review OODA-suggested rules & skills")
    review.add_argument("action", choices=["list", "approve", "reject"])
    review.add_argument("id", nargs="?", type=int, help="suggestion id (for approve/reject)")
    review.add_argument("--base-dir", default=None)
    review.add_argument("--config", default=None, help="path to taiyi.yaml")
    review.set_defaults(func=_review)

    verify = sub.add_parser(
        "verify-skills",
        help="run executable Skill quality gates in the side-effect-free harness",
    )
    verify.add_argument("--skills-dir", default=None, help="Skill catalog directory")
    verify.add_argument("--skill", action="append", help="verify only this Skill (repeatable)")
    verify.add_argument(
        "--write-lock",
        action="store_true",
        help="write quality_gate.lock.json only for passing Skills",
    )
    verify.add_argument("--json", action="store_true", help="emit a machine-readable report")
    verify.set_defaults(func=_verify_skills)

    init = sub.add_parser("init", help="interactively generate a taiyi.yaml")
    init.add_argument("-o", "--output", default="taiyi.yaml", help="path to write (default: taiyi.yaml)")
    init.add_argument("--force", action="store_true", help="overwrite an existing file")
    init.add_argument("--yes", "-y", action="store_true", help="non-interactive: write defaults")
    init.set_defaults(func=_init)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (ValueError, OSError) as exc:
        print(f"taiyi: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
