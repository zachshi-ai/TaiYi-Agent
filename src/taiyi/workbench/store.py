"""Private task snapshots and downloadable results for the single-user desktop."""
from __future__ import annotations

import json
import os
import sqlite3
import stat
import threading
import time
from pathlib import Path

ACTIVE = ("queued", "running")


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def summary(run):
    return {k: v for k, v in run.items() if k not in {"answer", "error", "outputs", "events"}}


class Store:
    """One service owns the store. The body is never included in a list response."""

    def __init__(self, base_dir):
        path = ":memory:"
        self.lock = threading.RLock()
        if base_dir:
            folder = Path(base_dir)
            folder.mkdir(parents=True, mode=0o700, exist_ok=True)
            path = str(folder / "workbench.db")
            fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError("工作台数据库路径不安全")
                os.fchmod(fd, 0o600)
            finally:
                os.close(fd)
        self.db = sqlite3.connect(path, check_same_thread=False, timeout=5)
        self.db.executescript("""
            PRAGMA secure_delete=ON;
            PRAGMA foreign_keys=ON;
            CREATE TABLE IF NOT EXISTS jobs(
                id TEXT PRIMARY KEY, created REAL NOT NULL,
                state TEXT NOT NULL, summary TEXT NOT NULL, body TEXT NOT NULL,
                inputs TEXT NOT NULL, endpoint TEXT);
            CREATE TABLE IF NOT EXISTS artifacts(
                job TEXT REFERENCES jobs(id) ON DELETE CASCADE, name TEXT,
                content TEXT NOT NULL, PRIMARY KEY(job,name));
            CREATE TABLE IF NOT EXISTS settings(
                key TEXT PRIMARY KEY, value TEXT NOT NULL);
        """)
        # An interrupted inference might have incurred cost. Never resubmit it.
        for (body,) in self.db.execute("SELECT body FROM jobs WHERE state IN ('queued','running')").fetchall():
            run = json.loads(body)
            run.update(state="interrupted", error="服务已重启，任务已中断。请确认后手动重新执行。")
            self.save(run)

    def get_setting(self, key, default):
        with self.lock:
            item = self.db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
            return json.loads(item[0]) if item else default

    def set_setting(self, key, value):
        with self.lock, self.db:
            self.db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (key, encode(value)))

    def insert(self, run, inputs, endpoint):
        with self.lock, self.db:
            self.db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?)",
                            (run["id"], run["created_at"], run["state"], encode(summary(run)),
                             encode(run), encode(inputs), endpoint))

    def save(self, run, outputs=None):
        run["updated_at"] = time.time()
        with self.lock, self.db:
            if outputs:
                self.db.executemany("INSERT INTO artifacts VALUES (?,?,?)",
                                    [(run["id"], name, content) for name, content in outputs.items()])
            changed = self.db.execute(
                "UPDATE jobs SET state=?, summary=?, body=? WHERE id=? AND state IN ('queued','running')",
                (run["state"], encode(summary(run)), encode(run), run["id"]),
            )
            if changed.rowcount != 1:
                raise RuntimeError("任务已结束")

    def list(self):
        with self.lock:
            return [json.loads(row[0]) for row in self.db.execute(
                "SELECT summary FROM jobs ORDER BY created DESC LIMIT 200")]

    def get(self, job):
        with self.lock:
            row = self.db.execute("SELECT body FROM jobs WHERE id=?", (job,)).fetchone()
            if not row:
                raise KeyError(job)
            return json.loads(row[0])

    def context(self, parent_id, endpoint):
        files, history = {}, []
        with self.lock:
            for turn in range(6):
                if not parent_id:
                    break
                row = self.db.execute("SELECT body, inputs, endpoint FROM jobs WHERE id=?", (parent_id,)).fetchone()
                if not row:
                    if not turn:
                        raise ValueError("找不到原任务，请新建任务")
                    break
                run = json.loads(row[0])
                if not turn:
                    if run["state"] in ACTIVE:
                        raise ValueError("请等待当前任务结束，再继续提问")
                    files = json.loads(row[1])
                if endpoint and row[2] and endpoint != row[2]:
                    raise ValueError("模型地址已变更，请新建任务后重新选择文件")
                if run["state"] == "completed":
                    history[:0] = [{"role": "user", "content": run["prompt"]},
                                   {"role": "assistant", "content": run["answer"]}]
                parent_id = run["parent_id"]
        return files, history

    def forget(self, job):
        with self.lock, self.db:
            if self.get(job)["state"] in ACTIVE:
                raise ValueError("执行中的任务请先取消")
            self.db.execute("DELETE FROM jobs WHERE id=?", (job,))

    def artifact(self, job, name):
        with self.lock:
            row = self.db.execute("SELECT content FROM artifacts WHERE job=? AND name=?", (job, name)).fetchone()
            if not row:
                raise KeyError(job)
            return {"name": name, "content": row[0]}
