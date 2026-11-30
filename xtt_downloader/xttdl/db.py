"""SQLite storage: tasks, posts, media, authors, logs.

* WAL mode + one connection per thread, so the GUI thread, the collectors and
  the download workers can all use it at the same time.
* Every collected post is committed immediately: a crash or a failing later
  page never loses posts already collected.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

from .models import DlStatus, MediaRec, Platform, PostRec, TaskStatus

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS tasks (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at    REAL NOT NULL,
    updated_at    REAL NOT NULL,
    input_url     TEXT NOT NULL,
    platform      TEXT NOT NULL,
    kind          TEXT NOT NULL,              -- post | profile
    target_url    TEXT NOT NULL,
    handle        TEXT,
    post_id       TEXT,
    mode          TEXT NOT NULL,              -- all | video | image
    limit_n       INTEGER,                    -- NULL = unlimited
    incremental   INTEGER NOT NULL DEFAULT 0,
    status        TEXT NOT NULL,
    cursor        TEXT,                       -- adapter resume cursor (JSON)
    collected     INTEGER NOT NULL DEFAULT 0, -- posts accepted by this task
    pages         INTEGER NOT NULL DEFAULT 0,
    exhausted     INTEGER NOT NULL DEFAULT 0, -- source reported "no more"
    error         TEXT
);

CREATE TABLE IF NOT EXISTS authors (
    platform   TEXT NOT NULL,
    author_id  TEXT NOT NULL,
    handle     TEXT,
    name       TEXT,
    folder     TEXT,                          -- fixed on first sight, keeps paths stable
    PRIMARY KEY (platform, author_id)
);

CREATE TABLE IF NOT EXISTS posts (
    platform     TEXT NOT NULL,
    post_id      TEXT NOT NULL,
    author_id    TEXT NOT NULL,
    author_handle TEXT,
    author_name  TEXT,
    created_ts   INTEGER,
    caption      TEXT,
    post_url     TEXT,
    cover_url    TEXT,
    kind         TEXT,
    image_count  INTEGER,
    duration     REAL,
    resolved     INTEGER NOT NULL DEFAULT 0,  -- media list known
    dl_status    TEXT NOT NULL DEFAULT 'none',
    dl_error     TEXT,
    dl_mode      TEXT NOT NULL DEFAULT 'all',
    raw          TEXT,
    first_seen   REAL,
    last_seen    REAL,
    PRIMARY KEY (platform, post_id)
);
CREATE INDEX IF NOT EXISTS posts_author ON posts(platform, author_id, created_ts);
CREATE INDEX IF NOT EXISTS posts_dl ON posts(dl_status);

CREATE TABLE IF NOT EXISTS task_posts (
    task_id   INTEGER NOT NULL,
    platform  TEXT NOT NULL,
    post_id   TEXT NOT NULL,
    seq       INTEGER NOT NULL,
    PRIMARY KEY (task_id, platform, post_id)
);
CREATE INDEX IF NOT EXISTS task_posts_seq ON task_posts(task_id, seq);

CREATE TABLE IF NOT EXISTS media (
    platform   TEXT NOT NULL,
    post_id    TEXT NOT NULL,
    idx        INTEGER NOT NULL,
    type       TEXT NOT NULL,
    url        TEXT,
    width      INTEGER,
    height     INTEGER,
    duration   REAL,
    ext        TEXT,
    selected   INTEGER NOT NULL DEFAULT 1,
    status     TEXT NOT NULL DEFAULT 'none',
    file_path  TEXT,
    bytes      INTEGER,
    sha256     TEXT,
    error      TEXT,
    attempts   INTEGER NOT NULL DEFAULT 0,
    updated_at REAL,
    PRIMARY KEY (platform, post_id, idx)
);
CREATE INDEX IF NOT EXISTS media_sha ON media(sha256);

CREATE TABLE IF NOT EXISTS logs (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      REAL NOT NULL,
    level   TEXT NOT NULL,
    source  TEXT,
    message TEXT NOT NULL
);
"""


