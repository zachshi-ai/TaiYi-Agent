"""Check a fresh Mac app install and relaunches without opening a browser.

Run with the system's Python 3. No repository imports or dependencies are needed
for the default (packaged app) test. --source exercises the same flow on Linux.
"""
from __future__ import annotations

import argparse
import base64
import importlib.util
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


@contextmanager
def running(command, home):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = {k: v for k, v in os.environ.items() if not k.startswith(("TAIYI_", "PYTHON"))}
    env.update(HOME=str(home), TAIYI_NO_BROWSER="1", TAIYI_PORT=str(port))
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def request(path, method="GET", body=None):
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}{path}", method=method,
            data=None if body is None else json.dumps(body).encode(),
            headers={"Content-Type": "application/json"},
        )
        with client.open(req, timeout=5) as res:
            payload = res.read()
            if res.headers.get_content_type() == "application/json":
                return json.loads(payload)
            return payload.decode("utf-8")

    proc = subprocess.Popen(command, cwd=home, env=env)
    try:
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(f"Taiyi exited during startup with status {proc.returncode}")
            try:
                if request("/healthz")["status"] == "ok":
                    break
            except OSError:
                pass
            time.sleep(0.1)
        else:
            raise TimeoutError("Taiyi failed to become healthy within 45s")
        yield request
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                raise
    if proc.returncode != 0:
        raise RuntimeError(f"Taiyi exited with status {proc.returncode}")


def sample_pdf() -> bytes:
    """A single-page PDF built with stdlib so only the app can provide the reader."""
    stream = b"BT /F1 12 Tf 20 100 Td (Review the budget on Friday) Tj ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] /Contents 5 0 R "
        b"/Resources << /Font << /F1 4 0 R >> >> >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
    ]
    pdf = b"%PDF-1.4\n"
    offsets = []
    for number, obj in enumerate(objects, 1):
        offsets.append(len(pdf))
        pdf += b"%d 0 obj\n%s\nendobj\n" % (number, obj)
    xref = len(pdf)
    pdf += b"xref\n0 6\n0000000000 65535 f \n"
    for offset in offsets:
        pdf += b"%010d 00000 n \n" % offset
    return pdf + b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % xref


def check_document(request, use_pdf: bool):
    data = sample_pdf() if use_pdf else b"Review the budget on Friday"
    filename = "财务例会.pdf" if use_pdf else "财务例会.txt"
    runs = "/v1/workbench/runs"
    task = request(runs, "POST", {
        "mode": "local", "workflow": "outline", "prompt": "生成文档提纲",
        "files": [{"name": filename, "data": base64.b64encode(data).decode("ascii")}],
    })
    path = runs + "/" + task["id"]
    deadline = time.monotonic() + 15
    while task["state"] in ("queued", "running") and time.monotonic() < deadline:
        time.sleep(0.05)
        task = request(path)
    assert task["state"] == "completed", (task["state"], task["error"])
    assert {"outline", "save_artifact"} <= {e.get("tool") for e in task["events"]}
    output, = task["outputs"]
    artifact = request(path + "/artifact", "POST", {"name": output["name"]})
    assert artifact["name"] == "文档提纲.md"
    assert filename in artifact["content"] and "Review the budget on Friday" in artifact["content"]
    assert len(artifact["content"].encode()) == output["size"]
    print(f"PASS: real document import ({filename}), outline and download")
    return path, artifact


def smoke(command, home: Path, *, use_pdf: bool = True) -> None:
    support = home / "Library" / "Application Support" / "Taiyi"
    path = support / "taiyi.yaml"
    with running(command, home) as request:
        cfg = request("/v1/config")
        assert Path(cfg["config_path"]) == path and Path(cfg["base_dir"]) == support
        assert path.is_file() and not path.stat().st_mode & 0o077
        assert cfg["provider"] == "offline" and cfg["operating_mode"] == "balanced"
        html = request("/")
        assert '<div id="root">' in html
        assets = re.findall(r'(?:src|href)="(/assets/[^"]+)"', html)
        assert any(name.endswith(".js") for name in assets)
        assert any(name.endswith(".css") for name in assets)
        for name in assets:
            data = request(name)
            assert data.strip() and data != html, f"Missing asset {name}"
        skills = request("/v1/skills")["skills"]
        assert any(s["name"] == "git_safe_commit" and s["runtime_eligible"] for s in skills)
        run_path, artifact = check_document(request, use_pdf)
        task = request("/v1/tasks", "POST", {"prompt": "commit my changes"})
        assert task["state"] == "SIMULATED" and task["execution_environment"] == "mock"
        held = request("/v1/tasks", "POST", {"prompt": "帮我生成上周周报", "scenario": "ops.report"})
        assert held["state"] == "NEEDS_REVIEW" and held["approval_id"]
        pending = request("/v1/approvals")["pending"]
        assert [p["approval_id"] for p in pending] == [held["approval_id"]]
        saved = request("/v1/config", "PUT", {"operating_mode": "efficiency"})
        assert saved["restart_required"]

    assert (support / "taiyi.db").is_file() and (support / "iteration.db").is_file()
    with running(command, home) as request:
        assert request("/v1/config")["operating_mode"] == "efficiency"
        assert request("/v1/report")["tasks"] >= 1
        assert request(run_path + "/artifact", "POST", {"name": artifact["name"]}) == artifact
        assert request("/v1/approvals")["pending"] == [dict(pending[0], recovered=True)]
        resumed = request("/v1/approvals/resolve", "POST", {
            "approval_id": held["approval_id"], "decision": "approve",
        })
        assert resumed["task_id"] == held["task_id"] and resumed["state"] == "SIMULATED"
        assert request("/v1/approvals")["pending"] == []
    with running(command, home) as request:
        assert request("/v1/approvals")["pending"] == []
    print("PASS: fresh launch, UI, Skill, simulated task, saved settings, approval recovery and exit")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--app", type=Path, default=ROOT / "dist" / "Taiyi.app")
    group.add_argument("--source", action="store_true")
    args = parser.parse_args()
    if args.source:
        command = [sys.executable, str(Path(__file__).with_name("taiyi_launcher.py").resolve())]
    else:
        command = [str(args.app.resolve() / "Contents" / "MacOS" / "Taiyi")]
    with tempfile.TemporaryDirectory(prefix="taiyi install ") as directory:
        # The DMG always includes PDF support. A source-only checkout may omit it.
        use_pdf = not args.source or importlib.util.find_spec("pypdf") is not None
        smoke(command, Path(directory).resolve(), use_pdf=use_pdf)
