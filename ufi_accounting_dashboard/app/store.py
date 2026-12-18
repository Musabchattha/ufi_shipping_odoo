"""SQLite storage, encrypted settings, and the activity log."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import sqlite3
import threading
from datetime import datetime, timezone

from zoneinfo import ZoneInfo

from cryptography.fernet import Fernet, InvalidToken

DATA_DIR = os.environ.get("DATA_DIR", "/data")
DB_PATH = os.path.join(DATA_DIR, "dashboard.sqlite3")
FILES_DIR = os.path.join(DATA_DIR, "files")

_lock = threading.RLock()
_conn: sqlite3.Connection | None = None

SECRET_KEYS = {"odoo_api_key", "openai_api_key", "mail_password"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS files (
    id INTEGER PRIMARY KEY, filename TEXT, path TEXT, sha256 TEXT, mime TEXT, kind TEXT,
    status TEXT, error TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY, file_id INTEGER, part INTEGER DEFAULT 1, status TEXT,
    data TEXT, checks TEXT, odoo_id INTEGER, odoo_name TEXT, odoo_total REAL,
    error TEXT, created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS statements (
    id INTEGER PRIMARY KEY, file_id INTEGER, status TEXT, journal_id INTEGER, data TEXT, checks TEXT,
    imported INTEGER DEFAULT 0, skipped INTEGER DEFAULT 0, error TEXT, created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS aliases (text TEXT PRIMARY KEY, partner_id INTEGER, partner_name TEXT, source TEXT);
CREATE TABLE IF NOT EXISTS account_memory (text TEXT PRIMARY KEY, account_id INTEGER);
CREATE TABLE IF NOT EXISTS ledgers (id INTEGER PRIMARY KEY, file_id INTEGER, part INTEGER, data TEXT, created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS translations (text TEXT PRIMARY KEY, english TEXT, source TEXT);
CREATE TABLE IF NOT EXISTS chaser (line_id INTEGER PRIMARY KEY, asked_at TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS mail_seen (msg_key TEXT PRIMARY KEY, at TEXT, subject TEXT, sender TEXT, files INTEGER);
CREATE TABLE IF NOT EXISTS rereads (doc_id INTEGER PRIMARY KEY, proposed TEXT, note TEXT, status TEXT, at TEXT);
CREATE TABLE IF NOT EXISTS pending_pay (line_id INTEGER PRIMARY KEY, items TEXT, payments TEXT, rest REAL, rest_account INTEGER, fee INTEGER, at TEXT);
CREATE TABLE IF NOT EXISTS contact_renames (id INTEGER PRIMARY KEY, partner_id INTEGER, old_name TEXT, new_name TEXT, at TEXT, undone INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS log (id INTEGER PRIMARY KEY, at TEXT, action TEXT, detail TEXT);
"""


def now() -> str:
    try:
        tz = ZoneInfo(os.environ.get("TZ") or "Africa/Kampala")
    except Exception:
        tz = timezone.utc
    return datetime.now(tz).strftime("%Y-%m-%d %H:%M")


MIGRATIONS = ["ALTER TABLE documents ADD COLUMN paid_line INTEGER"]


def conn() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        os.makedirs(FILES_DIR, exist_ok=True)
        _conn = sqlite3.connect(DB_PATH, check_same_thread=False, isolation_level=None)
        _conn.row_factory = sqlite3.Row
        _conn.execute("PRAGMA journal_mode=WAL")
        _conn.executescript(SCHEMA)
        for m in MIGRATIONS:
            try:
                _conn.execute(m)
            except sqlite3.OperationalError:
                pass  # already applied
    return _conn


def q(sql: str, args=()) -> list[dict]:
    with _lock:
        return [dict(r) for r in conn().execute(sql, args).fetchall()]


def q1(sql: str, args=()) -> dict | None:
    rows = q(sql, args)
    return rows[0] if rows else None


def ex(sql: str, args=()) -> int:
    with _lock:
        cur = conn().execute(sql, args)
        return cur.lastrowid


# -- encryption -------------------------------------------------------------
def _fernet() -> Fernet:
    secret = os.environ.get("APP_SECRET", "")
    if len(secret) < 16:
        raise RuntimeError("APP_SECRET is missing or too short in the .env file.")
    key = base64.urlsafe_b64encode(hashlib.sha256(("enc:" + secret).encode()).digest())
    return Fernet(key)


def get_setting(key: str, default: str = "") -> str:
    row = q1("SELECT value FROM settings WHERE key=?", (key,))
    if not row or row["value"] is None:
        return default
    val = row["value"]
    if key in SECRET_KEYS and val:
        try:
            return _fernet().decrypt(val.encode()).decode()
        except InvalidToken:
            return ""
    return val


def set_setting(key: str, value: str) -> None:
    if key in SECRET_KEYS and value:
        value = _fernet().encrypt(value.encode()).decode()
    ex("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


def masked(key: str) -> str:
    v = get_setting(key)
    return f"saved, ends in …{v[-4:]}" if v else "not set"


def log(action: str, detail) -> None:
    if not isinstance(detail, str):
        detail = json.dumps(detail, ensure_ascii=False, default=str)
    ex("INSERT INTO log(at,action,detail) VALUES(?,?,?)", (now(), action, detail))


def jload(s, default=None):
    if not s:
        return default
    try:
        return json.loads(s)
    except ValueError:
        return default


def jdump(o) -> str:
    return json.dumps(o, ensure_ascii=False, default=str)
