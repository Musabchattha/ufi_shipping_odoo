"""Contact names in English: Japanese names from Odoo get an English name (remembered, or one AI call),
shown everywhere in the dashboard with the Japanese beside it. Renaming in Odoo only happens when you press it."""
from __future__ import annotations

import re
import threading
import time

from markupsafe import Markup, escape

from . import ai, store
from .jpbank import _n

JP = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uff66-\uff9f\u3000-\u303f\uff01-\uff0f]")
KEY = "@contact "          # kept apart from bank texts in the translations table
_lock = threading.Lock()
_busy = {"running": False, "at": 0.0}


def has_jp(name) -> bool:
    return bool(name and JP.search(str(name)))


def english(name) -> str | None:
    """Remembered English for a Japanese contact name, or None."""
    if not has_jp(name):
        return None
    row = store.q1("SELECT english FROM translations WHERE text=?", (KEY + _n(name),))
    return row["english"] if row else None


def remember(name: str, eng: str, source: str = "you") -> None:
    if has_jp(name) and eng and eng.strip():
        store.ex("INSERT OR REPLACE INTO translations(text, english, source) VALUES(?,?,?)",
                 (KEY + _n(name), eng.strip(), source))


def _name_of(x):
    """A name from a string or an Odoo [id, name] pair."""
    if isinstance(x, (list, tuple)):
        return x[1] if len(x) > 1 else ""
    return x or ""


def show(x) -> Markup:
    """HTML: English name, Japanese in small text beside it."""
    name = _name_of(x)
    e = english(name)
    if not e:
        return escape(name)
    return Markup(f'{escape(e)} <small class="muted jp">{escape(name)}</small>')


def plain(x) -> str:
    """Text (for drop-downs and Excel): English (Japanese)."""
    name = _name_of(x)
    e = english(name)
    return f"{e} ({name})" if e else name


def translate_names(names: list[str]) -> dict[str, str]:
    """English for Japanese names not remembered yet, 80 at a time; remembers what it gets."""
    key, model = store.get_setting("openai_api_key"), store.get_setting("openai_model", ai.DEFAULT_MODEL)
    todo = [n for n in dict.fromkeys(names) if has_jp(n) and not english(n)]
    out = {}
    if not key:
        return out
    for i in range(0, len(todo), 80):
        got = ai.translate_names(key, model, todo[i:i + 80])
        for n in todo[i:i + 80]:
            e = (got.get(n) or "").strip()
            if e and not has_jp(e):
                remember(n, e, "ai")
                out[n] = e
    return out


def translate_in_background(names: list[str]) -> None:
    """Called when contacts are loaded from Odoo: fills in English names without holding up the page."""
    todo = [n for n in names if has_jp(n) and not english(n)]
    if not todo or not store.get_setting("openai_api_key"):
        return
    with _lock:
        if _busy["running"] or _busy["at"] > time.time() - 300:
            return
        _busy.update(running=True, at=time.time())

    def run():
        try:
            translate_names(todo)
        except Exception as e:
            store.log("contact names not translated", {"error": str(e)})
        finally:
            _busy["running"] = False
    threading.Thread(target=run, daemon=True).start()


# -- renaming Japanese-named contacts in Odoo ------------------------------------

def japanese_contacts(o) -> list[dict]:
    rows = o.search_read("res.partner", [["active", "=", True]],
                         ["name", "parent_id", "supplier_rank", "customer_rank", "is_company"], order="name")
    out = []
    for p in rows:
        if has_jp(p["name"]):
            p["english"] = english(p["name"]) or ""
            p["kind"] = ", ".join(k for k, v in (("vendor", p["supplier_rank"]), ("customer", p["customer_rank"])) if v) or "contact"
            out.append(p)
    return out


def renamed() -> list[dict]:
    return store.q("SELECT * FROM contact_renames ORDER BY id DESC LIMIT 200")


def rename(o, picks: dict[int, str]) -> tuple[int, list[str]]:
    """Rename contacts in Odoo to English. The Japanese name goes in the contact's notes and is kept here for undo."""
    if not picks:
        return 0, []
    cur = {p["id"]: p for p in o.read("res.partner", list(picks), ["name", "comment"])}
    done, problems = 0, []
    for pid, eng in picks.items():
        p = cur.get(pid)
        eng = (eng or "").strip()
        if not p:
            problems.append(f"Contact {pid} is not in Odoo any more.")
            continue
        if not eng or has_jp(eng):
            problems.append(f"{p['name']}: type the English name first.")
            continue
        if not has_jp(p["name"]):
            problems.append(f"{p['name']}: already in English, left as it is.")
            continue
        note = (p.get("comment") or "")
        add = f"<p>Japanese name: {escape(p['name'])}</p>"
        o.write("res.partner", [pid], {"name": eng, "comment": note + add if p["name"] not in note else note})
        remember(p["name"], eng, "you")
        store.ex("INSERT OR REPLACE INTO aliases(text,partner_id,partner_name,source) VALUES(?,?,?,?)",
                 (_n(p["name"]), pid, eng, "renamed"))
        store.ex("INSERT INTO contact_renames(partner_id, old_name, new_name, at) VALUES(?,?,?,?)",
                 (pid, p["name"], eng, time.strftime("%Y-%m-%d %H:%M")))
        store.log("contact renamed to English", {"partner_id": pid, "from": p["name"], "to": eng})
        done += 1
    return done, problems


def undo(o, rename_id: int) -> str:
    r = store.q1("SELECT * FROM contact_renames WHERE id=?", (rename_id,))
    if not r or r["undone"]:
        raise ValueError("Nothing to put back.")
    p = o.read("res.partner", [r["partner_id"]], ["name"])
    if not p:
        raise ValueError("That contact is not in Odoo any more.")
    if p[0]["name"] != r["new_name"]:
        raise ValueError(f"The name was changed again in Odoo ({p[0]['name']}); left as it is.")
    o.write("res.partner", [r["partner_id"]], {"name": r["old_name"]})
    store.ex("UPDATE contact_renames SET undone=1 WHERE id=?", (rename_id,))
    store.log("contact name put back", {"partner_id": r["partner_id"], "name": r["old_name"]})
    return r["old_name"]
