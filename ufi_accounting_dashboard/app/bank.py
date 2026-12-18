"""Bank statements: read, check balances, import into Odoo, find matches, reconcile."""
from __future__ import annotations

import itertools
from datetime import date, timedelta
import re
import unicodedata
from collections import Counter, defaultdict

from . import ai, jpbank, learn, store
from .core import guarded, odoo, ref_data, rnd, yen


# -- short cache: the Match page reads the same open items for every journal; any write to Odoo drops it --------
import time as _time
from .odoo import WRITE_HOOKS

_short: dict = {}
SHORT_TTL = 90


def _short_cached(key, fn):
    hit = _short.get(key)
    if hit and hit[0] > _time.time() - SHORT_TTL:
        return hit[1]
    val = fn()
    _short[key] = (_time.time(), val)
    return val


def clear_short():
    _short.clear()


WRITE_HOOKS.append(clear_short)


# -- reading -------------------------------------------------------------
def process_file(file_id: int) -> None:
    f = store.q1("SELECT * FROM files WHERE id=?", (file_id,))
    try:
        with open(f["path"], "rb") as fh:
            data = fh.read()
        cash = f["kind"] == "cash"
        key, model = store.get_setting("openai_api_key"), store.get_setting("openai_model", ai.DEFAULT_MODEL)
        out = None if cash else jpbank.read_exact(data, f["filename"])
        if out is None:
            out = ai.read_statement(key, model, data, f["filename"], f["mime"], cash=cash)
        # English for every text: remembered, fixed rules, the AI's own reading, then one translation call
        texts = [l.get("description") or "" for l in out.get("lines") or []]
        given = {l.get("description"): l.get("english") for l in out.get("lines") or [] if l.get("english")}

        def translate(todo):
            got = {t: given[t] for t in todo if t in given}
            rest = [t for t in todo if t not in given]
            if rest and key:
                got |= ai.translate(key, model, rest)
            return got
        try:
            eng = jpbank.english_for(texts, translate)
        except Exception as e:
            eng = given
            out.setdefault("warnings", []).append(f"English translation failed ({e}); the lines keep the Japanese text.")
        lines = []
        for l in out.get("lines") or []:
            amt = (l.get("amount_in") or 0) - (l.get("amount_out") or 0)
            d = (l.get("date") or "")[:10]
            # rows with neither a date nor an amount are headings or balance brought/carried forward (繰越)
            keep = bool(_DATE.match(d)) or bool(amt)
            lines.append({"date": d, "description": l.get("description") or "", "english": eng.get(l.get("description") or "", ""),
                          "sheet": l.get("sheet") or "",
                          "amount": rnd(amt, 2), "balance": l.get("balance"), "include": keep, "seq": len(lines)})
        out["lines"] = lines
        out["off_lines"] = []
        journal_id = _guess_journal("cash" if cash else "bank")
        if journal_id:
            try:
                auto_leave_out(out, journal_id)
            except Exception as e:
                store.log("auto leave-out failed", str(e))
        sid = store.ex("INSERT INTO statements(file_id,status,journal_id,data,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                       (file_id, "needs_review", journal_id, store.jdump(out), store.now(), store.now()))
        recheck(sid)
        store.ex("UPDATE files SET status='done', error=NULL WHERE id=?", (file_id,))
        store.log("statement read", {"file": f["filename"], "lines": len(lines), "reader": out.get("reader", "ai")})
    except Exception as e:
        store.ex("UPDATE files SET status='error', error=? WHERE id=?", (str(e), file_id))
        store.log("statement read failed", {"file": f["filename"], "error": str(e)})


def _guess_journal(jtype: str) -> int | None:
    try:
        js = [j for j in ref_data()["bank_journals"] if j["type"] == jtype]
    except Exception:
        return None
    return js[0]["id"] if len(js) == 1 else None


_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", s or "")).strip().upper()


def run_checks(st: dict) -> list[dict]:
    """The statement's own arithmetic uses every row; "include" only decides what is sent to Odoo."""
    d = store.jload(st["data"], {})
    out = []
    all_lines = d.get("lines", [])
    lines = [l for l in all_lines if l.get("include", True)]
    if not all_lines:
        out.append({"level": "error", "text": "No transaction lines were read."})
        return out
    bad = [i for i, l in enumerate(all_lines, 1) if l.get("include", True) and not _DATE.match(l.get("date") or "")]
    if bad:
        out.append({"level": "error", "text": f"Line(s) {', '.join(map(str, bad[:10]))} have no date. Type the date from the statement, or untick the line if it is already in Odoo."})
    heads = [i for i, l in enumerate(all_lines, 1) if not l.get("include", True) and not l.get("amount")]
    if heads:
        out.append({"level": "ok", "text": f"Line(s) {', '.join(map(str, heads[:10]))} have no amount (headings or balance brought forward) and are not sent to Odoo."})
    left = [(i, l) for i, l in enumerate(all_lines, 1) if not l.get("include", True) and l.get("amount") and not l.get("in_odoo") and not l.get("covered")]
    if left:
        out.append({"level": "warning", "text": f"Line(s) {', '.join(str(i) for i, _ in left[:12])}{'…' if len(left) > 12 else ''} have amounts (total {yen(sum(l['amount'] for _, l in left))}) but are unticked, so they will NOT be sent to Odoo. They are not found in Odoo, so tick them unless you are sure Odoo has them."})
    zero = [i for i, l in enumerate(all_lines, 1) if l.get("include", True) and not l.get("amount")]
    if zero:
        out.append({"level": "error", "text": f"Line(s) {', '.join(map(str, zero[:10]))} have no amount."})
    ob, cb = d.get("opening_balance"), d.get("closing_balance")
    total = rnd(sum(l.get("amount") or 0 for l in all_lines), 2)
    if ob is None or cb is None:
        out.append({"level": "error", "text": "The opening or closing balance could not be read, so the statement cannot be proven complete."})
    elif abs(ob + total - cb) < 0.5:
        out.append({"level": "ok", "text": f"Opening {yen(ob)} + all lines {yen(total)} = closing {yen(cb)}. Nothing is missing."})
    else:
        out.append({"level": "error", "text": f"Opening {yen(ob)} + all lines {yen(total)} = {yen(ob + total)}, but the closing balance is {yen(cb)} (difference {yen(cb - ob - total)}). A line is missing or misread."})
    if ob is not None:
        run, broken = ob, []
        for i, l in enumerate(all_lines, 1):
            run = rnd(run + (l.get("amount") or 0), 2)
            if l.get("balance") is not None and abs(run - l["balance"]) >= 0.5:
                broken.append(i)
                run = l["balance"]
        if broken:
            out.append({"level": "error", "text": f"The running balance does not agree at line(s) {', '.join(map(str, broken[:10]))}. Check those lines against the original."})
        elif any(l.get("balance") is not None for l in all_lines):
            out.append({"level": "ok", "text": "The running balance agrees on every line."})
    if not st.get("journal_id"):
        out.append({"level": "error", "text": "Pick the Odoo bank or cash journal this statement belongs to."})
    else:
        try:
            out.extend(_odoo_checks(st, d, lines))
        except Exception as e:
            out.append({"level": "warning", "text": f"Could not compare with Odoo: {e}"})
    for w in d.get("warnings") or []:
        out.append({"level": "warning", "text": "AI note: " + w})
    return out


def odoo_end(journal_id: int) -> dict | None:
    """Where this journal stops in Odoo: last date and the balance at that date."""
    o = odoo()
    last = o.search_read("account.bank.statement.line", [["journal_id", "=", journal_id]], ["date"], limit=1, order="date desc, id desc")
    if not last:
        return None
    all_amts = o.search_read("account.bank.statement.line", [["journal_id", "=", journal_id]], ["amount"])
    return {"date": last[0]["date"], "balance": rnd(sum(a["amount"] for a in all_amts), 2), "count": len(all_amts)}


def classify(d: dict, journal_id: int) -> dict:
    """Mark every statement line as already in Odoo or not, one by one.

    Dated line: in Odoo if Odoo has a line with the same date and amount (each Odoo line is used once).
    Undated line: in Odoo if Odoo has a line with the same amount between the neighbouring dates (±7 days);
    its date is then taken from Odoo."""
    lines = d.get("lines", [])
    dated = [l["date"] for l in lines if _DATE.match(l.get("date") or "")]
    end = odoo_end(journal_id)
    if not end or not dated:
        for l in lines:
            l["in_odoo"] = False
        return {"end": end, "found": 0}
    lo = (date.fromisoformat(min(dated)) - timedelta(days=40)).isoformat()
    existing = odoo().search_read("account.bank.statement.line", [["journal_id", "=", journal_id], ["date", ">=", lo]],
                                  ["date", "amount", "payment_ref"], order="date,id")
    used: set[int] = set()

    def take(cands, text):
        cands = [e for e in cands if e["id"] not in used]
        if not cands:
            return None
        best = max(cands, key=lambda e: learn.similar(text, e["payment_ref"] or ""))
        used.add(best["id"])
        return best

    by_key = defaultdict(list)
    for e in existing:
        by_key[(e["date"], rnd(e["amount"], 2))].append(e)
    # dated lines first, so undated ones only get what is left
    for l in lines:
        l["in_odoo"] = False
        l.pop("odoo_date", None)
        if l.get("amount") and _DATE.match(l.get("date") or ""):
            hit = take(by_key.get((l["date"], rnd(l["amount"], 2)), []), l.get("description", ""))
            if hit:
                l["in_odoo"] = True
    for i, l in enumerate(lines):
        if not l.get("amount") or _DATE.match(l.get("date") or ""):
            continue
        before = next((x["date"] for x in reversed(lines[:i]) if _DATE.match(x.get("date") or "")), None)
        after = next((x["date"] for x in lines[i + 1:] if _DATE.match(x.get("date") or "")), None)
        a_ = date.fromisoformat(before or after) - timedelta(days=7)
        b_ = date.fromisoformat(after or before) + timedelta(days=7)
        cands = [e for e in existing if rnd(e["amount"], 2) == rnd(l["amount"], 2) and a_.isoformat() <= e["date"] <= b_.isoformat()]
        hit = take(cands, l.get("description", ""))
        if hit:
            l["in_odoo"] = True
            l["odoo_date"] = hit["date"]
    return {"end": end, "found": sum(1 for l in lines if l["in_odoo"])}


def balance_point(d: dict, end: dict | None) -> int:
    """Index of the last line where the statement's running balance equals Odoo's end balance, or -1.

    Only trusted when at least 90% of the lines up to there were also found in Odoo one by one, so that a
    balance that is equal by chance claims nothing. Call after classify()."""
    if not end or d.get("opening_balance") is None:
        return -1
    run, point, n, hit = d["opening_balance"], -1, 0, 0
    for i, l in enumerate(d.get("lines", [])):
        if not l.get("amount"):
            continue
        run = rnd(run + l["amount"], 2)
        n += 1
        hit += bool(l.get("in_odoo"))
        dated = _DATE.match(l.get("date") or "")
        if dated and l["date"] <= end["date"] and abs(run - end["balance"]) < 0.5 and hit >= 0.9 * n:
            point = i
    return point


def auto_leave_out(d: dict, journal_id: int) -> dict:
    """Untick what Odoo already has, fill missing dates from Odoo, keep everything else ticked."""
    res = classify(d, journal_id)
    point = balance_point(d, res["end"])
    for i, l in enumerate(d.get("lines", [])):
        l.pop("covered", None)
        if i <= point and l.get("amount") and not l.get("in_odoo") and not l.get("user_set"):
            # Odoo booked this stretch differently, but both balances agree after it: sending it would count it twice
            l["covered"] = True
            l["include"] = False
            continue
        if l.get("in_odoo"):
            l["include"] = False
            if not _DATE.match(l.get("date") or "") and l.get("odoo_date"):
                l["date"] = l["odoo_date"]
                l["date_from_odoo"] = True
        elif l.get("amount") and not l.get("user_set"):
            l["include"] = True
    d["auto_done"] = journal_id
    d["odoo_end"] = res["end"]
    return res


def line_status(l: dict, end: dict | None) -> str:
    if not l.get("amount"):
        return "head"
    if l.get("in_odoo"):
        return "odoo"
    if l.get("covered") and not l.get("include", True):
        return "covered"
    if not _DATE.match(l.get("date") or ""):
        return "nodate"
    if end and l["date"] <= end["date"]:
        return "check"
    return "new"


def _odoo_checks(st, d, lines) -> list[dict]:
    o = odoo()
    out = []
    end = d.get("odoo_end") if d.get("auto_done") == st["journal_id"] else None
    if d.get("auto_done") != st["journal_id"]:
        end = auto_leave_out(d, st["journal_id"])["end"]
        store.ex("UPDATE statements SET data=? WHERE id=?", (store.jdump(d), st["id"]))
        lines = [l for l in d["lines"] if l.get("include", True)]
    if not end:
        out.append({"level": "ok", "text": "This journal has no lines in Odoo yet, so the whole statement is new."})
    else:
        stats = Counter(line_status(l, end) for l in d["lines"])
        out.append({"level": "ok", "text": f"Odoo has this journal up to {end['date']} (balance {yen(end['balance'])}). "
                                           f"{stats['odoo']} line(s) of this statement are already there and are left out."})
        filled = sum(1 for l in d["lines"] if l.get("date_from_odoo"))
        if filled:
            out.append({"level": "ok", "text": f"{filled} undated line(s) were found in Odoo; their date was taken from Odoo."})
        cov = [i for i, l in enumerate(d["lines"], 1) if line_status(l, end) == "covered"]
        if cov:
            out.append({"level": "ok", "text": f"Line(s) {', '.join(map(str, cov[:10]))} are not in Odoo one by one, but the statement's balance reaches Odoo's "
                                               f"{yen(end['balance'])} after line {balance_point(d, end) + 1}, so Odoo already accounts for them. They are left out and need no date."})
        chk = [i for i, l in enumerate(d["lines"], 1) if l.get("include", True) and line_status(l, end) == "check"]
        if chk:
            out.append({"level": "warning", "text": f"{len(chk)} line(s) (e.g. line {', '.join(map(str, chk[:6]))}) are dated on or before {end['date']} but are not in Odoo. They will be sent; untick any that Odoo has under a different date or amount."})
    lines = [l for l in lines if _DATE.match(l.get("date") or "")]
    if not lines:
        if not any(l.get("include", True) for l in d["lines"]):
            out.append({"level": "ok", "text": "Nothing new to send: Odoo already has every line of this statement."})
        return out
    first_i = next((i for i, l in enumerate(d["lines"]) if l.get("include", True) and _DATE.match(l.get("date") or "")), None)
    first = d["lines"][first_i]["date"]
    ob = d.get("opening_balance")
    if ob is not None:
        stmt_before = rnd(ob + sum(l.get("amount") or 0 for l in d["lines"][:first_i]), 2)
        prev = o.search_read("account.bank.statement.line", [["journal_id", "=", st["journal_id"]], ["date", "<", first]], ["amount"])
        bal = rnd(sum(p["amount"] for p in prev), 2)
        if abs(bal - stmt_before) < 0.5:
            out.append({"level": "ok", "text": f"Odoo's balance before {first} ({yen(bal)}) equals the statement at that point. The two join up."})
        else:
            out.append({"level": "warning", "text": f"Odoo's balance before {first} is {yen(bal)}, the statement shows {yen(stmt_before)} at that point (difference {yen(stmt_before - bal)}). Something earlier is missing or different in Odoo; the new lines can still be sent."})
    return out


def label(l: dict) -> str:
    """The text a statement line gets in Odoo (English and/or the printed text, by the Settings choice)."""
    return jpbank.odoo_text(l.get("english") or "", l.get("description") or "")


def duplicates(journal_id, lines, first, last) -> list[bool]:
    """True for each line that already exists in Odoo. Counts repeats, so two identical real lines stay two."""
    existing = odoo().search_read("account.bank.statement.line",
                                  [["journal_id", "=", journal_id], ["date", ">=", first], ["date", "<=", last]],
                                  ["date", "amount", "payment_ref"])
    pool = Counter((e["date"], rnd(e["amount"], 2), norm(e["payment_ref"])) for e in existing)
    out = []
    for l in lines:
        k = (l["date"], rnd(l["amount"], 2), norm(label(l)))
        if pool[k] <= 0:
            k = (l["date"], rnd(l["amount"], 2), norm(l["description"]))
        if pool[k] > 0:
            pool[k] -= 1
            out.append(True)
        else:
            out.append(False)
    return out


def recheck(sid: int) -> list[dict]:
    st = store.q1("SELECT * FROM statements WHERE id=?", (sid,))
    checks = run_checks(st)
    status = st["status"]
    if status in ("needs_review", "ready"):
        status = "needs_review" if any(c["level"] == "error" for c in checks) else "ready"
    store.ex("UPDATE statements SET checks=?, status=?, updated_at=? WHERE id=?", (store.jdump(checks), status, store.now(), sid))
    return checks


def import_to_odoo(sid: int) -> dict:
    checks = recheck(sid)
    st = store.q1("SELECT * FROM statements WHERE id=?", (sid,))
    if any(c["level"] == "error" for c in checks):
        raise ValueError("Fix the red items before sending the statement to Odoo.")
    d = store.jload(st["data"])
    if any(c["level"] == "warning" for c in checks) and not d.get("checked_warnings"):
        raise ValueError("Tick “I have checked the yellow warnings” first.")
    lines = [l for l in d["lines"] if l.get("include", True)]
    if not lines:
        raise ValueError("Nothing to send: every line is already in Odoo or unticked.")
    first, last = min(l["date"] for l in lines), max(l["date"] for l in lines)
    dup = duplicates(st["journal_id"], lines, first, last)
    new = [l for l, isdup in zip(lines, dup) if not isdup]
    o = odoo()
    ids = []
    if new:
        ids = o.create("account.bank.statement.line", [{
            "journal_id": st["journal_id"], "date": l["date"], "payment_ref": label(l) or "/", "amount": l["amount"],
        } for l in new])
        for l, oid in zip(new, ids):
            l["odoo_id"] = oid
    daily = {}
    if ids:
        try:
            daily = daily_statements(st["journal_id"], d)
        except Exception as e:
            store.log("daily statements skipped", str(e))
            daily = {"error": str(e)}
    d["daily"] = daily
    store.ex("UPDATE statements SET status='imported', imported=?, skipped=?, data=?, updated_at=? WHERE id=?",
             (len(ids), len(lines) - len(new), store.jdump(d), store.now(), sid))
    store.log("statement imported", {"statement": sid, "new_lines": len(ids), "skipped_duplicates": len(lines) - len(new)})
    return {"imported": len(ids), "skipped": len(lines) - len(new), "daily": daily}


def _running(d: dict) -> list[tuple[float, float]]:
    """(balance before, balance after) for every line of the file, from the opening balance and every amount."""
    bal = d.get("opening_balance")
    out = []
    for l in d.get("lines", []):
        before = bal
        if bal is not None:
            bal = rnd(bal + (l.get("amount") or 0), 2)
        out.append((before, bal))
    return out


def daily_statements(journal_id: int, d: dict) -> dict:
    """Group the lines this file sent to Odoo into one Odoo bank statement per day, with the bank's own
    opening and closing balance for that day. A day is skipped when some of its lines were already in Odoo
    (they belong to whatever Odoo has for that day). Statements the dashboard made earlier for these lines are
    replaced; the lines and their entries are not touched."""
    if d.get("opening_balance") is None:
        return {"made": 0, "note": "No opening balance, so no daily statements were made."}
    o = odoo()
    run = _running(d)
    days: dict[str, list] = {}
    mixed: set[str] = set()
    for l, (before, after) in zip(d.get("lines", []), run):
        if not l.get("amount") or not l.get("date"):
            continue
        if l.get("odoo_id"):
            days.setdefault(l["date"], []).append((l["odoo_id"], before, after))
        else:
            mixed.add(l["date"])
    ids = [i for v in days.values() for i, _, _ in v]
    if not ids:
        return {"made": 0}
    have = o.read("account.bank.statement.line", ids, ["statement_id", "state"])
    gone = {h["id"] for h in have if h["state"] != "posted"}
    old = {h["statement_id"][0] for h in have if h["statement_id"]}
    if old:  # only statements made of these lines alone (made by the dashboard) are replaced
        safe = [s["id"] for s in o.read("account.bank.statement", list(old), ["line_ids"]) if set(s["line_ids"]) <= set(ids)]
        if safe:
            o.call("account.bank.statement", "unlink", ids=safe)
    made = []
    bank = d.get("bank_name") or "Statement"
    for day in sorted(days):
        rows = [r for r in days[day] if r[0] not in gone]
        if day in mixed or not rows:
            continue
        sid = o.create("account.bank.statement", [{
            "name": f"{bank} {day}", "journal_id": journal_id, "line_ids": [[6, 0, [r[0] for r in rows]]],
            "balance_start": rows[0][1], "balance_end_real": rows[-1][2]}])[0]
        made.append(sid)
    res = {"made": len(made), "skipped_days": sorted(mixed & set(days))}
    if made:
        info = o.read("account.bank.statement", made, ["name", "is_valid", "is_complete", "balance_start", "first_line_index"])
        bad = [s for s in info if not s["is_valid"]]
        res["invalid"] = [s["name"] for s in bad]
        res["incomplete"] = [s["name"] for s in info if not s["is_complete"]]
        if bad:
            first = min(bad, key=lambda s: s["first_line_index"] or "")
            prev = o.search_read("account.bank.statement", [["journal_id", "=", journal_id], ["first_line_index", "<", first["first_line_index"]],
                                                            ["first_line_index", "!=", False]],
                                 ["name", "balance_end_real"], order="first_line_index desc", limit=1)
            if prev:
                res["gap"] = {"statement": first["name"], "statement_id": first["id"], "bank_start": first["balance_start"], "prev_name": prev[0]["name"],
                              "prev_end": prev[0]["balance_end_real"], "diff": rnd(first["balance_start"] - prev[0]["balance_end_real"], 2)}
    store.log("daily statements", res)
    return res


def link_sent_lines(sid: int) -> int:
    """For files sent before line ids were kept: find each sent line in Odoo again (date, amount, text)."""
    st = store.q1("SELECT * FROM statements WHERE id=?", (sid,))
    d = store.jload(st["data"])
    sent = [l for l in d["lines"] if l.get("include", True) and l.get("amount") and l.get("date") and not l.get("odoo_id")]
    if not sent:
        return 0
    first, last = min(l["date"] for l in sent), max(l["date"] for l in sent)
    pool = defaultdict(list)
    for e in odoo().search_read("account.bank.statement.line", [["journal_id", "=", st["journal_id"]], ["date", ">=", first], ["date", "<=", last]],
                                ["date", "amount", "payment_ref"], order="internal_index"):
        pool[(e["date"], rnd(e["amount"], 2))].append(e)
    n = 0
    for l in sent:
        cands = pool.get((l["date"], rnd(l["amount"], 2))) or []
        pick = next((c for c in cands if norm(c["payment_ref"]) in (norm(label(l)), norm(l["description"]))), None) or (cands[0] if len(cands) == 1 else None)
        if pick:
            l["odoo_id"] = pick["id"]
            cands.remove(pick)
            n += 1
    store.ex("UPDATE statements SET data=? WHERE id=?", (store.jdump(d), sid))
    return n


def regroup_daily(sid: int) -> dict:
    link_sent_lines(sid)
    st = store.q1("SELECT * FROM statements WHERE id=?", (sid,))
    d = store.jload(st["data"])
    res = daily_statements(st["journal_id"], d)
    d["daily"] = res
    store.ex("UPDATE statements SET data=?, updated_at=? WHERE id=?", (store.jdump(d), store.now(), sid))
    return res


def daily_text(res: dict) -> str:
    if not res:
        return ""
    if res.get("error"):
        return f" Daily statements were not made: {res['error']}"
    t = f" {res.get('made', 0)} daily statement(s) made in Odoo."
    if res.get("skipped_days"):
        t += f" Days with lines Odoo already had were left as they are: {', '.join(res['skipped_days'][:5])}."
    g = res.get("gap")
    if g:
        t += (f" Odoo marks {g['statement']} as not valid because the bank's balance before it is {yen(g['bank_start'])} "
              f"but Odoo's previous statement {g['prev_name']} ends at {yen(g['prev_end'])} (difference {yen(g['diff'])}). "
              "Something before that day is missing or different in Odoo.")
    return t


# -- matching ----------------------------------------------------------------
def open_bank_lines(journal_id: int) -> list[dict]:
    return odoo().search_read("account.bank.statement.line",
                              [["journal_id", "=", journal_id], ["is_reconciled", "=", False]],
                              ["date", "payment_ref", "amount", "partner_id", "move_id", "amount_residual"], order="date,id")


def open_items() -> list[dict]:
    """Open invoices/bills, plus payments made already that still wait for their bank/cash line."""
    return [dict(i) for i in _short_cached("open_items", _open_items)]


def _open_items() -> list[dict]:
    o = odoo()
    fields = ["partner_id", "move_id", "move_name", "ref", "date", "date_maturity", "amount_residual", "account_id", "name", "move_type"]
    items = o.search_read("account.move.line", [
        ["parent_state", "=", "posted"], ["reconciled", "=", False], ["amount_residual", "!=", 0],
        ["account_id.account_type", "in", ["asset_receivable", "liability_payable"]],
        ["account_id.reconcile", "=", True],
    ], fields, order="date,id")
    try:
        pays = o.search_read("account.move.line", [
            ["parent_state", "=", "posted"], ["reconciled", "=", False], ["amount_residual", "!=", 0],
            ["move_id.origin_payment_id", "!=", False], ["account_id.reconcile", "=", True],
            ["account_id.account_type", "not in", ["asset_receivable", "liability_payable"]],
        ], fields, order="date,id")
        for p in pays:
            p["is_payment"] = True
        items += pays
    except Exception as e:
        store.log("payment lines not loaded", str(e))
    return items


def partner_hints(texts: list[str], partners: dict[int, str], history: list[dict] | None = None) -> dict:
    """Description -> (partner_id, confidence). Uses saved aliases, then how Odoo's matched lines were booked,
    then asks the AI once for the rest."""
    hints = {}
    ask = []
    for t in set(texts):
        row = store.q1("SELECT * FROM aliases WHERE text=?", (norm(t),))
        g = None
        if row and not row["partner_id"]:
            continue            # asked before: no contact in this text
        if not row and history:
            g = learn.bank_guess(t, 1, history) or learn.bank_guess(t, -1, history)
        if row:
            hints[t] = (row["partner_id"], "high" if row["source"] == "you" else "medium")
        elif g and g.get("partner_id") in partners:
            hints[t] = (g["partner_id"], "high" if g["examples"] >= 2 else "medium")
        else:
            hit = _name_in_text(t, partners)
            if hit:
                hints[t] = (hit, "high")
            else:
                ask.append(t)
    key = store.get_setting("openai_api_key")
    if ask and key and partners:
        by_name = {v: k for k, v in partners.items()}
        try:
            got = ai.guess_partners(key, store.get_setting("openai_model", ai.DEFAULT_MODEL), ask, sorted(partners.values()))
        except Exception as e:
            store.log("partner guess failed", str(e))
            got = {}
        for t in ask:
            m = got.get(t)
            if m and m.get("partner") in by_name and m["confidence"] != "low":
                hints[t] = (by_name[m["partner"]], m["confidence"])
                store.ex("INSERT OR REPLACE INTO aliases(text,partner_id,partner_name,source) VALUES(?,?,?,?)",
                         (norm(t), by_name[m["partner"]], m["partner"], "ai"))
            elif got:   # the AI answered and found no contact: don't ask again on every page load
                store.ex("INSERT OR IGNORE INTO aliases(text,partner_id,partner_name,source) VALUES(?,?,?,?)",
                         (norm(t), None, None, "ai-none"))
    return hints


def _name_in_text(text: str, partners: dict[int, str]):
    t = norm(text)
    for pid, name in partners.items():
        n = norm(name)
        core = re.sub(r"\b(CO|LTD|CORP|CORPORATION|INC|KK|CO\.,|LTD\.)\b\.?|[.,()]", " ", n)
        core = re.sub(r"\s+", " ", core).strip()
        if len(core) >= 5 and core in t:
            return pid
    return None


# trip costs paid in cash (tolls, fuel): a driver's name in the text is no customer or vendor
TRIP_WORDS = re.compile(r"\b(TOLL|TOLLS|HIGHWAY|EXPRESSWAY|DIESEL|FUEL|GASOLINE|PETROL|ETC|ADBLUE|AD ?BLU|UREA)\b|高速|軽油|ガソリン|燃料|アドブルー")


def suggest(journal_id: int) -> list[dict]:
    """For each open bank line, the best set of open invoices/bills that it pays."""
    lines = open_bank_lines(journal_id)
    items = open_items()
    partners = {}
    for it in items:
        if it["partner_id"]:
            partners[it["partner_id"][0]] = it["partner_id"][1]
    try:
        history = learn.bank_history(journal_id)
    except Exception as e:
        store.log("history load failed", str(e))
        history = []
    hints = partner_hints([l["payment_ref"] or "" for l in lines], partners, history) if lines else {}
    max_diff = float(store.get_setting("fee_tolerance", "1000") or 0)
    by_partner = defaultdict(list)
    for it in items:
        if it["partner_id"]:
            by_partner[it["partner_id"][0]].append(it)
    used: set[int] = set()
    results = []
    # lines whose payments were already made in step 1: those payments, nothing else
    try:
        pend = pending_suggestions(lines)
    except Exception as e:
        store.log("pending payments not read", str(e))
        pend = {}
    for p in pend.values():
        used.update(i["id"] for i in p["items"])
    # strongest first: lines with a partner hint, then the rest
    order = sorted(lines, key=lambda l: (0 if hints.get(l["payment_ref"] or "") else 1, l["date"]))
    for l in order:
        if l["id"] in pend:
            results.append({"line": l, "partner_hint": None, "partner_conf": None, "suggestion": pend[l["id"]], "candidates": []})
            continue
        amt = rnd(l["amount"], 2)
        hint = hints.get(l["payment_ref"] or "")
        text = l["payment_ref"] or ""
        # a trip line (container number or toll): a driver's name is no customer/vendor, only invoice numbers count
        trip = amt < 0 and not l["partner_id"] and (bool(containers(text)) or bool(TRIP_WORDS.search(norm(text))))
        if trip:
            hint = None
        pid = l["partner_id"][0] if l["partner_id"] else (hint[0] if hint else None)
        conf_partner = "high" if l["partner_id"] else (hint[1] if hint else None)
        ldate = date.fromisoformat(l["date"])
        age = lambda i: abs((ldate - date.fromisoformat(i["date"])).days)
        sug = None
        pool = [i for i in (by_partner.get(pid, []) if pid else []) if i["id"] not in used and _same_side(i, amt)]
        refs = _refs_in(l["payment_ref"] or "", items)
        # 1. invoice number written in the bank text
        ref_hits = [i for i in refs if i["id"] not in used and _same_side(i, amt)]
        if ref_hits and abs(rnd(sum(i["amount_residual"] for i in ref_hits), 2) - amt) < 0.5:
            sug = _mk(ref_hits, amt, "high", "Invoice number is in the bank text and the amount is exact.")
        # 1b. a payment already in Odoo (not matched to any bank/cash line yet) with this amount: use it, never pay twice
        if not sug:
            pays = [i for i in items if i.get("is_payment") and i["id"] not in used and _same_side(i, amt)
                    and abs(i["amount_residual"] - amt) < 0.5 and age(i) <= 10
                    and (not pid or not i["partner_id"] or i["partner_id"][0] == pid)]
            if len(pays) == 1:
                same = bool(pid and pays[0]["partner_id"] and pays[0]["partner_id"][0] == pid)
                sug = _mk(pays, amt, "high" if same else "medium",
                          f"Payment {pays[0]['move_name']} is already in Odoo with this amount"
                          f"{' for this contact' if same else ''} and is not matched yet: match it, no new payment.")
        # 2. exact single amount, hinted partner
        if not sug and pool:
            exact = [i for i in pool if abs(i["amount_residual"] - amt) < 0.5]
            if exact:
                sug = _mk([exact[0]], amt, "high" if conf_partner == "high" else "medium",
                          "Same contact and exact amount" + (" (oldest of several)" if len(exact) > 1 else "") + ".")
        # 3. several invoices of that partner add up exactly (2-4 quickly, then up to 12 oldest first)
        if not sug and pool and len(pool) <= 25:
            combo = _combo(pool, amt, 0.5)
            if combo:
                sug = _mk(combo, amt, "high" if conf_partner == "high" else "medium",
                          f"{len(combo)} open items of this contact add up exactly.")
        if not sug and pool and len(pool) >= 2:
            srt = sorted(pool, key=lambda i: (i.get("date_maturity") or i["date"], i["id"]))[:40]
            for i in srt:
                i["rdate"] = i.get("rdate") or i["date"]
            combo = _exact_subset_items(srt, amt)
            if combo and len(combo) >= 2:
                sug = _mk(combo, amt, "medium", f"{len(combo)} open items of this contact add up exactly.")
        # 4. exact amount, any partner, only one candidate, and not months away: weak, check it
        if not sug and not trip:
            exact_any = [i for i in items if i["id"] not in used and _same_side(i, amt) and abs(i["amount_residual"] - amt) < 0.5
                         and age(i) <= 60]
            if len(exact_any) == 1:
                sug = _mk(exact_any, amt, "low", "Weak: only the amount fits (no contact or reference in the text). Check it.")
        # 5. received less than invoiced (bank fee deducted by the customer)
        if not sug and pool and max_diff > 0 and amt > 0 and conf_partner == "high":
            near = [i for i in pool if 0 < i["amount_residual"] - amt <= max_diff]
            combo = None if near else _combo(pool, amt, max_diff, short_only=True)
            pick = [min(near, key=lambda i: i["amount_residual"] - amt)] if near else combo
            if pick:
                sug = _mk(pick, amt, "low", "Customer paid a little less (probably the bank transfer fee).")
        # 6. part payment: the contact is known, the money covers the oldest open items in full and part of the next
        if not sug and pool and conf_partner == "high" and not trip:
            recent = [i for i in pool if age(i) <= 180 and i.get("move_type") != "entry"]   # no part payments of journal entries
            sug = _part_payment(recent, amt) if recent else None
            if sug:
                sug["confidence"] = "check"
        # anything months away from the line is weak
        if sug and any(age(i) > 180 for i in sug["items"]) and sug["confidence"] != "low":
            sug["confidence"] = "low"
            sug["why"] = "Weak: the open item is months older than this line. " + sug["why"]
        res = {"line": l, "partner_hint": partners.get(pid) if pid else None, "partner_conf": conf_partner, "suggestion": sug}
        if not sug and history:
            res["learned"] = learn.bank_guess(l["payment_ref"] or "", amt, history)
        if sug:
            used.update(i["id"] for i in sug["items"])
        res["candidates"] = sorted(pool, key=lambda i: abs(i["amount_residual"] - amt))[:8]
        results.append(res)
    # Japan's manual ledgers: a payment written there on the same day and amount backs the match up
    try:
        apply_ledgers(results, items, used)
    except Exception as e:
        store.log("ledger check on match failed", str(e))
    # several purchase receipts (e.g. highway toll tickets) paid together by one cash/bank line
    # (a weak amount-only guess gives way: its items are free for the receipt search)
    weak = [r for r in results if r["suggestion"] and r["suggestion"]["confidence"] == "low" and not r["suggestion"].get("ledger")]
    free = used - {i["id"] for r in weak for i in r["suggestion"]["items"]}
    try:
        groups = receipt_groups([r["line"] for r in results if (not r["suggestion"] or r in weak) and r["line"]["amount"] < 0], free)
    except Exception as e:
        store.log("receipt groups not searched", str(e))
        groups = {}
    taken = {i["id"] for g in groups.values() for i in g["items"]}
    for r in results:
        if r["line"]["id"] in groups and (not r["suggestion"] or r in weak):
            if r["suggestion"]:
                used.difference_update(i["id"] for i in r["suggestion"]["items"])
            r["suggestion"] = groups[r["line"]["id"]]
            used.update(i["id"] for i in r["suggestion"]["items"])
        elif r in weak and any(i["id"] in taken for i in r["suggestion"]["items"]):
            r["suggestion"] = None      # its receipt went to the line of the person who spent it
    # a single purchase receipt found another way (e.g. its number in the text) is also paid payment-first
    try:
        rids = {x["id"] for x in odoo().search_read("account.move.line", [["parent_state", "=", "posted"], ["reconciled", "=", False],
                                                       ["account_id.account_type", "=", "liability_payable"],
                                                       ["move_id.move_type", "=", "in_receipt"]], ["id"])}
        for r in results:
            s_ = r["suggestion"]
            if s_ and not s_.get("receipts") and not s_.get("parts") and abs(s_["difference"]) < 0.5 \
                    and all(i["id"] in rids for i in s_["items"]):
                s_["receipts"] = True
    except Exception as e:
        store.log("receipt check failed", str(e))
    # internal transfers for lines that pay no invoice
    try:
        xf = transfer_candidates(journal_id, [r["line"] for r in results if not r["suggestion"]])
    except Exception as e:
        store.log("transfer search failed", str(e))
        xf = {}
    for r in results:
        if not r["suggestion"] and r["line"]["id"] in xf:
            r["transfer"] = xf[r["line"]["id"]]
    results.sort(key=lambda r: (r["line"]["date"], r["line"]["id"]))
    return results


def _same_side(item, amt) -> bool:
    return (item["amount_residual"] > 0) == (amt > 0)


def _refs_in(text: str, items):
    t = norm(text).replace(" ", "")
    out = []
    for i in items:
        for r in (i.get("move_name"), i.get("ref")):
            r = norm(r or "").replace(" ", "")
            if len(r) >= 4 and r in t:
                out.append(i)
                break
    return out


def _combo(pool, amt, tol, short_only=False):
    pool = sorted(pool, key=lambda i: i["date"])
    for n in (2, 3, 4):
        for c in itertools.combinations(pool, n):
            s = rnd(sum(i["amount_residual"] for i in c), 2)
            diff = s - amt
            if (short_only and 0 < diff <= tol) or (not short_only and abs(diff) < tol):
                return list(c)
    return None


def _exact_subset(pool: list[dict], target: int, max_n: int = 12, budget: int = 200000):
    """First set of items (in pool order) whose amounts add up to target exactly, or None."""
    vals = [int(round(abs(i["amount_residual"]))) for i in pool]
    suffix = [0] * (len(vals) + 1)
    for k in range(len(vals) - 1, -1, -1):
        suffix[k] = suffix[k + 1] + vals[k]
    steps, pick = [0], []

    def dfs(k, left):
        steps[0] += 1
        if left == 0:
            return True
        if k >= len(vals) or len(pick) >= max_n or suffix[k] < left or steps[0] > budget:
            return False
        if vals[k] <= left:
            pick.append(k)
            if dfs(k + 1, left - vals[k]):
                return True
            pick.pop()
        return dfs(k + 1, left)
    return [pool[k] for k in pick] if dfs(0, target) else None


def _exact_subset_items(pool, amt):
    """Open items (same side) that add up to amt exactly, oldest first, up to 12 of them."""
    target = int(round(abs(amt)))
    if abs(abs(amt) - target) > 0.001:
        return None
    return _exact_subset([i for i in pool if abs(i["amount_residual"] - round(i["amount_residual"])) < 0.001], target)


def _part_payment(pool, amt):
    """Oldest first: whole items while the money lasts, the rest as a part payment of the next one."""
    left, pick, parts = abs(amt), [], {}
    for i in sorted(pool, key=lambda i: (i["date_maturity"] or i["date"], i["id"])):
        r = abs(i["amount_residual"])
        if left < 0.5:
            break
        pick.append(i)
        if r <= left + 0.4:
            left = rnd(left - r, 2)
        else:
            parts[i["id"]] = rnd(left, 2)
            left = 0
    if left >= 0.5:
        return None  # more money than is open: an advance, left for you
    if not parts:
        return _mk(pick, amt, "medium", f"Pays the {len(pick)} oldest open items of this contact exactly.") if len(pick) > 1 else None
    full = [i["move_name"] for i in pick if i["id"] not in parts]
    part = [i for i in pick if i["id"] in parts][0]
    why = (f"PART PAYMENT, oldest first: pays {', '.join(full)} in full and {yen(parts[part['id']])} of {part['move_name']}."
           if full else f"PART PAYMENT: {yen(parts[part['id']])} of {part['move_name']} ({yen(abs(part['amount_residual']))} open).")
    s = _mk(pick, amt, "medium", why)
    s["parts"] = parts
    s["total"] = rnd(sum(i["amount_residual"] for i in pick if i["id"] not in parts) + (1 if amt > 0 else -1) * parts[part["id"]], 2)
    s["difference"] = 0
    return s


def _mk(items, amt, conf, why):
    total = rnd(sum(i["amount_residual"] for i in items), 2)
    return {"items": items, "total": total, "difference": rnd(total - amt, 2), "confidence": conf, "why": why}


@guarded("line")
def reconcile(st_line_id: int, item_ids: list[int], fee_account_id: int | None = None, parts: dict | None = None,
              rest: dict | None = None) -> dict:
    """Match one bank line with open invoices/bills, the same way Odoo's reconcile screen does.

    The bank line's suspense line is replaced by one line per invoice (on the receivable/payable account),
    plus a line for any small difference on the bank fee account, then each pair is reconciled.
    Everything is checked again just before writing.
    """
    o = odoo()
    st = o.read("account.bank.statement.line", [st_line_id], ["is_reconciled", "amount", "move_id", "journal_id", "payment_ref"])[0]
    if st["is_reconciled"]:
        raise ValueError("This bank line is already matched in Odoo.")
    items = o.read("account.move.line", item_ids, ["amount_residual", "reconciled", "partner_id", "account_id", "move_name", "parent_state"])
    if len(items) != len(item_ids) or any(i["reconciled"] or i["parent_state"] != "posted" or not i["amount_residual"] for i in items):
        raise ValueError("One of the invoices was already paid or changed in Odoo. Refresh the suggestions.")
    amt = rnd(st["amount"], 2)
    parts = {int(k): abs(float(v)) for k, v in (parts or {}).items()}
    for i in items:  # part payment: only this much of the item is paid now
        if i["id"] in parts:
            if parts[i["id"]] <= 0 or parts[i["id"]] >= abs(i["amount_residual"]):
                raise ValueError(f"The part payment of {i['move_name']} no longer fits what is open in Odoo. Refresh the page.")
            i["amount_residual"] = parts[i["id"]] if i["amount_residual"] > 0 else -parts[i["id"]]
    total = rnd(sum(i["amount_residual"] for i in items), 2)
    diff = rnd(total - amt, 2)
    if any((i["amount_residual"] > 0) != (amt > 0) for i in items):
        raise ValueError("Money received can only pay customer invoices, and money paid out only vendor bills.")
    limit = float(store.get_setting("fee_tolerance", "1000") or 0)
    if rest:
        # a known part without a paper (e.g. a toll leg with no ticket) goes to its own cost account
        if abs(diff - rest["amount"]) >= 0.5 or amt >= 0:
            raise ValueError("The part without a ticket no longer fits this line. Refresh the page.")
        fee_account_id, limit = rest["account_id"], abs(amt)
    if abs(diff) >= 0.5:
        # never let a big gap disappear into bank fees: only a small difference (Settings > fee tolerance) may go there
        if abs(diff) > limit:
            raise ValueError(f"The picked items come to {yen(total)} but the line is {yen(amt)}: a difference of {yen(diff)}, "
                             f"more than the allowed {yen(limit)}. Nothing was changed. Pick the right items or match it in Odoo.")
        if not fee_account_id:
            raise ValueError(f"The amounts differ by {yen(diff)} and no account for the difference was found "
                             "(check the bank fee account code in Settings). Nothing was changed.")
    journal = o.read("account.journal", [st["journal_id"][0]], ["suspense_account_id"])[0]
    susp_acc = journal["suspense_account_id"][0]
    move_id = st["move_id"][0]
    mlines = o.search_read("account.move.line", [["move_id", "=", move_id]], ["account_id", "balance"])
    susp = [m for m in mlines if m["account_id"][0] == susp_acc]
    if len(susp) != 1:
        raise ValueError("This bank line has already been partly matched in Odoo. Finish it in Odoo.")
    partner_ids = {i["partner_id"][0] for i in items if i["partner_id"]}
    if len(partner_ids) == 1:
        o.write("account.bank.statement.line", [st_line_id], {"partner_id": partner_ids.pop()})
    # counterpart lines: each one clears one invoice; the last one absorbs a short payment if no fee line
    cmds = [[2, susp[0]["id"], 0]]
    for i in items:
        cmds.append([0, 0, {"account_id": i["account_id"][0], "partner_id": i["partner_id"][0] if i["partner_id"] else False,
                            "name": f"Payment {i['move_name']}", "balance": -i["amount_residual"]}])
    if abs(diff) >= 0.5:
        cmds.append([0, 0, {"account_id": fee_account_id, "balance": diff,
                            "name": rest["label"] if rest else f"Difference on {st['payment_ref'] or 'bank line'}"}])
    o.call("account.move", "button_draft", ids=[move_id])
    try:
        o.write("account.move", [move_id], {"line_ids": cmds})
        o.call("account.move", "action_post", ids=[move_id])
    except Exception:
        # put the bank line back as it was
        try:
            mv = o.read("account.move", [move_id], ["state"])[0]
            if mv["state"] == "draft":
                o.call("account.move", "action_post", ids=[move_id])
        except Exception:
            pass
        raise
    new_lines = o.search_read("account.move.line", [["move_id", "=", move_id], ["name", "=like", "Payment %"]],
                              ["id", "account_id", "partner_id", "balance", "name"])
    for i in items:
        mine = [n for n in new_lines if n["name"] == f"Payment {i['move_name']}" and abs(n["balance"] + i["amount_residual"]) < 0.5]
        if mine:
            o.call("account.move.line", "reconcile", ids=[mine[0]["id"], i["id"]])
            new_lines.remove(mine[0])
    done = o.read("account.bank.statement.line", [st_line_id], ["is_reconciled"])[0]["is_reconciled"]
    store.log("matched", {"bank_line": st_line_id, "text": st["payment_ref"], "amount": amt, "parts": parts or None,
                          "items": [i["move_name"] for i in items], "difference": diff, "fully_matched": done})
    return {"reconciled": done, "difference": diff}


def remember_alias(text: str, partner_id: int, name: str):
    store.ex("INSERT OR REPLACE INTO aliases(text,partner_id,partner_name,source) VALUES(?,?,?,?)", (norm(text), partner_id, name, "you"))


FEE_WORDS = ("ﾃｽｳﾘﾖｳ", "ﾃｽｳﾘｮｳ", "手数料")    # kept for old callers; use is_bank_fee()
_BANK_FEE_EN = re.compile(r"\b(BANK|TRANSFER|REMITTANCE|ATM|WIRE|SWIFT)\s*(FEE|FEES|CHARGE|CHARGES)\b"
                          r"|\bFEE\s*\(?(BANK|TRANSFER|ATM)\b|\bONLINE BANKING\b|\bINTERNET BANKING\b"
                          r"|\bBANK(ING)?\b.*\b(ACCOUNT|MONTHLY|SERVICE)\s*(FEE|FEES|CHARGE|CHARGES)\b"
                          r"|\b(ACCOUNT|MONTHLY|SERVICE)\s*(FEE|FEES|CHARGE|CHARGES)\b.*\bBANK(ING)?\b")
BANK_FEE_TICK_MAX = 5000      # a bank fee guess is only ticked for you up to this amount, on a bank journal
_BANK_FEE_JP = re.compile(r"^(振込)?手数料[\s\d,¥]*$|振込手数料|送金手数料|ATM手数料|支払機.*手数料|^テスウリ[ヨョ]ウ[\s\d,]*$|フリコミテスウリ|ビジネスダイレクト")


def is_bank_fee(text: str) -> bool:
    """Only real bank and ATM charges: 'Bank transfer fee', 振込手数料, 手数料 alone, online banking fee.
    Not every text with the word 'fee' (a registration fee or a penalty is a cost of its own)."""
    t = norm(text)
    return bool(_BANK_FEE_EN.search(t) or _BANK_FEE_JP.search(t.replace(" ", "")))


BLOCKED_TYPES = ("asset_receivable", "liability_payable", "asset_cash", "liability_credit_card", "off_balance")


def bookable(account_id: int | None, text: str, rd: dict | None = None) -> bool:
    """Can a bank/cash line be booked straight to this account? Never to receivable/payable, bank/cash, suspense or
    outstanding payment/receipt accounts (those need a real payment or invoice). The internal transfer account only
    for lines that say transfer/ATM."""
    if not account_id:
        return False
    rd = rd or ref_data()
    acc = rd["acc_by_id"].get(account_id)
    if not acc or acc["account_type"] in BLOCKED_TYPES:
        return False
    if account_id in blocked_ids(rd):
        return False
    xacc = None
    try:
        xacc = transfer_account()
    except Exception:
        pass
    if xacc and xacc["id"] == account_id:
        return looks_like_transfer(text)
    if acc.get("reconcile"):
        return False        # outstanding payments/receipts and other open-item accounts
    return True


def blocked_ids(rd: dict) -> set[int]:
    out = set()
    for j in rd["bank_journals"]:
        for k in ("suspense_account_id", "default_account_id"):
            if j.get(k):
                out.add(j[k][0])
    return out


def account_guess(text: str, rd: dict):
    """Account to offer for a bank line with no invoice: what you chose last time for the same text, or bank fees."""
    row = store.q1("SELECT account_id FROM account_memory WHERE text=?", (norm(text),))
    if row and row["account_id"] in rd["acc_by_id"] and bookable(row["account_id"], text, rd):
        return row["account_id"]
    if is_bank_fee(text) and not looks_like_transfer(text):  # ATM line with its fee is a transfer
        acc = rd["acc_by_code"].get(store.get_setting("fee_account_code", "620000"))
        return acc["id"] if acc else None
    return None


def purge_memory() -> int:
    """Forget remembered accounts that a bank line must never be booked to, and 'bank fee' for texts that are no
    bank fee. Returns how many were removed."""
    rd = ref_data()
    fee = rd["acc_by_code"].get(store.get_setting("fee_account_code", "620000"))
    n = 0
    for r in store.q("SELECT text, account_id FROM account_memory"):
        bad = not bookable(r["account_id"], r["text"], rd) or (fee and r["account_id"] == fee["id"] and not is_bank_fee(r["text"]))
        if bad:
            store.ex("DELETE FROM account_memory WHERE text=?", (r["text"],))
            n += 1
    if n:
        store.log("remembered accounts cleaned", {"removed": n})
    return n


@guarded("line")
def book_to_account(st_line_id: int, account_id: int, remember: bool = True) -> None:
    """For bank lines with no invoice or bill (bank fees, interest, transfers): book them straight to an account."""
    o = odoo()
    st = o.read("account.bank.statement.line", [st_line_id], ["is_reconciled", "amount", "move_id", "journal_id", "payment_ref"])[0]
    if st["is_reconciled"]:
        raise ValueError("This bank line is already matched in Odoo.")
    if not bookable(account_id, st["payment_ref"] or ""):
        acc = ref_data()["acc_by_id"].get(account_id, {})
        raise ValueError(f"A bank/cash line cannot be booked straight to {acc.get('code', '')} {acc.get('name', '')}: "
                         "that account needs a real payment, invoice or transfer. Pick the cost or income account.")
    journal = o.read("account.journal", [st["journal_id"][0]], ["suspense_account_id"])[0]
    move_id = st["move_id"][0]
    mlines = o.search_read("account.move.line", [["move_id", "=", move_id]], ["account_id", "balance"])
    susp = [m for m in mlines if m["account_id"][0] == journal["suspense_account_id"][0]]
    if len(susp) != 1:
        raise ValueError("This bank line has already been partly matched in Odoo. Finish it in Odoo.")
    fee = atm_fee(st["payment_ref"], st["amount"])
    xacc = transfer_account() if fee else None
    o.call("account.move", "button_draft", ids=[move_id])
    try:
        if fee and xacc and xacc["id"] == account_id:
            # ATM withdrawal that includes the ATM fee: the cash part goes to the transfer account, the fee to bank fees
            fee_acc = ref_data()["acc_by_code"].get(store.get_setting("fee_account_code", "620000"))
            if not fee_acc:
                raise ValueError("The bank fee account in Settings was not found in Odoo.")
            o.write("account.move", [move_id], {"line_ids": [
                [2, susp[0]["id"], 0],
                [0, 0, {"account_id": account_id, "name": st["payment_ref"], "balance": -st["amount"] - fee}],
                [0, 0, {"account_id": fee_acc["id"], "name": "ATM fee", "balance": fee}]]})
        else:
            o.write("account.move.line", [susp[0]["id"]], {"account_id": account_id})
    finally:
        o.call("account.move", "action_post", ids=[move_id])
    if remember:
        store.ex("INSERT OR REPLACE INTO account_memory(text, account_id) VALUES(?,?)", (norm(st["payment_ref"] or ""), account_id))
    store.log("booked to account", {"bank_line": st_line_id, "text": st["payment_ref"], "amount": st["amount"], "account_id": account_id})


def lines_for_document(move_id: int) -> dict:
    """Unmatched bank/cash lines that could be the payment of this posted bill or invoice."""
    o = odoo()
    mv = o.read("account.move", [move_id], ["state", "payment_state", "amount_residual", "move_type", "partner_id", "invoice_date", "ref",
                                            "name", "matched_payment_ids"])[0]
    out = {"move": mv, "candidates": [], "open_item": None, "mode": "bill", "payments": []}
    if mv["state"] != "posted" or mv["payment_state"] == "reversed":
        return out
    items = []
    if mv["amount_residual"] and mv["payment_state"] not in ("paid", "in_payment"):
        items = o.search_read("account.move.line", [["move_id", "=", move_id], ["reconciled", "=", False],
                                                     ["account_id.account_type", "in", ["asset_receivable", "liability_payable"]]],
                              ["id", "amount_residual"])
    if not items and mv.get("matched_payment_ids"):
        # paid by a payment that is not matched to its bank/cash line yet: offer the lines for the payment
        pays = o.read("account.payment", mv["matched_payment_ids"], ["name", "journal_id", "date", "move_id"])
        out["payments"] = pays
        pmoves = [p["move_id"][0] for p in pays if p["move_id"]]
        if pmoves:
            items = o.search_read("account.move.line", [["move_id", "in", pmoves], ["reconciled", "=", False], ["account_id.reconcile", "=", True],
                                                         ["account_id.account_type", "not in", ["asset_receivable", "liability_payable"]],
                                                         ["amount_residual", "!=", 0]], ["id", "amount_residual", "move_id"])
            out["mode"] = "payment"
    if not items:
        return out
    out["open_item"] = items[0]
    residual = rnd(sum(i["amount_residual"] for i in items), 2)
    rd = ref_data()
    jids = [j["id"] for j in rd["bank_journals"]]
    tol = float(store.get_setting("fee_tolerance", "1000") or 0)
    lo, hi = sorted([residual, residual - tol if residual > 0 else residual + tol])
    lines = o.search_read("account.bank.statement.line", [["journal_id", "in", jids], ["is_reconciled", "=", False],
                                                           ["amount", ">=", lo - 0.5], ["amount", "<=", hi + 0.5]],
                          ["date", "payment_ref", "amount", "journal_id", "partner_id"], limit=50, order="date")
    pname = mv["partner_id"][1] if mv["partner_id"] else ""
    pid = mv["partner_id"][0] if mv["partner_id"] else None
    hints = partner_hints([l["payment_ref"] or "" for l in lines], {pid: pname}) if (lines and pid) else {}
    from datetime import date
    d0 = date.fromisoformat(mv["invoice_date"]) if mv["invoice_date"] else None
    sp = spender(mv.get("ref") or "")
    for l in lines:
        diff = rnd(residual - l["amount"], 2)
        same_partner = (l["partner_id"] and l["partner_id"][0] == pid) or (hints.get(l["payment_ref"] or "", (None,))[0] == pid) \
            or bool(sp and sp & name_tokens(l["payment_ref"] or ""))     # the person who spent it is named in the cash line
        days = (date.fromisoformat(l["date"]) - d0).days if d0 else 0
        score = (3 if same_partner else 0) + (2 if abs(diff) < 0.5 else 0) + (1 if -15 <= days <= 90 else 0)
        if abs(diff) >= 0.5 and not same_partner:
            continue  # a short payment is only offered when the bank text names this contact
        out["candidates"].append({**l, "difference": diff, "same_partner": bool(same_partner), "days": days, "score": score})
    out["candidates"].sort(key=lambda c: (-c["score"], abs(c["days"])))
    return out


def leave_out_covered(sid: int) -> int:
    """Check every line against Odoo again and untick what Odoo has."""
    st = store.q1("SELECT * FROM statements WHERE id=?", (sid,))
    d = store.jload(st["data"], {})
    for l in d.get("lines", []):
        l.pop("user_set", None)
    res = auto_leave_out(d, st["journal_id"])
    store.ex("UPDATE statements SET data=? WHERE id=?", (store.jdump(d), sid))
    recheck(sid)
    return res["found"]


def sheets(d: dict) -> list[dict]:
    """Tabs of the original file, in order, with line counts and totals."""
    off = {l.get("sheet") for l in d.get("off_lines", [])}
    out, seen = [], {}
    for l in sorted(d.get("lines", []) + d.get("off_lines", []), key=lambda x: x.get("seq", 0)):
        name = l.get("sheet") or ""
        if name not in seen:
            seen[name] = {"name": name, "lines": 0, "total": 0.0, "first": None, "last": None,
                          "on": name not in off}
            out.append(seen[name])
        t = seen[name]
        t["lines"] += 1
        t["total"] = rnd(t["total"] + (l.get("amount") or 0), 2)
        if _DATE.match(l.get("date") or ""):
            t["first"] = min(t["first"] or l["date"], l["date"])
            t["last"] = max(t["last"] or l["date"], l["date"])
    return out if len(out) > 1 or (out and out[0]["name"]) else []


def set_sheets(d: dict, on: set[str]) -> bool:
    """Use only the chosen tabs. Lines of other tabs are kept aside, not deleted. Returns True if it changed."""
    every = sorted(d.get("lines", []) + d.get("off_lines", []), key=lambda x: x.get("seq", 0))
    new_lines = [l for l in every if (l.get("sheet") or "") in on]
    if len(new_lines) == len(d.get("lines", [])):
        return False
    d["lines"] = new_lines
    d["off_lines"] = [l for l in every if (l.get("sheet") or "") not in on]
    # opening and closing follow the chosen tabs when the rows carry balances
    if new_lines and new_lines[0].get("balance") is not None:
        d["opening_balance"] = rnd(new_lines[0]["balance"] - (new_lines[0].get("amount") or 0), 2)
    if new_lines and new_lines[-1].get("balance") is not None:
        d["closing_balance"] = new_lines[-1]["balance"]
    return True


# -- internal transfers (bank <-> cash, bank <-> bank) -------------------------------
XFER_WORDS = ("支払機", "ｼﾊﾗｲｷ", "ｶｰﾄﾞ", "ｹﾞﾝｷﾝ", "ﾋｷﾀﾞｼ", "ﾌﾘｶｴ", "振替", "引出", "現金", "預入", "ﾖﾃﾞﾝ", "ｱｽﾞｹｲﾚ")


def transfer_account() -> dict | None:
    """The company's internal (liquidity) transfer account, or the one set in Settings."""
    return _short_cached(("xacc", store.get_setting("transfer_account_code", "")), _transfer_account)


def _transfer_account() -> dict | None:
    rd = ref_data()
    code = store.get_setting("transfer_account_code", "")
    if code and code in rd["acc_by_code"]:
        return rd["acc_by_code"][code]
    tid = rd.get("company_transfer_account_id")
    return rd["acc_by_id"].get(tid) if tid else None


def atm_fee(text: str, amount: float) -> float:
    """ATM fee included in a cash withdrawal line (支払機 手数料２２０), 0 if none or it does not fit."""
    fee = jpbank.fee_in_text(text or "")
    limit = float(store.get_setting("fee_tolerance", "1000") or 0)
    if fee and amount < 0 and fee < -amount and fee <= limit:
        return float(fee)
    return 0.0


def _xfer_gap(a_amt: float, a_text: str, b_amt: float, b_text: str) -> float | None:
    """0 when two lines are the two sides of one transfer, the ATM fee when the bank side includes it, else None."""
    s = rnd(a_amt + b_amt, 2)
    if abs(s) < 0.5:
        return 0.0
    if (a_amt > 0) == (b_amt > 0) or abs(s) > 5000:
        return None         # same direction, or too far apart for any ATM fee: no need to read the texts
    for amt, text in ((a_amt, a_text), (b_amt, b_text)):
        fee = atm_fee(text, amt)
        if fee and abs(s + fee) < 0.5:
            return fee
    return None


_XFER_EN = re.compile(r"\b(INTERNAL TRANSFER|TRANSFER BETWEEN|OWN ACCOUNT|BANK TO CASH|CASH TO BANK|CASH FROM BANK|FROM BANK|TO BANK|"
                      r"WITHDRAWAL|WITHDRAWN|CASH WITHDRAW|CASH DEPOSIT|DEPOSITED TO|ATM)\b")


def looks_like_transfer(text: str) -> bool:
    """ATM, withdrawal, deposit or transfer between own accounts. Not 'Transfer to NAME' (a payment to someone)."""
    t = norm(text)
    if _XFER_EN.search(t):
        return True
    return any(norm(w) in t for w in XFER_WORDS)


def _xfer_text(text: str, rd: dict) -> bool:
    """Transfer wording, or the name of one of our banks (e.g. 'Cash from Musashino')."""
    if looks_like_transfer(text):
        return True
    t = norm(text)
    for j in rd["bank_journals"]:
        if j.get("type") == "bank":
            words = [w for w in re.findall(r"[A-Z]{5,}", norm(j["name"])) if w not in ("BANK", "ACCOUNT")]
            if any(w in t for w in words):
                return True
    return False


def transfer_candidates(journal_id: int, lines: list[dict]) -> dict:
    """For bank/cash lines of this journal: the other side of an internal transfer, if one is in Odoo.

    Other side = an unmatched line in another bank/cash journal with the opposite amount within 3 days,
    or an open line on the transfer account (the other side was already booked as a transfer)."""
    acc = transfer_account()
    rd = ref_data()
    others = [j["id"] for j in rd["bank_journals"] if j["id"] != journal_id]
    if not lines:
        return {}
    dates = [l["date"] for l in lines]
    lo = (date.fromisoformat(min(dates)) - timedelta(days=3)).isoformat()
    hi = (date.fromisoformat(max(dates)) + timedelta(days=3)).isoformat()
    o = odoo()
    other_lines = o.search_read("account.bank.statement.line", [["journal_id", "in", others], ["is_reconciled", "=", False],
                                                                 ["date", ">=", lo], ["date", "<=", hi]],
                                ["date", "payment_ref", "amount", "journal_id"]) if others else []
    open_xfer = o.search_read("account.move.line", [["account_id", "=", acc["id"]], ["reconciled", "=", False],
                                                    ["parent_state", "=", "posted"], ["date", ">=", lo], ["date", "<=", hi]],
                              ["date", "name", "balance", "journal_id", "move_name"]) if acc and acc["reconcile"] else []
    used: set = set()
    out = {}
    for l in sorted(lines, key=lambda x: 0 if looks_like_transfer(x["payment_ref"] or "") else 1):
        d0 = date.fromisoformat(l["date"])
        best = None
        for c in other_lines:
            key = ("line", c["id"])
            if key in used or _xfer_gap(l["amount"], l["payment_ref"], c["amount"], c["payment_ref"]) is None:
                continue
            if not (_xfer_text(l["payment_ref"] or "", rd) and _xfer_text(c["payment_ref"] or "", rd)):
                continue        # both sides must say ATM / transfer / withdrawal; an amount alone proves nothing
            gap = abs((date.fromisoformat(c["date"]) - d0).days)
            if gap > 3:
                continue
            score = (2 if looks_like_transfer(l["payment_ref"] or "") or looks_like_transfer(c["payment_ref"] or "") else 0) + (3 - gap)
            if not best or score > best["score"]:
                best = {"kind": "line", "id": c["id"], "date": c["date"], "text": c["payment_ref"], "journal": c["journal_id"][1],
                        "amount": c["amount"], "score": score, "gap": gap,
                        "fee": _xfer_gap(l["amount"], l["payment_ref"], c["amount"], c["payment_ref"])}
        for a in open_xfer:
            key = ("aml", a["id"])
            # bank line booked to the transfer account has balance = -amount of the money that moved in that journal
            fee = atm_fee(l["payment_ref"], l["amount"])
            if key in used or abs(a["balance"] - (l["amount"] + fee)) >= 0.5 or not looks_like_transfer(l["payment_ref"] or ""):
                continue
            gap = abs((date.fromisoformat(a["date"]) - d0).days)
            if gap > 3:
                continue
            score = 1 + (3 - gap) + (2 if looks_like_transfer(l["payment_ref"] or "") else 0)
            if not best or score > best["score"]:
                best = {"kind": "aml", "id": a["id"], "date": a["date"], "text": a["name"], "journal": a["journal_id"][1],
                        "amount": -a["balance"], "score": score, "gap": gap, "fee": fee}
        if best:
            used.add((best["kind"], best["id"]))
            best["confidence"] = "high" if best["score"] >= 4 else "medium"
            out[l["id"]] = best
    return out


@guarded("line")
def reconcile_transfer(line_id: int, other: str) -> None:
    """Book both sides of an internal transfer to the transfer account and match them together."""
    acc = transfer_account()
    if not acc:
        raise ValueError("No internal transfer account found. Set one in Settings.")
    if not acc["reconcile"]:
        raise ValueError(f"The account {acc['code']} {acc['name']} does not allow matching. Tick 'Allow Reconciliation' on it in Odoo.")
    kind, oid = other.split(":")
    oid = int(oid)
    o = odoo()
    a = o.read("account.bank.statement.line", [line_id], ["amount", "is_reconciled", "move_id", "payment_ref"])[0]
    if a["is_reconciled"]:
        raise ValueError("This line is already matched in Odoo.")
    if kind == "line":
        b = o.read("account.bank.statement.line", [oid], ["amount", "is_reconciled", "move_id", "payment_ref"])[0]
        if b["is_reconciled"] or _xfer_gap(a["amount"], a["payment_ref"], b["amount"], b["payment_ref"]) is None:
            raise ValueError("The other side changed in Odoo. Refresh the page.")
    else:
        b_aml = o.read("account.move.line", [oid], ["balance", "reconciled", "account_id"])[0]
        if b_aml["reconciled"] or abs(b_aml["balance"] - (a["amount"] + atm_fee(a["payment_ref"], a["amount"]))) >= 0.5:
            raise ValueError("The other side changed in Odoo. Refresh the page.")
    # only remember the bank text for the transfer account when the text itself says transfer (ATM, ﾌﾘｶｴ...),
    # so a pair found by amount alone does not teach the dashboard that e.g. a person's name means 'transfer'
    book_to_account(line_id, acc["id"], remember=looks_like_transfer(a["payment_ref"] or ""))
    a_aml = o.search_read("account.move.line", [["move_id", "=", a["move_id"][0]], ["account_id", "=", acc["id"]]], ["id"])[0]["id"]
    if kind == "line":
        book_to_account(oid, acc["id"], remember=looks_like_transfer(b["payment_ref"] or ""))
        b_aml_id = o.search_read("account.move.line", [["move_id", "=", b["move_id"][0]], ["account_id", "=", acc["id"]]], ["id"])[0]["id"]
    else:
        b_aml_id = oid
    o.call("account.move.line", "reconcile", ids=[a_aml, b_aml_id])
    store.log("internal transfer", {"line": line_id, "text": a["payment_ref"], "amount": a["amount"], "other": other})


# -- statement chain: older lines that were never put into an Odoo statement ------------------
def chain_gaps(journal_id: int) -> list[dict]:
    """Runs of posted lines with no statement, with the balances around them.

    A run "joins" when the previous statement's closing balance plus the run's lines equals the next
    statement's opening balance; only those are safe to group (Odoo then marks the chain valid)."""
    o = odoo()
    sts = o.search_read("account.bank.statement", [["journal_id", "=", journal_id], ["first_line_index", "!=", False]],
                        ["name", "balance_start", "balance_end_real", "first_line_index"], order="first_line_index")
    in_st = o.search_read("account.bank.statement.line", [["journal_id", "=", journal_id], ["statement_id", "!=", False]],
                          ["statement_id", "internal_index"])
    last_idx = defaultdict(str)
    for l in in_st:
        sid = l["statement_id"][0]
        last_idx[sid] = max(last_idx[sid], l["internal_index"] or "")
    loose = o.search_read("account.bank.statement.line", [["journal_id", "=", journal_id], ["statement_id", "=", False],
                                                          ["state", "=", "posted"]],
                          ["date", "amount", "internal_index"], order="internal_index")
    if not loose:
        return []
    gaps: dict = {}
    for l in loose:
        i = l["internal_index"] or ""
        nxt = next((s for s in sts if s["first_line_index"] > i), None)
        prv = next((s for s in reversed(sts) if s["first_line_index"] < i), None)
        key = nxt["id"] if nxt else "end"
        g = gaps.setdefault(key, {"next": nxt, "prev": prv, "lines": [], "inside": 0})
        if prv and last_idx[prv["id"]] > i:
            g["inside"] += 1  # sits between lines of an existing statement: not safe
        g["lines"].append(l)
    out = []
    for key, g in gaps.items():
        lines = g["lines"]
        start = g["prev"]["balance_end_real"] if g["prev"] else 0.0
        end = rnd(start + sum(l["amount"] for l in lines), 2)
        target = g["next"]["balance_start"] if g["next"] else None
        joins = not g["inside"] and (target is None or abs(end - target) < 0.5)
        out.append({"key": key, "first": lines[0]["date"], "last": lines[-1]["date"], "count": len(lines),
                    "start": start, "end": end, "target": target, "diff": rnd(end - target, 2) if target is not None else 0,
                    "prev": g["prev"]["name"] if g["prev"] else None, "next": g["next"]["name"] if g["next"] else None,
                    "inside": g["inside"], "joins": joins, "ids": [l["id"] for l in lines]})
    return sorted(out, key=lambda g: g["first"])


def fill_gap(journal_id: int, key: str, name: str = "Statement") -> dict:
    """Group one joining run into one statement per day, chained from the previous statement's closing balance."""
    gap = next((g for g in chain_gaps(journal_id) if str(g["key"]) == str(key)), None)
    if not gap:
        raise ValueError("Nothing to group here any more. Check again.")
    if not gap["joins"]:
        raise ValueError(f"These lines do not add up to the next statement's opening balance (difference {yen(gap['diff'])}). Nothing was changed.")
    o = odoo()
    lines = o.read("account.bank.statement.line", gap["ids"], ["date", "amount", "internal_index", "statement_id", "state"])
    lines.sort(key=lambda l: l["internal_index"] or "")
    if any(l["statement_id"] or l["state"] != "posted" for l in lines):
        raise ValueError("Some of these lines changed in Odoo meanwhile. Check again.")
    bal, made, day_rows = gap["start"], [], []

    def flush():
        nonlocal bal
        if not day_rows:
            return
        start = bal
        bal = rnd(bal + sum(r["amount"] for r in day_rows), 2)
        made.append(o.create("account.bank.statement", [{
            "name": f"{name} {day_rows[0]['date']}", "journal_id": journal_id, "line_ids": [[6, 0, [r["id"] for r in day_rows]]],
            "balance_start": start, "balance_end_real": bal}])[0])
        day_rows.clear()
    for l in lines:
        if day_rows and l["date"] != day_rows[0]["date"]:
            flush()
        day_rows.append(l)
    flush()
    res = {"made": len(made), "lines": len(lines), "first": gap["first"], "last": gap["last"]}
    if gap["next"]:
        nxt = o.search_read("account.bank.statement", [["journal_id", "=", journal_id], ["name", "=", gap["next"]]], ["is_valid"], limit=1)
        res["next_valid"] = bool(nxt and nxt[0]["is_valid"])
    store.log("statement gap grouped", {"journal": journal_id, **res})
    return res


# -- purchase receipts: paid already, settle them from the bank or cash book ----------------------
def clear_payment(info: dict) -> dict | None:
    """The one bank/cash line that is clearly this receipt's payment: exact amount, within 7 days, and either the
    contact is named in the line or no other line has that amount in the window."""
    exact = [c for c in info.get("candidates", []) if abs(c["difference"]) < 0.5 and -7 <= c["days"] <= 7]
    named = [c for c in exact if c["same_partner"]]
    if len(named) == 1:
        return named[0]
    if len(exact) == 1 and not named:
        return exact[0]
    return None


@guarded("doc")
def pay_document(doc_id: int, line_id: int) -> dict:
    """Match a posted bill/receipt with one bank or cash line (a bank fee difference goes to the fee account)."""
    doc = store.q1("SELECT * FROM documents WHERE id=?", (doc_id,))
    info = lines_for_document(doc["odoo_id"])
    if not info["open_item"]:
        raise ValueError("This entry is already paid in Odoo.")
    cand = [c for c in info["candidates"] if c["id"] == line_id]
    if not cand:
        raise ValueError("That bank line is no longer available. Refresh the page.")
    rd = ref_data()
    fee = rd["acc_by_code"].get(store.get_setting("fee_account_code", "620000"))
    c = cand[0]
    item = info["open_item"]["id"]
    if info["mode"] == "bill":
        # step 1 of 2: only the payment (in the journal of that line, on its date). Matching is a second, separate step.
        p = create_payment(doc["odoo_id"], c["journal_id"][0], c["date"])
        store.ex("INSERT OR REPLACE INTO pending_pay(line_id, items, payments, rest, rest_account, fee, at) VALUES(?,?,?,?,?,?,?)",
                 (line_id, store.jdump([p["item"]]), store.jdump([p["payment"]["name"]]), 0, None, 1, store.now()))
        return {"line": c, "created": p["payment"], "difference": 0}
    r = reconcile(line_id, [item], fee["id"] if fee else None)
    store.ex("DELETE FROM pending_pay WHERE line_id=?", (line_id,))
    if c["payment_ref"] and info["move"]["partner_id"]:
        remember_alias(c["payment_ref"], info["move"]["partner_id"][0], info["move"]["partner_id"][1])
    store.ex("UPDATE documents SET paid_line=? WHERE id=?", (line_id, doc_id))
    return {"line": c, "difference": r["difference"]}


def create_payment(move_id: int, journal_id: int, pay_date: str | None = None, amount: float | None = None) -> dict:
    """Register the payment of a posted bill/receipt in a bank or cash journal (Odoo's Register Payment).
    Returns the payment and its open line on the outstanding account, which the bank/cash line is matched with."""
    o = odoo()
    ctx = {"active_model": "account.move", "active_ids": [move_id]}
    vals = {"journal_id": journal_id}
    if pay_date:
        vals["payment_date"] = pay_date
    if amount:
        vals["amount"] = abs(amount)      # part payment: the rest stays open on the bill/invoice
    wid = o.call("account.payment.register", "create", vals_list=[vals], context=ctx)
    o.call("account.payment.register", "action_create_payments", ids=wid, context=ctx)
    mv = o.read("account.move", [move_id], ["matched_payment_ids", "name"])[0]
    pays = o.read("account.payment", mv["matched_payment_ids"], ["name", "journal_id", "move_id", "date"]) if mv["matched_payment_ids"] else []
    pay = next((p for p in sorted(pays, key=lambda p: -p["id"]) if p["journal_id"][0] == journal_id), None)
    if not pay or not pay["move_id"]:
        raise ValueError("Odoo made the payment without an entry; match it in Odoo's bank reconciliation.")
    item = o.search_read("account.move.line", [["move_id", "=", pay["move_id"][0]], ["reconciled", "=", False], ["account_id.reconcile", "=", True],
                                                ["account_id.account_type", "not in", ["asset_receivable", "liability_payable"]]], ["id"])
    if not item:
        raise ValueError(f"Payment {pay['name']} has no open line to match with the bank/cash line.")
    store.log("payment created", {"move": mv["name"], "payment": pay["name"], "journal": pay["journal_id"][1], "date": pay["date"]})
    return {"payment": pay, "item": item[0]["id"]}


def auto_pay_receipt(doc_id: int) -> str:
    """After a purchase receipt is posted: settle it with its bank/cash line when one clearly fits.
    Returns a sentence for the user."""
    doc = store.q1("SELECT * FROM documents WHERE id=?", (doc_id,))
    d = store.jload(doc["data"], {})
    if d.get("doc_type") != "in_receipt" or not doc["odoo_id"] or store.get_setting("auto_pay_receipts", "0") != "1":
        return ""
    info = lines_for_document(doc["odoo_id"])
    if not info["open_item"]:
        return ""
    c = clear_payment(info)
    if c:
        try:
            booked = booked_lines_for(doc["odoo_id"])
        except Exception:
            booked = []
        if booked:
            return (" Not paid automatically: a cash/bank line that may already carry this cost is booked straight to a "
                    f"cost account ({booked_text(booked)}). Check it before paying.")
    if not c:
        n = len(info["candidates"])
        return (f" {n} bank/cash line(s) could be its payment: pick one on the receipt." if n else
                " No bank or cash line has this amount yet: say on the receipt whether it was paid in cash or from the bank.")
    pay_document(doc_id, c["id"])
    return f" Paid from {c['journal_id'][1]}: matched with “{c['payment_ref']}” of {c['date']}."


@guarded("doc")
def record_payment(doc_id: int, journal_id: int, pay_date: str | None = None, force: bool = False) -> dict:
    """No bank/cash line for it yet: create the payment now in the chosen journal. It waits on Odoo's outstanding
    account and is matched when the statement or cash book line arrives (the Match page offers it)."""
    doc = store.q1("SELECT * FROM documents WHERE id=?", (doc_id,))
    rd = ref_data()
    if journal_id not in {j["id"] for j in rd["bank_journals"]}:
        raise ValueError("Pick a bank or cash journal.")
    info = lines_for_document(doc["odoo_id"])
    if not info["open_item"] or info["mode"] != "bill":
        raise ValueError("This entry already has its payment in Odoo.")
    if not force:
        booked = booked_lines_for(doc["odoo_id"])
        if booked:
            raise ValueError("Not recorded, so the cost is not counted twice: a bank/cash line that may already carry "
                             f"this cost is booked straight to a cost account ({booked_text(booked)}). If it is a different "
                             "cost, tick “Not the same cost” and record again.")
    return create_payment(doc["odoo_id"], journal_id, pay_date)


# -- several receipts paid by one cash/bank line ----------------------------------------------------
NAME_STOP = {
    "THE", "AND", "FOR", "FROM", "WITH", "PAID", "PAY", "PAYMENT", "CASH", "BANK", "FEE", "FEES", "TOLL", "TOLLS",
    "HIGHWAY", "EXPRESSWAY", "ROAD", "NEXCO", "ETC", "RECEIPT", "TICKET", "TRIP", "ROUND", "ONE", "WAY", "RETURN",
    "CONTAINER", "TRUCK", "TRAILER", "FUEL", "PARKING", "TRANSPORT", "DRIVER", "LTD", "INC", "CORP", "YEN", "JPY",
    "EAST", "WEST", "CENTRAL", "JAPAN", "COMPANY", "TOTAL", "TAX", "INCL", "IC", "JCT", "TO", "VIA", "AT", "IN", "OF",
    "SPENT",
}
_SPENT = re.compile(r"SPENT BY ([A-Z][A-Z .'-]{1,40})")


def spender(text: str) -> set[str]:
    """Name words of the person who spent the money ('spent by NASIR' in a receipt's Odoo reference)."""
    m = _SPENT.search(norm(text))
    return {w for w in re.findall(r"[A-Z]{3,}", m.group(1))} if m else set()
_CONT = re.compile(r"\b[A-Z]{4}\d{7}\b")


_CONT_LOOSE = re.compile(r"\b([A-Z]{4})[ \-]?(\d{6})[ \-]?(\d)\b")


def containers(text: str) -> set[str]:
    """Container numbers in a text (4 letters + 7 digits, also when OCR put a space or dash inside)."""
    return {a + b + c for a, b, c in _CONT_LOOSE.findall(norm(text))}


def one_off(a: str, b: str) -> bool:
    """Two container numbers that differ in exactly one character (an OCR slip: TILU/TLLU, ...7434/...7437)."""
    return len(a) == len(b) and sum(x != y for x, y in zip(a, b)) == 1


def name_tokens(text: str) -> set[str]:
    """Words that can tie a receipt to a cash line: people's names, places, container numbers."""
    t = norm(text)
    toks = {w for w in re.findall(r"[A-Z]{3,}", _CONT_LOOSE.sub(" ", t)) if w not in NAME_STOP}
    return toks | containers(t)


def _receipt_pool(used: set[int]) -> list[dict]:
    """Open purchase receipts in Odoo, each with its date and the words on it (reference and line texts)."""
    return [dict(i) for i in _short_cached("receipts", _receipt_pool_all) if i["id"] not in used]


def _receipt_pool_all() -> list[dict]:
    used: set[int] = set()
    o = odoo()
    fields = ["partner_id", "move_id", "move_name", "ref", "date", "date_maturity", "amount_residual", "account_id", "name"]
    items = o.search_read("account.move.line", [
        ["parent_state", "=", "posted"], ["reconciled", "=", False], ["amount_residual", "!=", 0],
        ["account_id.account_type", "=", "liability_payable"], ["move_id.move_type", "=", "in_receipt"],
    ], fields, order="date,id")
    items = [i for i in items if i["id"] not in used and i["amount_residual"] < 0]
    if not items:
        return []
    mids = sorted({i["move_id"][0] for i in items})
    moves = {m["id"]: m for m in o.read("account.move", mids, ["invoice_date", "ref", "date"])}
    texts, accs = defaultdict(list), defaultdict(list)
    for l in o.search_read("account.move.line", [["move_id", "in", mids], ["display_type", "=", "product"]], ["move_id", "name", "account_id"]):
        texts[l["move_id"][0]].append(l["name"] or "")
        if l["account_id"]:
            accs[l["move_id"][0]].append(tuple(l["account_id"]))
    for i in items:
        i["cost_account"] = Counter(accs[i["move_id"][0]]).most_common(1)[0][0] if accs[i["move_id"][0]] else None
        m = moves.get(i["move_id"][0], {})
        i["rdate"] = m.get("invoice_date") or m.get("date") or i["date"]
        i["text"] = " ".join([m.get("ref") or "", *texts[i["move_id"][0]]])
        i["tokens"] = name_tokens(i["text"])
        i["spender"] = spender(m.get("ref") or "")
    return items


PLACE_WORDS = {
    "UFI", "TRD", "TRADING", "SHIPPING", "INTERNATIONAL", "MOTORS", "AUTO", "YARD", "PORT", "TERMINAL", "PIER", "BERTH",
    "YOKOHAMA", "MENZAI", "KAZO", "TOKYO", "KAWASAKI", "OSAKA", "NAGOYA", "KOBE", "CHIBA", "SAITAMA", "HONMOKU",
    "DAIKOKU", "MINATOMIRAI", "HANEDA", "NARITA", "SHINAGAWA", "OHI", "AOMI", "KUKI", "HANYU", "GYODA", "IWATSUKI",
    "URAWA", "OMIYA", "KAWAGUCHI", "MINAMI", "KITA", "HIGASHI", "NISHI", "NORTH", "SOUTH", "EXIT", "ENTRANCE",
    "ONEWAY", "BACK", "EMPTY", "LOADED", "PICKUP", "DROP", "DELIVERY",
}


def _names(tokens: set[str], generic: set[str]) -> set[str]:
    return {t for t in tokens if t not in PLACE_WORDS and t not in generic and not _CONT.fullmatch(t)}


def _best_subset(cands: list[tuple[dict, int]], target: int, max_n: int = 8, budget: int = 150000, min_n: int = 2):
    """Receipts adding up to target exactly with the smallest total date gap.
    Returns (total gap, items, alternatives with the same gap) or None."""
    if target == 0:
        return 0, [], []
    cands = sorted(cands, key=lambda c: (abs(c[1]), c[0]["id"]))
    vals = [int(round(abs(i["amount_residual"]))) for i, _ in cands]
    gaps = [abs(g) for _, g in cands]
    suffix = [0] * (len(vals) + 1)
    for k in range(len(vals) - 1, -1, -1):
        suffix[k] = suffix[k + 1] + vals[k]
    best = {"cost": None, "picks": []}
    steps = [0]
    pick: list[int] = []

    def dfs(k, left, cost):
        steps[0] += 1
        if steps[0] > budget:
            return
        if left == 0:
            if len(pick) < min_n:
                return
            if best["cost"] is None or cost < best["cost"]:
                best.update(cost=cost, picks=[list(pick)])
            elif cost == best["cost"] and len(best["picks"]) < 4:
                best["picks"].append(list(pick))
            return
        if k >= len(vals) or len(pick) >= max_n or suffix[k] < left:
            return
        if best["cost"] is not None and cost > best["cost"]:
            return
        if vals[k] <= left:
            pick.append(k)
            dfs(k + 1, left - vals[k], cost + gaps[k])
            pick.pop()
        dfs(k + 1, left, cost)
    dfs(0, target, 0)
    if best["cost"] is None:
        return None
    sets = [[cands[k][0] for k in p] for p in best["picks"]]
    # sets that only swap tickets of the same amount and date are the same thing in the books
    sig = lambda items: tuple(sorted((int(round(abs(i["amount_residual"]))), i["rdate"]) for i in items))
    alts = [x for x in sets[1:] if sig(x) != sig(sets[0])]
    return best["cost"], sets[0], alts


def receipt_groups(lines: list[dict], used: set[int], before: int = 1, after: int = 3,
                   cont_before: int = 3, cont_after: int = 5) -> dict:
    """Purchase receipts (e.g. toll tickets) that together make up one cash/bank payment.

    1. Tickets that carry the line's container number go first (dated 3 days before to 5 after the line).
    2. The rest is filled up from tickets with the same driver, 1 day before to 3 days after, that carry no
       container number. A ticket with container X never goes to a line for container Y.
    3. Lines with no container use name and date only.
    Place and company words do not count. Tickets are shared out over all lines together: container lines first,
    then the closest dates. Only a group made wholly of container tickets is ticked for you; others are 'check'."""
    if not lines:
        return {}
    pool = _receipt_pool(used)
    if not pool:
        return {}
    freq = Counter(t for i in pool for t in i["tokens"] if not _CONT.fullmatch(t))
    generic = {t for t, n in freq.items() if len(pool) >= 6 and n > 0.6 * len(pool)}
    for i in pool:
        i["conts"] = containers(i["text"])
        i["names"] = _names(i["tokens"], generic)
    info = {}
    line_conts = set().union(*(containers(l["payment_ref"] or "") for l in lines)) if lines else set()
    for l in lines:
        target = int(round(abs(l["amount"])))
        if target <= 0 or abs(abs(l["amount"]) - target) > 0.001:
            continue
        text = l["payment_ref"] or ""
        names, conts = _names(name_tokens(text), generic), containers(text)
        if not names and not conts:
            continue
        ld = date.fromisoformat(l["date"])
        by_cont, by_name = [], []
        for i in pool:
            gap = (date.fromisoformat(i["rdate"]) - ld).days
            if i["conts"]:
                if conts & i["conts"] and -cont_before <= gap <= cont_after:
                    by_cont.append((i, gap))
                elif (-before <= gap <= after and names & i["names"] and not (i["conts"] & line_conts)
                      and any(one_off(a, b) for a in conts for b in i["conts"])):
                    i.setdefault("ocr_slip", {})[l["id"]] = True    # container misread by one character
                    by_cont.append((i, gap))
                continue        # a ticket with a container only goes to a line for that container
            if i.get("spender"):
                # a receipt with the spender's name: paid back or advanced in cash, up to a week either way
                if -7 <= gap <= 7 and names & i["spender"]:
                    by_name.append((i, gap))
            elif -before <= gap <= after and names & i["names"]:
                by_name.append((i, gap))
        if by_cont or len(by_name) >= 2 or any(i.get("spender") for i, _ in by_name):
            info[l["id"]] = {"line": l, "target": target, "by_cont": by_cont, "by_name": by_name, "names": names, "conts": conts}

    def plan(x, taken):
        bc = [(i, g) for i, g in x["by_cont"] if i["id"] not in taken]
        bn = [(i, g) for i, g in x["by_name"] if i["id"] not in taken]
        total_c = sum(int(round(abs(i["amount_residual"]))) for i, _ in bc)
        if bc and total_c > x["target"]:
            r = _best_subset(bc, x["target"], min_n=1)       # more container tickets than money: the best of them
            return (r[0], r[1], r[2], len(r[1]), 0) if r else None
        rest = x["target"] - total_c
        cost_c = sum(abs(g) for _, g in bc)
        if rest == 0 and bc:
            return cost_c, [i for i, _ in bc], [], len(bc), 0
        r = _best_subset(bn, rest, min_n=1 if bc or any(i.get("spender") for i, _ in bn) else 2)
        if r and len(r[1]) == 1 and not bc and not r[1][0].get("spender"):
            r = None        # one ticket alone by a name is too weak; a receipt marked 'spent by' is not
        if r:
            return cost_c + r[0], [i for i, _ in bc] + r[1], [[i for i, _ in bc] + a for a in r[2]], len(bc), 0
        if bc and 0 < rest <= x["target"] / 2:
            # one leg without a paper ticket (ETC or lost): pay the container tickets, the rest goes to the toll account
            return cost_c, [i for i, _ in bc], [], len(bc), rest
        return None

    taken: set[int] = set()
    out = {}
    while info:
        best_line, best = None, None
        for lid, x in list(info.items()):
            r = plan(x, taken)
            if not r:
                del info[lid]
                continue
            cost, found, alts, n_cont, rest = r
            key = (0 if n_cont else 1, 1 if rest else 0, cost / len(found), cost, x["line"]["date"], lid)
            if best is None or key < best[0]:
                best_line, best = lid, (key, r)
        if best_line is None:
            break
        x = info.pop(best_line)
        cost, found, alts, n_cont, rest = best[1]
        taken.update(i["id"] for i in found)
        d1, d2 = min(i["rdate"] for i in found), max(i["rdate"] for i in found)
        tie_names = sorted(set().union(*(x["names"] & i["names"] for i in found)))
        parts = []
        slips = [i for i in found if best_line in i.get("ocr_slip", {})]
        if n_cont:
            parts.append(f"{n_cont} with container {', '.join(sorted(x['conts']))}"
                         + (f", {len(slips)} of them read as {', '.join(sorted(set().union(*(i['conts'] for i in slips))))} (one character off, same driver and day)" if slips else ""))
        if len(found) > n_cont:
            parts.append(f"{len(found) - n_cont} {'spent by' if any(i.get('spender') for i in found) else 'with driver'} {', '.join(tie_names[:3])}")
        if rest:
            why = (f"{len(found)} purchase receipt{'s' if len(found) > 1 else ''} ({'; '.join(parts)}) cover "
                   f"{yen(x['target'] - rest)}, dated {d1}{' to ' + d2 if d2 != d1 else ''} (line {x['line']['date']}). "
                   f"No ticket for {yen(rest)} (e.g. ETC or a lost ticket): it is booked to the toll account.")
        else:
            why = (f"{len(found)} purchase receipt{'s' if len(found) > 1 else ''} add up exactly ({'; '.join(parts)}), "
                   f"dated {d1}{' to ' + d2 if d2 != d1 else ''} (line {x['line']['date']}).")
        if alts:
            why += " Other sets that fit as well: " + " | ".join(" + ".join(f"{i['move_name']} {i['rdate']}" for i in a) for a in alts[:3]) + "."
        conf = "high" if n_cont == len(found) and not alts and not rest and not slips else "check"
        if conf == "check":
            why += " Check before matching."
        sug = _mk(found, -x["target"], conf, why + " A payment is made for each receipt from this line.")
        sug["receipts"] = True
        sug["alts"] = alts
        if rest:
            acc = Counter(i["cost_account"] for i in found if i.get("cost_account")).most_common(1)
            sug["rest"] = rest
            sug["rest_account"] = list(acc[0][0]) if acc else None
            if not acc:
                sug["why"] += " The toll account is unknown: match it in Odoo."
                continue
        out[best_line] = sug
    return out


@guarded("line")
def pay_receipts_with_line(line_id: int, item_ids: list[int], rest: float = 0, rest_account_id: int | None = None) -> dict:
    """Pay several purchase receipts from one cash/bank line: a payment for each one in that line's journal on the
    line's date, then the line is matched with all of those payments together."""
    o = odoo()
    st = o.read("account.bank.statement.line", [line_id], ["is_reconciled", "amount", "journal_id", "date", "payment_ref"])[0]
    if st["is_reconciled"]:
        raise ValueError("This line is already matched in Odoo.")
    items = o.read("account.move.line", item_ids, ["amount_residual", "reconciled", "move_id", "parent_state", "move_name"])
    if len(items) != len(item_ids) or any(i["reconciled"] or i["parent_state"] != "posted" or not i["amount_residual"] for i in items):
        raise ValueError("One of the receipts was already paid or changed in Odoo. Refresh the page.")
    rest = abs(float(rest or 0))
    if rest and not rest_account_id:
        raise ValueError("No account for the part without a ticket.")
    if rest and rest > abs(st["amount"]) / 2:
        raise ValueError("The part without a ticket is more than half of the line; match it in Odoo.")
    if abs(rnd(sum(i["amount_residual"] for i in items) - rest, 2) - rnd(st["amount"], 2)) >= 0.5:
        raise ValueError("The receipts no longer add up to this line. Refresh the page.")
    outs, made = [], []
    try:
        for i in items:
            r = create_payment(i["move_id"][0], st["journal_id"][0], st["date"])
            outs.append(r["item"])
            made.append(r["payment"]["name"])
    except Exception as e:
        raise ValueError(f"Stopped after {len(made)} payment(s) ({', '.join(made) or 'none'}): {e}. "
                         "Those payments wait in Odoo and can be matched later.")
    r = reconcile(line_id, outs, None, rest={"account_id": rest_account_id, "amount": rest,
                                              "label": f"No ticket for {yen(rest)}: {st['payment_ref'] or ''}"} if rest else None)
    mids = [i["move_id"][0] for i in items]
    store.ex(f"UPDATE documents SET paid_line=? WHERE odoo_id IN ({','.join('?' * len(mids))})", (line_id, *mids))
    store.log("receipts paid from one line", {"line": line_id, "text": st["payment_ref"], "receipts": [i["move_name"] for i in items],
                                              "payments": made, "no_ticket": rest or None})
    return {"reconciled": r["reconciled"], "n": len(items)}


COST_TYPES = ("expense", "expense_direct_cost", "expense_depreciation", "asset_prepayments")


def booked_lines_for(move_id: int, before: int = 10, after: int = 3) -> list[dict]:
    """Cash/bank lines already matched straight to a cost account that may hold this receipt's cost: dated from 10
    days before to 3 days after it, and either the same amount or a shared name (driver, container). Paying the
    receipt as well would count that cost twice."""
    o = odoo()
    mv = o.read("account.move", [move_id], ["invoice_date", "date", "ref", "amount_total"])[0]
    d = date.fromisoformat(mv["invoice_date"] or mv["date"])
    names = " ".join(l["name"] or "" for l in o.search_read("account.move.line", [["move_id", "=", move_id], ["display_type", "=", "product"]], ["name"]))
    toks = name_tokens((mv["ref"] or "") + " " + names)
    jids = [j["id"] for j in ref_data()["bank_journals"]]
    lines = o.search_read("account.bank.statement.line", [
        ["journal_id", "in", jids], ["is_reconciled", "=", True], ["amount", "<", 0],
        ["date", ">=", (d - timedelta(days=before)).isoformat()], ["date", "<=", (d + timedelta(days=after)).isoformat()]],
        ["date", "payment_ref", "amount", "journal_id", "move_id"], order="date")
    near = [l for l in lines if abs(abs(l["amount"]) - mv["amount_total"]) < 0.5 or (toks & name_tokens(l["payment_ref"] or ""))]
    if not near:
        return []
    cost = o.search_read("account.move.line", [["move_id", "in", [l["move_id"][0] for l in near]],
                                               ["account_id.account_type", "in", list(COST_TYPES)]], ["move_id", "account_id"])
    acc = {c["move_id"][0]: c["account_id"][1] for c in cost}
    return [{**l, "account": acc[l["move_id"][0]]} for l in near if l["move_id"][0] in acc]


def booked_text(booked: list[dict]) -> str:
    return "; ".join(f"{l['date']} {l['journal_id'][1]} “{l['payment_ref']}” {yen(abs(l['amount']))} booked to {l['account']}" for l in booked[:4])


# -- Japan's manual ledgers as evidence ---------------------------------------------------------------
def apply_ledgers(results: list[dict], items: list[dict], used: set[int], days: int = 5) -> None:
    """For each bank/cash line, look for the same payment in an uploaded customer/vendor ledger (same amount, within
    5 days). If found: the match is 'supported by ledger', the invoice numbers on that ledger line pick the invoices
    (also for part payments and one payment for several invoices), and a line with no match gets one from that
    contact's open items."""
    from . import ledgers
    ev = ledgers.payment_evidence()
    if not ev:
        return
    by_partner = defaultdict(list)
    for it in items:
        if it["partner_id"]:
            by_partner[it["partner_id"][0]].append(it)
    taken: set[tuple] = set()
    for r in results:
        l = r["line"]
        amt = rnd(l["amount"], 2)
        ld = date.fromisoformat(l["date"])
        hits = [e for e in ev if abs(e["amount"] - amt) < 0.5 and abs((date.fromisoformat(e["date"]) - ld).days) <= days
                and (e["ledger_id"], e["date"], e["amount"], e["ref"]) not in taken]
        s_ = r["suggestion"]
        if s_ and s_.get("pending"):
            continue
        if s_ and not s_.get("receipts"):
            pids = {i["partner_id"][0] for i in s_["items"] if i.get("partner_id")}
            hits = [e for e in hits if e["partner_id"] in pids] or ([] if pids else hits)
        if len({e["partner_id"] for e in hits}) != 1:
            continue            # none, or several contacts paid this amount around then: no evidence
        e = min(hits, key=lambda e: abs((date.fromisoformat(e["date"]) - ld).days))
        taken.add((e["ledger_id"], e["date"], e["amount"], e["ref"]))
        note = f"Supported by Japan's ledger ({e['who']}: {e['date']} {yen(abs(e['amount']))}{' ' + e['ref'] if e['ref'] else ''})."
        # a weak (amount-only) guess on another line gives way to what the ledger says
        weak = {i["id"]: o for o in results if o is not r and o["suggestion"] and o["suggestion"]["confidence"] == "low"
                and not o["suggestion"].get("ledger") for i in o["suggestion"]["items"]}
        mine = [i for i in by_partner.get(e["partner_id"], []) if _same_side(i, amt)
                and (i["id"] not in used or (s_ and i in s_["items"]) or i["id"] in weak)]
        named = _refs_in(f"{e['ref']} {e['text']}", mine)
        new = None
        if named:
            tot = rnd(sum(i["amount_residual"] for i in named), 2)
            if abs(tot - amt) < 0.5:
                new = _mk(named, amt, "high", f"The ledger names {', '.join(i['move_name'] for i in named)}, which add up exactly.")
            elif abs(tot) > abs(amt):
                new = _part_payment(named, amt)
                if new:
                    new["confidence"] = "medium"
                    new["why"] = "The ledger names these invoices. " + new["why"]
        if new:
            for i in new["items"]:
                o = weak.get(i["id"])
                if o and o["suggestion"]:
                    used.difference_update(x["id"] for x in o["suggestion"]["items"])
                    o["suggestion"] = None
            if s_:
                used.difference_update(i["id"] for i in s_["items"])
            used.update(i["id"] for i in new["items"])
            new["why"] += " " + note
            new["ledger"] = e
            r["suggestion"] = new
            continue
        if s_ and not s_.get("receipts"):
            if s_["confidence"] in ("medium", "check") and not s_.get("parts") and abs(s_["difference"]) < 0.5:
                s_["confidence"] = "high"
            elif s_["confidence"] == "low":
                s_["confidence"] = "medium"
            s_["why"] += " " + note
            s_["ledger"] = e
            continue
        if not s_:
            pool = [i for i in mine if i["id"] not in used]
            exact = [i for i in pool if abs(i["amount_residual"] - amt) < 0.5]
            pick = None
            if len(exact) == 1:
                pick = _mk(exact, amt, "high", "Exact amount for the contact in the ledger.")
            elif pool:
                combo = _combo(pool, amt, 0.5) if len(pool) <= 25 else None
                if combo:
                    pick = _mk(combo, amt, "medium", f"{len(combo)} open items of the contact in the ledger add up exactly.")
                else:
                    pick = _part_payment([i for i in pool if i.get("move_type") != "entry"], amt)
                    if pick:
                        pick["confidence"] = "check"
            if pick:
                pick["why"] += " " + note
                pick["ledger"] = e
                used.update(i["id"] for i in pick["items"])
                r["suggestion"] = pick
                r["partner_hint"] = r.get("partner_hint") or e["who"]


# -- two steps on the Match page: 1. create the payments (asked), 2. match them with the line (asked) -------------
@guarded("line")
def create_payments_for_line(line_id: int, item_ids: list[int], parts: dict | None = None, rest: float = 0,
                             rest_account_id: int | None = None) -> list[str]:
    """Step 1: register the payment of each invoice/bill/receipt in the line's journal, on the line's date
    (a part payment pays only that much). Nothing is matched yet; the line then offers these payments."""
    o = odoo()
    st = o.read("account.bank.statement.line", [line_id], ["is_reconciled", "amount", "journal_id", "date", "payment_ref"])[0]
    if st["is_reconciled"]:
        raise ValueError("This line is already matched in Odoo.")
    items = o.read("account.move.line", item_ids, ["amount_residual", "reconciled", "move_id", "parent_state", "move_name"])
    if len(items) != len(item_ids) or any(i["reconciled"] or i["parent_state"] != "posted" or not i["amount_residual"] for i in items):
        raise ValueError("One of the invoices or bills was already paid or changed in Odoo. Refresh the page.")
    parts = {int(k): abs(float(v)) for k, v in (parts or {}).items()}
    # checks before anything is created in Odoo (afterwards the payments would already exist)
    old = store.q1("SELECT * FROM pending_pay WHERE line_id=?", (line_id,))
    if old:
        left = o.search_read("account.move.line", [["id", "in", store.jload(old["items"], [])], ["reconciled", "=", False]], ["id"])
        if left:
            raise ValueError(f"Payments {', '.join(store.jload(old['payments'], []))} were already made for this line. "
                             "Press “2. Match” instead of making them again.")
        store.ex("DELETE FROM pending_pay WHERE line_id=?", (line_id,))
    amt = rnd(st["amount"], 2)
    pays = []
    for i in items:
        res = i["amount_residual"]
        if (res > 0) != (amt > 0):
            raise ValueError(f"{i['move_name']} is on the other side: money received only pays customer invoices, "
                             "money paid out only bills. Nothing was created.")
        if i["id"] in parts and not 0 < parts[i["id"]] < abs(res):
            raise ValueError(f"The part payment of {i['move_name']} no longer fits what is open in Odoo. Refresh the page.")
        pays.append(parts.get(i["id"], abs(res)))
    gap = abs(rnd(sum(pays) * (1 if amt > 0 else -1) - amt - abs(rest or 0), 2))   # a part with no ticket is already accounted for
    limit = float(store.get_setting("fee_tolerance", "1000") or 0)
    if gap >= 0.5 and gap > limit:
        raise ValueError(f"The payments would come to {yen(sum(pays))} but the line is {yen(abs(amt))} "
                         f"(difference {yen(gap)}, allowed {yen(limit)}). Nothing was created. Refresh the page.")
    outs, made = [], []
    try:
        for i in items:
            r = create_payment(i["move_id"][0], st["journal_id"][0], st["date"], parts.get(i["id"]))
            outs.append(r["item"])
            made.append(r["payment"]["name"])
    finally:
        if outs:
            store.ex("INSERT OR REPLACE INTO pending_pay(line_id, items, payments, rest, rest_account, fee, at) VALUES(?,?,?,?,?,?,?)",
                     (line_id, store.jdump(outs), store.jdump(made), rest or 0, rest_account_id, 1, store.now()))
            store.log("payments created for line (not matched yet)", {"line": line_id, "text": st["payment_ref"], "payments": made})
    return made


def pending_suggestions(lines: list[dict]) -> dict:
    """Lines that already have their payments made by step 1: offer exactly those payments to match."""
    ids = [l["id"] for l in lines]
    if not ids:
        return {}
    rows = store.q(f"SELECT * FROM pending_pay WHERE line_id IN ({','.join('?' * len(ids))})", ids)
    if not rows:
        return {}
    o = odoo()
    out = {}
    for r in rows:
        item_ids = store.jload(r["items"], [])
        its = o.search_read("account.move.line", [["id", "in", item_ids], ["reconciled", "=", False]],
                            ["partner_id", "move_id", "move_name", "ref", "date", "date_maturity", "amount_residual", "account_id", "name"])
        if len(its) != len(item_ids):
            store.ex("DELETE FROM pending_pay WHERE line_id=?", (r["line_id"],))
            continue
        for i in its:
            i["is_payment"] = True
        line = next(l for l in lines if l["id"] == r["line_id"])
        sug = _mk(its, rnd(line["amount"], 2), "high",
                  f"Step 2: payment{'s' if len(its) > 1 else ''} {', '.join(store.jload(r['payments'], []))} "
                  f"made for this line on {r['at'][:10]}. Match them with the line.")
        if r["rest"]:
            sug["rest"] = r["rest"]
            sug["rest_account"] = [r["rest_account"], (ref_data()["acc_by_id"].get(r["rest_account"]) or {}).get("code", "")]
            sug["why"] += f" No ticket for {yen(r['rest'])}: booked to {sug['rest_account'][1]}."
        sug["pending"] = True
        out[r["line_id"]] = sug
    return out


@guarded("line")
def match_pending(line_id: int, fee_account_id: int | None) -> dict:
    """Step 2: match the line with the payments made for it in step 1."""
    r = store.q1("SELECT * FROM pending_pay WHERE line_id=?", (line_id,))
    if not r:
        raise ValueError("No payment was made for this line yet. Create the payment first.")
    rest = {"account_id": r["rest_account"], "amount": r["rest"], "label": None} if r["rest"] else None
    if rest:
        st = odoo().read("account.bank.statement.line", [line_id], ["payment_ref"])[0]
        rest["label"] = f"No ticket for {yen(r['rest'])}: {st['payment_ref'] or ''}"
    res = reconcile(line_id, store.jload(r["items"], []), None if rest else fee_account_id, rest=rest)
    store.ex("DELETE FROM pending_pay WHERE line_id=?", (line_id,))
    return res
