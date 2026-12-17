"""Bank statements: read, check balances, import into Odoo, find matches, reconcile."""
from __future__ import annotations

import itertools
import re
import unicodedata
from collections import Counter, defaultdict

from . import ai, learn, store
from .core import odoo, ref_data, rnd, yen


# -- reading -------------------------------------------------------------
def process_file(file_id: int) -> None:
    f = store.q1("SELECT * FROM files WHERE id=?", (file_id,))
    try:
        with open(f["path"], "rb") as fh:
            data = fh.read()
        cash = f["kind"] == "cash"
        out = ai.read_statement(store.get_setting("openai_api_key"), store.get_setting("openai_model", ai.DEFAULT_MODEL),
                                data, f["filename"], f["mime"], cash=cash)
        lines = []
        for l in out.get("lines") or []:
            amt = (l.get("amount_in") or 0) - (l.get("amount_out") or 0)
            d = (l.get("date") or "")[:10]
            # rows with neither a date nor an amount are headings or balance brought/carried forward (繰越)
            keep = bool(_DATE.match(d)) or bool(amt)
            lines.append({"date": d, "description": l.get("description") or "", "sheet": l.get("sheet") or "",
                          "amount": rnd(amt, 2), "balance": l.get("balance"), "include": keep, "seq": len(lines)})
        out["lines"] = lines
        out["off_lines"] = []
        journal_id = _guess_journal("cash" if cash else "bank")
        sid = store.ex("INSERT INTO statements(file_id,status,journal_id,data,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                       (file_id, "needs_review", journal_id, store.jdump(out), store.now(), store.now()))
        recheck(sid)
        store.ex("UPDATE files SET status='done', error=NULL WHERE id=?", (file_id,))
        store.log("statement read", {"file": f["filename"], "lines": len(lines)})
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
    covered_upto = -1
    if st.get("journal_id"):
        try:
            end = odoo_end(st["journal_id"])
            cut = cut_point(d, end, st["journal_id"]) if end else None
            covered_upto = cut["index"] if cut else -1
        except Exception:
            pass
    left = [(i, l) for i, l in enumerate(all_lines, 1) if not l.get("include", True) and l.get("amount") and i - 1 > covered_upto]
    if left:
        out.append({"level": "warning", "text": f"Line(s) {', '.join(str(i) for i, _ in left[:12])}{'…' if len(left) > 12 else ''} have amounts (total {yen(sum(l['amount'] for _, l in left))}) but are unticked, so they will NOT be sent to Odoo. That is right only if they are already in Odoo."})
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


def cut_point(d: dict, end: dict, journal_id: int | None = None) -> dict | None:
    """Last line of the statement that Odoo already has.

    1. Where the statement's running balance equals Odoo's end balance (dated no later than Odoo's last date).
    2. Otherwise, the longest run of lines from the top that are all found in Odoo (same date and amount).
    Lines out of date order are fine: nothing is claimed by date alone."""
    ob = d.get("opening_balance")
    lines = d.get("lines", [])
    dated = [l for l in lines if _DATE.match(l.get("date") or "")]
    if ob is not None:
        if abs(ob - end["balance"]) < 0.5 and dated and min(l["date"] for l in dated) > end["date"]:
            return {"index": -1, "how": "balance", "date": None}
        run, by_balance = ob, None
        for i, l in enumerate(lines):
            run = rnd(run + (l.get("amount") or 0), 2)
            dt = l.get("date") or ""
            if _DATE.match(dt) and dt > end["date"]:
                continue
            if abs(run - end["balance"]) < 0.5 and l.get("amount"):
                by_balance = i
        if by_balance is not None:
            return {"index": by_balance, "how": "balance", "date": lines[by_balance].get("date")}
    if not journal_id or not dated:
        return None
    first = min(l["date"] for l in dated)
    existing = odoo().search_read("account.bank.statement.line",
                                  [["journal_id", "=", journal_id], ["date", ">=", first], ["date", "<=", end["date"]]],
                                  ["date", "amount"])
    pool = Counter((e["date"], rnd(e["amount"], 2)) for e in existing)
    last = None
    for i, l in enumerate(lines):
        if not l.get("amount"):
            continue
        k = ((l.get("date") or ""), rnd(l["amount"], 2))
        if pool[k] > 0:
            pool[k] -= 1
            last = i
        else:
            break
    return {"index": last, "how": "found", "date": lines[last].get("date")} if last is not None else None


def _odoo_checks(st, d, lines) -> list[dict]:
    o = odoo()
    out = []
    end = odoo_end(st["journal_id"])
    d["odoo_end"] = end
    d["cut"] = None
    if not end:
        out.append({"level": "ok", "text": "This journal has no lines in Odoo yet, so the whole statement is new."})
    else:
        out.append({"level": "ok", "text": f"Odoo already has this journal up to {end['date']} ({end['count']} lines), with a balance of {yen(end['balance'])}."})
        cut = cut_point(d, end, st["journal_id"])
        d["cut"] = cut
        if cut and cut["index"] >= 0:
            n_inc = sum(1 for l in d["lines"][:cut["index"] + 1] if l.get("include", True) and l.get("amount"))
            how = (f"the statement's balance reaches Odoo's {yen(end['balance'])} after line {cut['index'] + 1}"
                   if cut["how"] == "balance" else f"lines 1 to {cut['index'] + 1} are all found in Odoo with the same date and amount")
            if n_inc:
                out.append({"level": "warning", "text": f"This statement overlaps Odoo: {how}. {n_inc} of those lines are still ticked. Press “Leave out what Odoo already has” to send only line {cut['index'] + 2} onwards."})
            else:
                out.append({"level": "ok", "text": f"Lines up to {cut['index'] + 1} are left out because Odoo already has them; the import continues from line {cut['index'] + 2}."})
        elif cut and cut["index"] == -1:
            out.append({"level": "ok", "text": f"The statement starts exactly where Odoo ends (opening {yen(d.get('opening_balance'))})."})
    lines = [l for l in lines if _DATE.match(l.get("date") or "")]
    if not lines:
        return out
    # balance continuity at the first line that will be sent
    first_i = next((i for i, l in enumerate(d["lines"]) if l.get("include", True) and _DATE.match(l.get("date") or "")), None)
    first = d["lines"][first_i]["date"]
    ob = d.get("opening_balance")
    if ob is not None:
        stmt_before = rnd(ob + sum(l.get("amount") or 0 for l in d["lines"][:first_i]), 2)
        prev = o.search_read("account.bank.statement.line", [["journal_id", "=", st["journal_id"]], ["date", "<", first]], ["amount"])
        bal = rnd(sum(p["amount"] for p in prev), 2)
        if abs(bal - stmt_before) < 0.5:
            out.append({"level": "ok", "text": f"Balance in Odoo before {first} is {yen(bal)}, same as the statement at that point. The two join up."})
        else:
            out.append({"level": "warning", "text": f"Balance in Odoo before {first} is {yen(bal)}, but the statement shows {yen(stmt_before)} at that point (difference {yen(stmt_before - bal)}). Something before {first} is missing or different in Odoo."})
    last = max(l["date"] for l in lines)
    dup = duplicates(st["journal_id"], lines, first, last)
    n = sum(1 for x in dup if x)
    if n:
        out.append({"level": "ok", "text": f"{n} ticked line(s) are already in Odoo (same date, amount and text). They will be skipped, not added twice."})
    else:
        out.append({"level": "ok", "text": "None of the ticked lines are in Odoo yet."})
    return out


def duplicates(journal_id, lines, first, last) -> list[bool]:
    """True for each line that already exists in Odoo. Counts repeats, so two identical real lines stay two."""
    existing = odoo().search_read("account.bank.statement.line",
                                  [["journal_id", "=", journal_id], ["date", ">=", first], ["date", "<=", last]],
                                  ["date", "amount", "payment_ref"])
    pool = Counter((e["date"], rnd(e["amount"], 2), norm(e["payment_ref"])) for e in existing)
    out = []
    for l in lines:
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
    d = store.jload(st["data"], {})
    if st.get("journal_id"):
        # keep where Odoo ends, for the "leave out" button
        try:
            end = odoo_end(st["journal_id"])
            d["odoo_end"] = end
            d["cut"] = cut_point(d, end, st["journal_id"]) if end else None
            store.ex("UPDATE statements SET data=? WHERE id=?", (store.jdump(d), sid))
        except Exception:
            pass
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
    first, last = min(l["date"] for l in lines), max(l["date"] for l in lines)
    dup = duplicates(st["journal_id"], lines, first, last)
    new = [l for l, isdup in zip(lines, dup) if not isdup]
    o = odoo()
    ids = []
    if new:
        ids = o.create("account.bank.statement.line", [{
            "journal_id": st["journal_id"], "date": l["date"], "payment_ref": l["description"] or "/", "amount": l["amount"],
        } for l in new])
        try:
            o.create("account.bank.statement", [{
                "name": f"{d.get('bank_name') or 'Statement'} {first} to {last}",
                "journal_id": st["journal_id"], "line_ids": [[6, 0, ids]],
                "balance_start": d.get("opening_balance") or 0, "balance_end_real": d.get("closing_balance") or 0,
            }])
        except Exception as e:
            store.log("statement grouping skipped", str(e))
    store.ex("UPDATE statements SET status='imported', imported=?, skipped=?, updated_at=? WHERE id=?",
             (len(ids), len(lines) - len(new), store.now(), sid))
    store.log("statement imported", {"statement": sid, "new_lines": len(ids), "skipped_duplicates": len(lines) - len(new)})
    return {"imported": len(ids), "skipped": len(lines) - len(new)}


# -- matching ----------------------------------------------------------------
def open_bank_lines(journal_id: int) -> list[dict]:
    return odoo().search_read("account.bank.statement.line",
                              [["journal_id", "=", journal_id], ["is_reconciled", "=", False]],
                              ["date", "payment_ref", "amount", "partner_id", "move_id", "amount_residual"], order="date,id")


def open_items() -> list[dict]:
    return odoo().search_read("account.move.line", [
        ["parent_state", "=", "posted"], ["reconciled", "=", False], ["amount_residual", "!=", 0],
        ["account_id.account_type", "in", ["asset_receivable", "liability_payable"]],
        ["account_id.reconcile", "=", True],
    ], ["partner_id", "move_id", "move_name", "ref", "date", "date_maturity", "amount_residual", "account_id", "name"],
        order="date,id")


def partner_hints(texts: list[str], partners: dict[int, str], history: list[dict] | None = None) -> dict:
    """Description -> (partner_id, confidence). Uses saved aliases, then how Odoo's matched lines were booked,
    then asks the AI once for the rest."""
    hints = {}
    ask = []
    for t in set(texts):
        row = store.q1("SELECT * FROM aliases WHERE text=?", (norm(t),))
        g = None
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
    # strongest first: lines with a partner hint, then the rest
    order = sorted(lines, key=lambda l: (0 if hints.get(l["payment_ref"] or "") else 1, l["date"]))
    for l in order:
        amt = rnd(l["amount"], 2)
        hint = hints.get(l["payment_ref"] or "")
        pid = l["partner_id"][0] if l["partner_id"] else (hint[0] if hint else None)
        conf_partner = "high" if l["partner_id"] else (hint[1] if hint else None)
        sug = None
        pool = [i for i in (by_partner.get(pid, []) if pid else []) if i["id"] not in used and _same_side(i, amt)]
        refs = _refs_in(l["payment_ref"] or "", items)
        # 1. invoice number written in the bank text
        ref_hits = [i for i in refs if i["id"] not in used and _same_side(i, amt)]
        if ref_hits and abs(rnd(sum(i["amount_residual"] for i in ref_hits), 2) - amt) < 0.5:
            sug = _mk(ref_hits, amt, "high", "Invoice number is in the bank text and the amount is exact.")
        # 2. exact single amount, hinted partner
        if not sug and pool:
            exact = [i for i in pool if abs(i["amount_residual"] - amt) < 0.5]
            if exact:
                sug = _mk([exact[0]], amt, "high" if conf_partner == "high" else "medium",
                          "Same contact and exact amount" + (" (oldest of several)" if len(exact) > 1 else "") + ".")
        # 3. two to four invoices of that partner add up exactly
        if not sug and pool and len(pool) <= 25:
            combo = _combo(pool, amt, 0.5)
            if combo:
                sug = _mk(combo, amt, "high" if conf_partner == "high" else "medium",
                          f"{len(combo)} open items of this contact add up exactly.")
        # 4. exact amount, any partner, only one candidate
        if not sug:
            exact_any = [i for i in items if i["id"] not in used and _same_side(i, amt) and abs(i["amount_residual"] - amt) < 0.5]
            if len(exact_any) == 1:
                sug = _mk(exact_any, amt, "medium", "Only one open item in Odoo has exactly this amount (contact not recognised).")
        # 5. received less than invoiced (bank fee deducted by the customer)
        if not sug and pool and max_diff > 0 and amt > 0:
            near = [i for i in pool if 0 < i["amount_residual"] - amt <= max_diff]
            combo = None if near else _combo(pool, amt, max_diff, short_only=True)
            pick = [min(near, key=lambda i: i["amount_residual"] - amt)] if near else combo
            if pick:
                sug = _mk(pick, amt, "low", "Customer paid a little less (probably the bank transfer fee).")
        res = {"line": l, "partner_hint": partners.get(pid) if pid else None, "partner_conf": conf_partner, "suggestion": sug}
        if not sug and history:
            res["learned"] = learn.bank_guess(l["payment_ref"] or "", amt, history)
        if sug:
            used.update(i["id"] for i in sug["items"])
        res["candidates"] = sorted(pool, key=lambda i: abs(i["amount_residual"] - amt))[:8]
        results.append(res)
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


def _mk(items, amt, conf, why):
    total = rnd(sum(i["amount_residual"] for i in items), 2)
    return {"items": items, "total": total, "difference": rnd(total - amt, 2), "confidence": conf, "why": why}


def reconcile(st_line_id: int, item_ids: list[int], fee_account_id: int | None = None) -> dict:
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
    total = rnd(sum(i["amount_residual"] for i in items), 2)
    diff = rnd(total - amt, 2)
    if any((i["amount_residual"] > 0) != (amt > 0) for i in items):
        raise ValueError("Money received can only pay customer invoices, and money paid out only vendor bills.")
    limit = float(store.get_setting("fee_tolerance", "1000") or 0)
    if abs(diff) >= 0.5:
        if not fee_account_id:
            raise ValueError(f"The amounts differ by {yen(diff)} and no account for the difference was chosen.")
        if abs(diff) > limit:
            raise ValueError(f"The difference {yen(diff)} is more than the allowed {yen(limit)}.")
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
        cmds.append([0, 0, {"account_id": fee_account_id, "name": f"Difference on {st['payment_ref'] or 'bank line'}",
                            "balance": diff}])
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
    store.log("matched", {"bank_line": st_line_id, "text": st["payment_ref"], "amount": amt,
                          "items": [i["move_name"] for i in items], "difference": diff, "fully_matched": done})
    return {"reconciled": done, "difference": diff}


def remember_alias(text: str, partner_id: int, name: str):
    store.ex("INSERT OR REPLACE INTO aliases(text,partner_id,partner_name,source) VALUES(?,?,?,?)", (norm(text), partner_id, name, "you"))


FEE_WORDS = ("ﾃｽｳﾘﾖｳ", "ﾃｽｳﾘｮｳ", "手数料", "FEE")


def account_guess(text: str, rd: dict):
    """Account to offer for a bank line with no invoice: what you chose last time for the same text, or bank fees."""
    row = store.q1("SELECT account_id FROM account_memory WHERE text=?", (norm(text),))
    if row and row["account_id"] in rd["acc_by_id"]:
        return row["account_id"]
    t = norm(text)
    if any(norm(w) in t for w in FEE_WORDS):
        acc = rd["acc_by_code"].get(store.get_setting("fee_account_code", "620000"))
        return acc["id"] if acc else None
    return None


def book_to_account(st_line_id: int, account_id: int) -> None:
    """For bank lines with no invoice or bill (bank fees, interest, transfers): book them straight to an account."""
    o = odoo()
    st = o.read("account.bank.statement.line", [st_line_id], ["is_reconciled", "amount", "move_id", "journal_id", "payment_ref"])[0]
    if st["is_reconciled"]:
        raise ValueError("This bank line is already matched in Odoo.")
    journal = o.read("account.journal", [st["journal_id"][0]], ["suspense_account_id"])[0]
    move_id = st["move_id"][0]
    mlines = o.search_read("account.move.line", [["move_id", "=", move_id]], ["account_id", "balance"])
    susp = [m for m in mlines if m["account_id"][0] == journal["suspense_account_id"][0]]
    if len(susp) != 1:
        raise ValueError("This bank line has already been partly matched in Odoo. Finish it in Odoo.")
    o.call("account.move", "button_draft", ids=[move_id])
    try:
        o.write("account.move.line", [susp[0]["id"]], {"account_id": account_id})
    finally:
        o.call("account.move", "action_post", ids=[move_id])
    store.ex("INSERT OR REPLACE INTO account_memory(text, account_id) VALUES(?,?)", (norm(st["payment_ref"] or ""), account_id))
    store.log("booked to account", {"bank_line": st_line_id, "text": st["payment_ref"], "amount": st["amount"], "account_id": account_id})


def lines_for_document(move_id: int) -> dict:
    """Unmatched bank/cash lines that could be the payment of this posted bill or invoice."""
    o = odoo()
    mv = o.read("account.move", [move_id], ["state", "payment_state", "amount_residual", "move_type", "partner_id", "invoice_date", "ref", "name"])[0]
    out = {"move": mv, "candidates": [], "open_item": None}
    if mv["state"] != "posted" or mv["payment_state"] in ("paid", "in_payment", "reversed") or not mv["amount_residual"]:
        return out
    items = o.search_read("account.move.line", [["move_id", "=", move_id], ["reconciled", "=", False],
                                                 ["account_id.account_type", "in", ["asset_receivable", "liability_payable"]]],
                          ["id", "amount_residual"])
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
    for l in lines:
        diff = rnd(residual - l["amount"], 2)
        same_partner = (l["partner_id"] and l["partner_id"][0] == pid) or (hints.get(l["payment_ref"] or "", (None,))[0] == pid)
        days = (date.fromisoformat(l["date"]) - d0).days if d0 else 0
        score = (3 if same_partner else 0) + (2 if abs(diff) < 0.5 else 0) + (1 if -15 <= days <= 90 else 0)
        if abs(diff) >= 0.5 and not same_partner:
            continue  # a short payment is only offered when the bank text names this contact
        out["candidates"].append({**l, "difference": diff, "same_partner": bool(same_partner), "days": days, "score": score})
    out["candidates"].sort(key=lambda c: (-c["score"], abs(c["days"])))
    return out


def leave_out_covered(sid: int) -> int:
    """Untick every line up to the point Odoo already covers."""
    recheck(sid)
    st = store.q1("SELECT * FROM statements WHERE id=?", (sid,))
    d = store.jload(st["data"], {})
    cut = d.get("cut")
    if not cut or cut["index"] < 0:
        return 0
    n = 0
    for l in d["lines"][:cut["index"] + 1]:
        if l.get("include", True):
            l["include"] = False
            n += 1
    store.ex("UPDATE statements SET data=? WHERE id=?", (store.jdump(d), sid))
    recheck(sid)
    return n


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
