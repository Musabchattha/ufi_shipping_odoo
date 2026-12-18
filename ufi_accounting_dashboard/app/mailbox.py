"""Email inbox: bills forwarded to one mailbox are picked up and read like an upload.

Every few minutes the dashboard logs in to the mailbox over IMAP (encrypted), looks at the mail of the last
14 days it has not seen yet, and queues each PDF or photo attachment. Mail is never deleted or moved; each
message is remembered by its Message-ID so it is read once. Optional: only accept mail from listed senders.
"""
from __future__ import annotations

import email
import email.policy
import email.utils
import imaplib
import os
import re
import ssl
import threading
import time
from datetime import date, timedelta

from . import store

BILL_TYPES = (".pdf", ".png", ".jpg", ".jpeg", ".webp")
SHEET_TYPES = (".csv", ".xlsx", ".xlsm")
_lock = threading.Lock()


def settings() -> dict:
    g = store.get_setting
    return {"enabled": g("mail_enabled", "0") == "1", "host": (g("mail_host", "") or "").strip(),
            "port": int(g("mail_port", "993") or 993), "user": (g("mail_user", "") or "").strip(),
            "password": g("mail_password", "") or "", "folder": (g("mail_folder", "INBOX") or "INBOX").strip(),
            "allow": [a.strip().lower() for a in re.split(r"[,;\s]+", g("mail_allow", "") or "") if a.strip()],
            "minutes": max(2, int(g("mail_minutes", "5") or 5))}


def _connect(s: dict) -> imaplib.IMAP4:
    ctx = ssl.create_default_context()
    if s["port"] == 993:
        m = imaplib.IMAP4_SSL(s["host"], s["port"], ssl_context=ctx, timeout=30)
    else:
        m = imaplib.IMAP4(s["host"], s["port"], timeout=30)
        try:
            m.starttls(ssl_context=ctx)
        except Exception:
            if os.environ.get("MAIL_ALLOW_PLAIN") != "1":  # test servers only
                raise ValueError("This mail server does not offer encryption on that port. Use port 993.")
    m.login(s["user"], s["password"])
    return m


def _allowed(sender: str, allow: list[str]) -> bool:
    if not allow:
        return True
    addr = email.utils.parseaddr(sender)[1].lower()
    return any(addr == a or addr.endswith("@" + a.lstrip("@")) for a in allow)


def _kind(subject: str, filename: str) -> str:
    """Bills by default; bank or cash statements when the subject says so (or for spreadsheets)."""
    t = (subject or "").lower()
    if "cash" in t or "現金" in t:
        return "cash"
    if "statement" in t or "明細" in t or "bank" in t:
        return "statement"
    if "ledger" in t or "元帳" in t:
        return "ledger"
    return "statement" if filename.lower().endswith(SHEET_TYPES) else "bill"


def check(add_file) -> dict:
    """Look for new mail once. add_file(name, data, kind, mime) -> skip reason or None."""
    s = settings()
    if not (s["host"] and s["user"] and s["password"]):
        raise ValueError("Fill in the mail server, address and app password first.")
    if not _lock.acquire(blocking=False):
        return {"messages": 0, "files": 0, "skipped": [], "busy": True}
    try:
        m = _connect(s)
        try:
            typ, _ = m.select(f'"{s["folder"]}"', readonly=True)
            if typ != "OK":
                raise ValueError(f"Folder {s['folder']} was not found in the mailbox.")
            since = (date.today() - timedelta(days=14)).strftime("%d-%b-%Y")
            typ, data = m.search(None, "SINCE", since)
            nums = data[0].split() if typ == "OK" and data and data[0] else []
            msgs = files = 0
            skipped = []
            for num in nums[-200:]:
                typ, hdr = m.fetch(num, "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID FROM SUBJECT DATE)])")
                if typ != "OK" or not hdr or not isinstance(hdr[0], tuple):
                    continue
                h = email.message_from_bytes(hdr[0][1], policy=email.policy.default)
                key = (h.get("Message-ID") or "").strip() or f"{h.get('Date')}|{h.get('From')}|{h.get('Subject')}"
                if store.q1("SELECT 1 FROM mail_seen WHERE msg_key=?", (key,)):
                    continue
                sender, subject = str(h.get("From") or ""), str(h.get("Subject") or "")
                n = 0
                if _allowed(sender, s["allow"]):
                    typ, body = m.fetch(num, "(BODY.PEEK[])")
                    if typ == "OK" and body and isinstance(body[0], tuple):
                        msg = email.message_from_bytes(body[0][1], policy=email.policy.default)
                        for part in msg.iter_attachments():
                            name = part.get_filename() or ""
                            if not name.lower().endswith(BILL_TYPES + SHEET_TYPES):
                                continue
                            why = add_file(name, part.get_payload(decode=True) or b"", _kind(subject, name), part.get_content_type())
                            if why:
                                skipped.append(f"{name} ({why})")
                            else:
                                n += 1
                else:
                    skipped.append(f"mail from {email.utils.parseaddr(sender)[1]} (sender not in the allowed list)")
                store.ex("INSERT OR REPLACE INTO mail_seen(msg_key, at, subject, sender, files) VALUES(?,?,?,?,?)",
                         (key, store.now(), subject[:200], sender[:200], n))
                msgs += 1
                files += n
        finally:
            try:
                m.logout()
            except Exception:
                pass
        res = {"messages": msgs, "files": files, "skipped": skipped}
        store.set_setting("mail_last", f"{store.now()}: {msgs} new mail, {files} file(s) queued")
        store.set_setting("mail_error", "")
        if msgs:
            store.log("mail checked", res)
        return res
    except Exception as e:
        store.set_setting("mail_error", f"{store.now()}: {e}")
        raise
    finally:
        _lock.release()


def loop(add_file) -> None:
    """Background check every few minutes while the inbox is switched on."""
    time.sleep(20)
    while True:
        s = settings()
        if s["enabled"]:
            try:
                check(add_file)
            except Exception:
                pass  # the error is shown on the Settings page
        time.sleep(s["minutes"] * 60)
