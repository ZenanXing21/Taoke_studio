"""Durable workbench jobs and local worker ownership."""
from contextlib import closing, contextmanager
from dataclasses import dataclass
import json
import logging
import os
import sqlite3
from time import time


ACTIVE = ("queued", "running")


@dataclass(frozen=True)
class Job:
    id: str
    scope: str
    payload: dict
    state: dict


class Queue:
    def __init__(self, folder):
        self.folder = folder
        self.folder.mkdir(parents=True, exist_ok=True)
        self.database = folder / "jobs.sqlite3"
        with closing(self.connect()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS jobs (
                    seq INTEGER PRIMARY KEY,
                    id TEXT NOT NULL UNIQUE,
                    kind TEXT NOT NULL,
                    scope TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    state TEXT NOT NULL,
                    status TEXT NOT NULL,
                    ready_at REAL NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS jobs_by_scope ON jobs(kind, scope, seq);
                CREATE INDEX IF NOT EXISTS jobs_by_ready ON jobs(kind, status, ready_at);
            """)

    def connect(self):
        return sqlite3.connect(self.database)

    @contextmanager
    def transaction(self):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    @staticmethod
    def decode(row):
        if row:
            job, scope, payload, state = row
            return Job(job, scope, json.loads(payload), json.loads(state))

    def get(self, job_id, kind):
        with closing(self.connect()) as db:
            return self.decode(db.execute(
                "SELECT id, scope, payload, state FROM jobs WHERE id = ? AND kind = ?",
                (job_id, kind),
            ).fetchone())

    def latest(self, kind, scope):
        with closing(self.connect()) as db:
            return self.last(db, kind, scope)

    def finished(self, kind, scope, payload):
        with closing(self.connect()) as db:
            return self.decode(db.execute("""
                SELECT id, scope, payload, state FROM jobs
                WHERE kind = ? AND scope = ? AND payload = ? AND status = 'done'
                ORDER BY seq DESC LIMIT 1
            """, (kind, scope, json.dumps(payload))).fetchone())

    def last(self, db, kind, scope):
        return self.decode(db.execute(
            "SELECT id, scope, payload, state FROM jobs WHERE kind = ? AND scope = ? ORDER BY seq DESC LIMIT 1",
            (kind, scope),
        ).fetchone())

    def enqueue(self, job_id, kind, scope, payload, state, *, reuse=(), importing=False):
        with self.transaction() as db:
            existing = self.decode(db.execute(
                "SELECT id, scope, payload, state FROM jobs WHERE id = ? AND kind = ?",
                (job_id, kind),
            ).fetchone())
            if existing:
                if existing.scope != scope or (not importing and existing.payload != payload):
                    raise ValueError("此请求编号已对应其他生成内容")
                return existing
            if reuse or importing:
                existing = self.last(db, kind, scope)
                if existing and (importing or existing.state["status"] in reuse):
                    return existing
            db.execute(
                "INSERT INTO jobs (id, kind, scope, payload, state, status) VALUES (?, ?, ?, ?, ?, ?)",
                (job_id, kind, scope, json.dumps(payload), json.dumps(state), state["status"]),
            )
        return Job(job_id, scope, payload, state)

    @staticmethod
    def write(db, job_id, state, ready_at=0):
        db.execute("UPDATE jobs SET status = ?, state = ?, ready_at = ? WHERE id = ?",
                   (state["status"], json.dumps(state), ready_at, job_id))

    def resume(self, kind, scope):
        with self.transaction() as db:
            job = self.last(db, kind, scope)
            if not job or job.state["status"] != "paused":
                return job
            state = {**job.state, "status": "queued", "polls": 0, "error": ""}
            self.write(db, job.id, state)
            return Job(job.id, job.scope, job.payload, state)

    def update(self, job_id, state, *, delay=0):
        with closing(self.connect()) as db, db:
            self.write(db, job_id, state, time() + delay if delay else 0)

    def claim(self, kind):
        with self.transaction() as db:
            job = self.decode(db.execute("""
                SELECT id, scope, payload, state FROM jobs
                WHERE kind = ? AND status IN ('queued', 'running') AND ready_at <= ?
                ORDER BY ready_at, seq LIMIT 1
            """, (kind, time())).fetchone())
            if job:
                self.write(db, job.id, {**job.state, "status": "running", "error": ""})
            return job

    def pending(self, kind):
        with closing(self.connect()) as db:
            return db.execute("SELECT 1 FROM jobs WHERE kind = ? AND status IN ('queued', 'running') LIMIT 1",
                              (kind,)).fetchone() is not None

    def run_one(self, kind, handle):
        with (self.folder / (kind + ".lock")).open("a+b") as ownership:
            if not claim_worker(ownership):
                return False
            try:
                job = self.claim(kind)
                if not job:
                    return False
                handle(job)
                return True
            finally:
                release_worker(ownership)

    def run(self, kind, handle, stop):
        with (self.folder / (kind + ".lock")).open("a+b") as ownership:
            while not stop.is_set():
                if not claim_worker(ownership):
                    stop.wait(1)
                    continue
                try:
                    self.consume(kind, handle, stop)
                finally:
                    release_worker(ownership)

    def consume(self, kind, handle, stop):
        while not stop.is_set():
            try:
                job = self.claim(kind)
                if job:
                    handle(job)
                else:
                    stop.wait(.45)
            except sqlite3.Error:
                logging.error("Job database unavailable for %s", kind)
                stop.wait(1)


def claim_worker(handle):
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def release_worker(handle):
    if os.name == "nt":
        import msvcrt
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(handle, fcntl.LOCK_UN)
