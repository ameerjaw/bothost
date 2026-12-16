import sqlite3
import threading
import time
from pathlib import Path

from .config import DB_PATH

_lock = threading.Lock()
dirty = False       # تغيير مهم: يُنسخ احتياطياً خلال ~دقيقة
soft_dirty = False  # تغيير ثانوي (مشتركون/ربط ردود): خلال ~10 دقائق

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    pw TEXT NOT NULL,
    is_admin INTEGER NOT NULL DEFAULT 0,
    sv INTEGER NOT NULL DEFAULT 0,
    created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS bots(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    username TEXT NOT NULL DEFAULT '',
    template TEXT NOT NULL,
    token_enc TEXT NOT NULL,
    token_hash TEXT UNIQUE NOT NULL,
    config TEXT NOT NULL DEFAULT '{}',
    desired TEXT NOT NULL DEFAULT 'running',
    last_error TEXT NOT NULL DEFAULT '',
    created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS subscribers(
    bot_id INTEGER NOT NULL REFERENCES bots(id) ON DELETE CASCADE,
    chat_id INTEGER NOT NULL,
    joined REAL NOT NULL,
    PRIMARY KEY(bot_id, chat_id));
CREATE TABLE IF NOT EXISTS contact_map(
    bot_id INTEGER NOT NULL REFERENCES bots(id) ON DELETE CASCADE,
    msg_id INTEGER NOT NULL,
    chat_id INTEGER NOT NULL,
    ts REAL NOT NULL,
    PRIMARY KEY(bot_id, msg_id));
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT NOT NULL);
"""


def _conn(path=None):
    c = sqlite3.connect(str(path or DB_PATH), check_same_thread=False, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    c.execute("PRAGMA busy_timeout=30000")
    return c


def init():
    with _lock:
        c = _conn()
        try:
            c.executescript(SCHEMA)
            c.commit()
        finally:
            c.close()


def q(sql, args=(), one=False, write=False, soft=False):
    global dirty, soft_dirty
    with _lock:
        c = _conn()
        try:
            cur = c.execute(sql, args)
            if write or soft:
                c.commit()
                if write:
                    dirty = True
                else:
                    soft_dirty = True
                return cur.lastrowid
            rows = cur.fetchall()
            return (rows[0] if rows else None) if one else rows
        finally:
            c.close()


def integrity_ok(path) -> bool:
    """ملف قاعدة بيانات سليم ويحوي جداولنا؟"""
    try:
        if not Path(path).exists():
            return False
        c = sqlite3.connect(str(path), timeout=30)
        try:
            ok = c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            has = c.execute("SELECT COUNT(*) FROM sqlite_master WHERE name IN ('users','bots')").fetchone()[0] == 2
            return ok and has
        finally:
            c.close()
    except Exception:  # noqa: BLE001
        return False


def meta_get(k, default=None):
    r = q("SELECT v FROM meta WHERE k=?", (k,), one=True)
    return r["v"] if r else default


def meta_set(k, v):
    q("INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, str(v)), write=True)


def now():
    return time.time()