class DB:
    def __init__(self, path: str | Path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._write_lock = threading.RLock()
        c = self.conn
        c.executescript(SCHEMA)
        c.execute("INSERT OR IGNORE INTO meta VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
        c.commit()

    # ------------------------------------------------------------ plumbing
    @property
    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            c = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA synchronous=NORMAL")
            c.execute("PRAGMA foreign_keys=ON")
            c.execute("PRAGMA busy_timeout=30000")
            self._local.conn = c
        return c

    def tx(self):
        """`with db.tx() as c:` — serialised write transaction."""
        db = self

        class _Tx:
            def __enter__(self_):
                db._write_lock.acquire()
                return db.conn

            def __exit__(self_, et, ev, tb):
                try:
                    if et is None:
                        db.conn.commit()
                    else:
                        db.conn.rollback()
                finally:
                    db._write_lock.release()
                return False
        return _Tx()

    def q(self, sql, args=()):
        return self.conn.execute(sql, args).fetchall()

    def q1(self, sql, args=()):
        return self.conn.execute(sql, args).fetchone()

    def close(self):
        c = getattr(self._local, "conn", None)
        if c is not None:
            c.close()
            self._local.conn = None

    # ------------------------------------------------------------ logs
    def log(self, level: str, source: str, message: str):
        with self.tx() as c:
            c.execute("INSERT INTO logs(ts, level, source, message) VALUES (?,?,?,?)",
                      (time.time(), level, source, message))

    # ------------------------------------------------------------ tasks
    def create_task(self, *, input_url, target, mode, limit_n, incremental=False) -> int:
        now = time.time()
        with self.tx() as c:
            cur = c.execute(
                "INSERT INTO tasks(created_at, updated_at, input_url, platform, kind, target_url,"
                " handle, post_id, mode, limit_n, incremental, status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (now, now, input_url, target.platform.value, target.kind, target.url,
                 target.handle, target.post_id, mode.value, limit_n, int(incremental),
                 TaskStatus.PENDING.value))
            return cur.lastrowid

    def task(self, task_id) -> sqlite3.Row | None:
        return self.q1("SELECT * FROM tasks WHERE id=?", (task_id,))

    def update_task(self, task_id, **fields):
        if "cursor" in fields and not isinstance(fields["cursor"], (str, type(None))):
            fields["cursor"] = json.dumps(fields["cursor"])
        for k, v in list(fields.items()):
            if hasattr(v, "value"):
                fields[k] = v.value
        fields["updated_at"] = time.time()
        cols = ", ".join(f"{k}=?" for k in fields)
        with self.tx() as c:
            c.execute(f"UPDATE tasks SET {cols} WHERE id=?", (*fields.values(), task_id))

    def tasks(self, limit=500):
        return self.q("SELECT * FROM tasks ORDER BY id DESC LIMIT ?", (limit,))

    # ------------------------------------------------------------ posts
    def known_post(self, platform: Platform, post_id: str) -> bool:
        return self.q1("SELECT 1 FROM posts WHERE platform=? AND post_id=?",
                       (platform.value, post_id)) is not None

    def author_folder(self, platform: Platform, author_id: str, handle: str, name: str) -> str:
        from .paths import author_folder_name
        row = self.q1("SELECT folder FROM authors WHERE platform=? AND author_id=?",
                      (platform.value, author_id))
        if row and row["folder"]:
            return row["folder"]
        folder = author_folder_name(name, handle)
        with self.tx() as c:
            c.execute("INSERT OR REPLACE INTO authors(platform, author_id, handle, name, folder)"
                      " VALUES (?,?,?,?,?)", (platform.value, author_id, handle, name, folder))
        return folder

    def save_post(self, p: PostRec, task_id: int | None = None) -> tuple[bool, int | None]:
        """Upsert a post (and its media when known), link it to the task.

        Returns (is_new_post, task_seq).  Commits immediately."""
        now = time.time()
        with self.tx() as c:
            old = c.execute("SELECT resolved FROM posts WHERE platform=? AND post_id=?",
                            (p.platform.value, p.post_id)).fetchone()
            resolved = int(p.media is not None)
            if old is None:
                c.execute(
                    "INSERT INTO posts(platform, post_id, author_id, author_handle, author_name,"
                    " created_ts, caption, post_url, cover_url, kind, image_count, duration,"
                    " resolved, raw, first_seen, last_seen) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (p.platform.value, p.post_id, p.author_id, p.author_handle, p.author_name,
                     p.created_ts, p.caption, p.post_url, p.cover_url, p.kind, p.image_count,
                     p.duration, resolved, json.dumps(p.raw, default=str), now, now))
            else:
                # refresh metadata; never downgrade a resolved post to unresolved
                c.execute(
                    "UPDATE posts SET author_handle=?, author_name=?, caption=?, cover_url=?,"
                    " kind=CASE WHEN ?='unknown' THEN kind ELSE ? END,"
                    " image_count=COALESCE(?, image_count), duration=COALESCE(?, duration),"
                    " resolved=MAX(resolved, ?), last_seen=? WHERE platform=? AND post_id=?",
                    (p.author_handle, p.author_name, p.caption, p.cover_url, p.kind, p.kind,
                     p.image_count, p.duration, resolved, now, p.platform.value, p.post_id))
            if p.media is not None:
                self._save_media(c, p)
            seq = None
            if task_id is not None:
                exists = c.execute("SELECT seq FROM task_posts WHERE task_id=? AND platform=? AND post_id=?",
                                   (task_id, p.platform.value, p.post_id)).fetchone()
                if exists is None:
                    seq = c.execute("SELECT COALESCE(MAX(seq),0)+1 FROM task_posts WHERE task_id=?",
                                    (task_id,)).fetchone()[0]
                    c.execute("INSERT INTO task_posts VALUES (?,?,?,?)",
                              (task_id, p.platform.value, p.post_id, seq))
            return old is None, seq

    def _save_media(self, c, p: PostRec):
        for m in p.media:
            row = c.execute("SELECT status FROM media WHERE platform=? AND post_id=? AND idx=?",
                            (p.platform.value, p.post_id, m.idx)).fetchone()
            if row is None:
                c.execute("INSERT INTO media(platform, post_id, idx, type, url, width, height, duration,"
                          " ext, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                          (p.platform.value, p.post_id, m.idx, m.type, m.url, m.width, m.height,
                           m.duration, m.ext, time.time()))
            else:
                # URLs expire (TikTok); keep download state, refresh the source
                c.execute("UPDATE media SET type=?, url=?, width=COALESCE(?,width),"
                          " height=COALESCE(?,height), duration=COALESCE(?,duration), ext=COALESCE(?,ext)"
                          " WHERE platform=? AND post_id=? AND idx=?",
                          (m.type, m.url, m.width, m.height, m.duration, m.ext,
                           p.platform.value, p.post_id, m.idx))
        c.execute("UPDATE posts SET resolved=1, image_count=? WHERE platform=? AND post_id=?",
                  (sum(1 for m in p.media if m.type == "image"), p.platform.value, p.post_id))

    def post(self, platform, post_id):
        pv = platform.value if hasattr(platform, "value") else platform
        return self.q1("SELECT * FROM posts WHERE platform=? AND post_id=?", (pv, post_id))

    def media_of(self, platform, post_id):
        pv = platform.value if hasattr(platform, "value") else platform
        return self.q("SELECT * FROM media WHERE platform=? AND post_id=? ORDER BY idx", (pv, post_id))

    def task_posts(self, task_id, offset=0, limit=-1):
        return self.q("SELECT p.*, tp.seq FROM task_posts tp JOIN posts p"
                      " ON p.platform=tp.platform AND p.post_id=tp.post_id"
                      " WHERE tp.task_id=? ORDER BY tp.seq LIMIT ? OFFSET ?", (task_id, limit, offset))

    def set_post_dl(self, platform, post_id, status: DlStatus, error=None):
        pv = platform.value if hasattr(platform, "value") else platform
        with self.tx() as c:
            c.execute("UPDATE posts SET dl_status=?, dl_error=? WHERE platform=? AND post_id=?",
                      (status.value, error, pv, post_id))

    def set_media(self, platform, post_id, idx, **fields):
        pv = platform.value if hasattr(platform, "value") else platform
        for k, v in list(fields.items()):
            if hasattr(v, "value"):
                fields[k] = v.value
        fields["updated_at"] = time.time()
        cols = ", ".join(f"{k}=?" for k in fields)
        with self.tx() as c:
            c.execute(f"UPDATE media SET {cols} WHERE platform=? AND post_id=? AND idx=?",
                      (*fields.values(), pv, post_id, idx))

    def find_by_sha(self, sha256: str, exclude=None):
        rows = self.q("SELECT * FROM media WHERE sha256=? AND status='done'", (sha256,))
        for r in rows:
            if exclude and (r["platform"], r["post_id"], r["idx"]) == exclude:
                continue
            return r
        return None

    # ------------------------------------------------------------ recovery
    def recover_after_crash(self) -> dict:
        """Called at startup: anything left 'running'/'downloading' was cut off."""
        with self.tx() as c:
            t = c.execute("UPDATE tasks SET status=?, updated_at=? WHERE status=?",
                          (TaskStatus.INTERRUPTED.value, time.time(), TaskStatus.RUNNING.value)).rowcount
            p = c.execute("UPDATE posts SET dl_status='queued' WHERE dl_status='downloading'").rowcount
            m = c.execute("UPDATE media SET status='queued' WHERE status='downloading'").rowcount
        return {"tasks": t, "posts": p, "media": m}

    def audit_files(self, task_id=None) -> dict:
        """检查文件是否真实存在: DONE media whose file vanished go back to NONE."""
        sql = ("SELECT m.platform, m.post_id, m.idx, m.file_path, m.bytes FROM media m"
               + (" JOIN task_posts tp ON tp.platform=m.platform AND tp.post_id=m.post_id"
                  " AND tp.task_id=?" if task_id else "") + " WHERE m.status='done'")
        rows = self.q(sql, (task_id,) if task_id else ())
        missing = 0
        for r in rows:
            fp = Path(r["file_path"] or "")
            if not fp.is_file() or fp.stat().st_size != (r["bytes"] or -1):
                missing += 1
                with self.tx() as c:
                    c.execute("UPDATE media SET status='none', error='文件已被移动或删除' WHERE"
                              " platform=? AND post_id=? AND idx=?", (r["platform"], r["post_id"], r["idx"]))
                    c.execute("UPDATE posts SET dl_status='none' WHERE platform=? AND post_id=?",
                              (r["platform"], r["post_id"]))
        return {"checked": len(rows), "missing": missing}

    def task_stats(self, task_id) -> dict:
        r = self.q1("SELECT COUNT(*) posts,"
                    " SUM(p.dl_status='done') done, SUM(p.dl_status='failed') failed,"
                    " SUM(p.dl_status IN ('queued','downloading')) pending,"
                    " SUM(p.kind='video') videos, SUM(p.kind='image') images"
                    " FROM task_posts tp JOIN posts p ON p.platform=tp.platform AND p.post_id=tp.post_id"
                    " WHERE tp.task_id=?", (task_id,))
        return {k: (r[k] or 0) for k in r.keys()}

    # ------------------------------------------------------------ stats / history
    def stats(self):
        r = self.q1("SELECT"
                    " SUM(status='done') done, SUM(status='failed') failed,"
                    " SUM(status IN ('queued','downloading')) pending,"
                    " COALESCE(SUM(CASE WHEN status='done' THEN bytes END),0) bytes FROM media")
        return dict(r)
