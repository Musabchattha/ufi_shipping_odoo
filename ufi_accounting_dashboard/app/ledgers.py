"""Manual ledgers from the Japan team: read them and compare them with Odoo, line by line and by balance."""
from __future__ import annotations

import io
import re
import unicodedata
from datetime import date

from . import ai, store
from .core import odoo, ref_data, rnd, yen


def process_file(file_id: int) -> None:
    f = store.q1("SELECT * FROM files WHERE id=?", (file_id,))
    try:
        rd = ref_data()
        with open(f["path"], "rb") as fh:
            data = fh.read()
        out = ai.read_ledgers(store.get_setting("openai_api_key"), store.get_setting("openai_model", ai.DEFAULT_MODEL),
                              rd["partners"], data, f["filename"], f["mime"])
        ledgers = out.get("ledgers") or []
        if not ledgers:
            raise ai.AIError("No ledger was found in this file.")
        for i, lg in enumerate(ledgers, 1):
            p = rd["partner_by_name"].get(lg.get("party_match") or "")
            lg["partner_id"] = p["id"] if p else None
            lg["lines"] = [{**l, "date": (l.get("date") or "")[:10], "charge": l.get("charge") or 0,
                            "payment": l.get("payment") or 0} for l in lg.get("lines") or []]
            store.ex("INSERT INTO ledgers(file_id,part,data,created_at,updated_at) VALUES(?,?,?,?,?)",
                     (file_id, i, store.jdump(lg), store.now(), store.now()))
        store.ex("UPDATE files SET status='done', error=NULL WHERE id=?", (file_id,))
        store.log("ledger read", {"file": f["filename"], "ledgers": len(ledgers)})
    except Exception as e:
        store.ex("UPDATE files SET status='error', error=? WHERE id=?", (str(e), file_id))
        store.log("ledger read failed", {"file": f["filename"], "error": str(e)})


def _norm(s) -> str:
    return re.sub(r"[^0-9A-Z]", "", unicodedata.normalize("NFKC", str(s or "")).upper())


def _d(s):
    try:
        return date.fromisoformat(s[:10])
    except (TypeError, ValueError):
        return None


def own_checks(lg: dict) -> list[dict]:
    """Does the manual ledger add up by itself?"""
    out = []
    ob = lg.get("opening_balance") or 0
    total = rnd(sum(l["charge"] - l["payment"] for l in lg["lines"]), 2)
    cb = lg.get("closing_balance")
    if cb is None:
        out.append({"level": "warning", "text": "The ledger shows no closing balance."})
    elif abs(ob + total - cb) < 0.5:
        out.append({"level": "ok", "text": f"The ledger adds up: opening {yen(ob)} + charges − payments {yen(total)} = closing {yen(cb)}."})
    else:
        out.append({"level": "error", "text": f"The ledger itself does not add up: opening {yen(ob)} + lines {yen(total)} = {yen(ob + total)}, but it shows {yen(cb)} (difference {yen(cb - ob - total)})."})
    run, broken = ob, []
    for i, l in enumerate(lg["lines"], 1):
        run = rnd(run + l["charge"] - l["payment"], 2)
        if l.get("balance") is not None and abs(run - l["balance"]) >= 0.5:
            broken.append(i)
            run = l["balance"]
    if broken:
        out.append({"level": "error", "text": f"The ledger's running balance is wrong at line(s) {', '.join(map(str, broken[:12]))}."})
    return out


def odoo_entries(partner_id: int, side: str, end: str | None):
    """Odoo's open-item lines for this partner on receivable (customer) or payable (vendor) accounts."""
    acc_type = "asset_receivable" if side == "customer" else "liability_payable"
    dom = [["partner_id", "child_of", partner_id], ["parent_state", "=", "posted"], ["account_id.account_type", "=", acc_type]]
    if end:
        dom.append(["date", "<=", end])
    rows = odoo().search_read("account.move.line", dom, ["date", "move_id", "move_name", "ref", "name", "balance", "move_type"],
                              order="date,id")
    sign = 1 if side == "customer" else -1
    by_move = {}
    for r in rows:
        k = r["move_id"][0]
        e = by_move.setdefault(k, {"date": r["date"], "move_id": k, "name": r["move_name"], "ref": r["ref"] or "",
                                   "label": r["name"] or "", "amount": 0.0})
        e["amount"] = rnd(e["amount"] + sign * r["balance"], 2)
    out = []
    for e in by_move.values():
        if abs(e["amount"]) < 0.5:
            continue
        e["charge"] = e["amount"] if e["amount"] > 0 else 0
        e["payment"] = -e["amount"] if e["amount"] < 0 else 0
        out.append(e)
    return out


def compare(lg: dict) -> dict:
    side = lg.get("side") or "customer"
    lines = lg["lines"]
    dates = [l["date"] for l in lines if _d(l["date"])]
    start = lg.get("period_start") or (min(dates) if dates else None)
    end = lg.get("period_end") or (max(dates) if dates else None)
    entries = odoo_entries(lg["partner_id"], side, end)
    before = [e for e in entries if start and e["date"] < start]
    inside = [e for e in entries if not start or e["date"] >= start]
    odoo_open = rnd(sum(e["amount"] for e in before), 2)
    odoo_close = rnd(sum(e["amount"] for e in entries), 2)

    pairs, diffs = [], []
    led = [dict(l, idx=i) for i, l in enumerate(lines)]
    oo = list(inside)

    def take(pred, how):
        for l in list(led):
            amt_l = l["charge"] or -l["payment"]
            for e in oo:
                if pred(l, e, amt_l):
                    if abs(e["amount"] - amt_l) < 0.5:
                        pairs.append({"ledger": l, "odoo": e, "how": how})
                    else:
                        diffs.append({"ledger": l, "odoo": e, "how": how, "diff": rnd(amt_l - e["amount"], 2)})
                    led.remove(l)
                    oo.remove(e)
                    break

    def ref_hit(l, e, amt):
        r = _norm(l.get("ref"))
        if len(r) < 3:
            return False
        targets = [_norm(e["ref"]), _norm(e["name"]), _norm(e["label"])]
        return any(t and (r in t or (len(t) >= 3 and t in r)) for t in targets) and (amt > 0) == (e["amount"] > 0)

    def near(days):
        def f(l, e, amt):
            dl, de = _d(l["date"]), _d(e["date"])
            return abs(e["amount"] - amt) < 0.5 and dl and de and abs((dl - de).days) <= days
        return f

    take(ref_hit, "same number")
    take(near(7), "same amount, within a week")
    take(near(45), "same amount, within 45 days")
    take(lambda l, e, amt: abs(e["amount"] - amt) < 0.5, "same amount, dates far apart")
    tol = float(store.get_setting("fee_tolerance", "1000") or 0)

    def fee_gap(l, e, amt):
        dl, de = _d(l["date"]), _d(e["date"])
        return amt < 0 and e["amount"] < 0 and abs(e["amount"] - amt) <= tol and dl and de and abs((dl - de).days) <= 7
    take(fee_gap, "payment within a week, small difference (bank fee?)")

    led_close = lg.get("closing_balance")
    if led_close is None:
        led_close = rnd((lg.get("opening_balance") or 0) + sum(l["charge"] - l["payment"] for l in lines), 2)
    gap = rnd(led_close - odoo_close, 2)
    explained = rnd(((lg.get("opening_balance") or 0) - odoo_open)
                    + sum(l["charge"] - l["payment"] for l in led)
                    - sum(e["amount"] for e in oo)
                    + sum(d["diff"] for d in diffs), 2)
    try:
        bank_hits = bank_check(lg, led)
    except Exception as e:
        bank_hits = {"error": str(e), "rows": []}
    return {
        "bank": bank_hits,
        "side": side, "start": start, "end": end,
        "ledger_open": lg.get("opening_balance") or 0, "odoo_open": odoo_open,
        "ledger_close": led_close, "odoo_close": odoo_close, "gap": gap,
        "pairs": pairs, "diffs": diffs, "only_ledger": led, "only_odoo": oo,
        "unexplained": rnd(gap - explained, 2),
    }


BANK_DAYS = 5
LIQUID = ("asset_cash", "liability_credit_card")


def bank_check(lg: dict, only_ledger: list[dict]) -> dict:
    """Payments in the manual ledger that this contact does not have in Odoo: look for them in the bank and cash
    journals, matched or not. A line found there was matched to another contact or booked straight to an account
    (or is not matched yet), so the vendor or customer still shows it as unpaid in Odoo."""
    side = lg.get("side") or "customer"
    pays = [l for l in only_ledger if l.get("payment") and _d(l.get("date"))]
    if not pays or not lg.get("partner_id"):
        return {"rows": []}
    rd = ref_data()
    o = odoo()
    sign = 1 if side == "customer" else -1          # customer pays UFI = money in; UFI pays vendor = money out
    want = {rnd(sign * l["payment"], 2) for l in pays}
    days = [_d(l["date"]) for l in pays]
    from datetime import timedelta
    lines = o.search_read("account.bank.statement.line", [
        ["journal_id", "in", [j["id"] for j in rd["bank_journals"]]],
        ["date", ">=", (min(days) - timedelta(days=BANK_DAYS)).isoformat()],
        ["date", "<=", (max(days) + timedelta(days=BANK_DAYS)).isoformat()],
        ["amount", "in", sorted(want)]], ["date", "payment_ref", "amount", "journal_id", "move_id", "is_reconciled", "partner_id"],
        order="date", limit=2000)
    if not lines:
        return {"rows": []}
    counter = o.search_read("account.move.line", [["move_id", "in", [l["move_id"][0] for l in lines]],
                                                  ["account_id.account_type", "not in", list(LIQUID)]],
                            ["id", "move_id", "account_id", "partner_id", "balance"])
    by_move: dict = {}
    for c in counter:
        by_move.setdefault(c["move_id"][0], []).append(c)
    mine = {lg["partner_id"]}
    try:
        mine |= {p["id"] for p in o.search_read("res.partner", [["id", "child_of", lg["partner_id"]]], ["id"])}
    except Exception:
        pass
    acc_type = "asset_receivable" if side == "customer" else "liability_payable"
    rows, used = [], set()
    for l in sorted(pays, key=lambda x: x["date"]):
        amt = rnd(sign * l["payment"], 2)
        dl = _d(l["date"])
        cands = [b for b in lines if b["id"] not in used and abs(b["amount"] - amt) < 0.5
                 and abs((_d(b["date"]) - dl).days) <= BANK_DAYS]
        if not cands:
            continue
        cands.sort(key=lambda b: abs((_d(b["date"]) - dl).days))
        b = cands[0]
        used.add(b["id"])
        cps = by_move.get(b["move_id"][0], [])
        susp = {j["suspense_account_id"][0] for j in rd["bank_journals"] if j.get("suspense_account_id")}
        if not b["is_reconciled"] or all(c["account_id"][0] in susp for c in cps):
            kind, where = "open", "Not matched yet in Odoo"
        else:
            real = [c for c in cps if c["account_id"][0] not in susp]
            split = _payments_behind(o, rd, real)
            if split and all(p in mine for p in split["partners"]):
                rows.append({"ledger": l, "line": b, "kind": "split", "others": len(cands) - 1,
                             "where": f"On this contact in Odoo, split over {split['n']} payment(s) ({', '.join(split['names'][:4])})"})
                continue
            if split:
                real = [{**c, "partner_id": [pid, split["partner_names"].get(pid, "?")]} for c in real for pid in split["partners"]]
            other = [c for c in real if c["partner_id"] and c["partner_id"][0] not in mine]
            if other:
                kind = "other_contact"
                where = "Matched to " + ", ".join(sorted({c["partner_id"][1] for c in other})) + " (" + \
                        ", ".join(sorted({c["account_id"][1] for c in other})) + ")"
            elif any(rd["acc_by_id"].get(c["account_id"][0], {}).get("account_type") == acc_type for c in real):
                kind, where = "same_contact", "Matched to this contact, but on another date or entry: check the period"
            else:
                kind = "account"
                where = "Booked straight to " + ", ".join(sorted({c["account_id"][1] for c in real})) + " instead of this contact"
        rows.append({"ledger": l, "line": b, "kind": kind, "where": where, "others": len(cands) - 1})
    return {"rows": rows}


def _payments_behind(o, rd, real: list[dict]) -> dict | None:
    """The bank line was matched with payments (outstanding payments/receipts account, e.g. 101403/101404): follow the
    matching to those payments and return their contacts. None when the line is not matched that way."""
    outs = [c for c in real if rd["acc_by_id"].get(c["account_id"][0], {}).get("reconcile")
            and rd["acc_by_id"].get(c["account_id"][0], {}).get("account_type") not in ("asset_receivable", "liability_payable")]
    if not outs or len(outs) != len(real):
        return None
    mine = o.read("account.move.line", [c["id"] for c in outs], ["matching_number"])
    nums = sorted({m["matching_number"] for m in mine if m.get("matching_number")})
    if not nums:
        return None
    other = o.search_read("account.move.line", [["matching_number", "in", nums], ["id", "not in", [c["id"] for c in outs]]],
                          ["move_id", "partner_id"])
    if not other:
        return None
    partners = {x["partner_id"][0] for x in other if x["partner_id"]}
    return {"partners": partners, "n": len({x["move_id"][0] for x in other}),
            "names": sorted({x["move_id"][1] for x in other}),
            "partner_names": {x["partner_id"][0]: x["partner_id"][1] for x in other if x["partner_id"]}}


GENERIC_NAME = {"CO", "LTD", "INC", "CORP", "KK", "JAPAN", "TRADING", "TRD", "THE", "AND", "COMPANY", "INTERNATIONAL",
                "GROUP", "MOTORS", "MOTOR", "AUTO", "LIMITED"}


def _words(*names) -> set[str]:
    out = set()
    for n in names:
        t = unicodedata.normalize("NFKC", str(n or "")).upper()
        out |= {w for w in re.findall(r"[A-Z]{3,}", t) if w not in GENERIC_NAME}
    return out


def contact_fit(lg: dict, rd: dict) -> str | None:
    """Warn when the ledger's printed name and the linked Odoo contact share no word (e.g. 'Mayo Japan' linked to
    Tokyo Investments). Only when both names have Latin letters to compare."""
    p = rd["partner_by_id"].get(lg.get("partner_id"))
    printed = lg.get("party_printed_name") or ""
    if not p or not printed:
        return None
    try:
        from .contacts import english
        eng = english(p["name"]) or ""
    except Exception:
        eng = ""
    a, b = _words(printed, lg.get("party_english") or ""), _words(p["name"], eng)
    flat = lambda *n: re.sub(r"[^A-Z]", "", unicodedata.normalize("NFKC", " ".join(x or "" for x in n)).upper())
    flat_a, flat_b = flat(printed, lg.get("party_english")), flat(p["name"], eng)
    # 'Al Phinity' = 'Alphinity Corporation': the same letters with the spaces removed also count
    spaced = (len("".join(sorted(a, key=printed.upper().find))) >= 5 and "".join(sorted(a, key=printed.upper().find)) in flat_b) \
        or any(len(w) >= 5 and w in flat_a for w in b) or any(len(w) >= 5 and w in flat_b for w in a)
    if a and b and not (a & b) and not spaced:
        return (f"The ledger is for “{printed}”, but it is linked to the Odoo contact “{eng or p['name']}”. "
                "If that is wrong, pick the right contact above and press Save.")
    return None


def to_xlsx(lg: dict, res: dict, partner_name: str) -> bytes:
    import openpyxl
    from openpyxl.styles import Font, PatternFill

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Summary"
    bold = Font(bold=True)
    rows = [
        ("Ledger check", partner_name), ("Side", res["side"]), ("Period", f"{res['start']} to {res['end']}"), (),
        ("", "Manual ledger", "Odoo", "Difference"),
        ("Opening balance", res["ledger_open"], res["odoo_open"], rnd(res["ledger_open"] - res["odoo_open"], 2)),
        ("Closing balance", res["ledger_close"], res["odoo_close"], res["gap"]), (),
        ("Matched lines", len(res["pairs"])), ("Same document, different amount", len(res["diffs"])),
        ("In the manual ledger only", len(res["only_ledger"])), ("In Odoo only", len(res["only_odoo"])),
        ("Difference not explained by the lines", res["unexplained"]),
    ]
    for r in rows:
        ws.append(list(r))
    ws["A1"].font = Font(bold=True, size=14)
    for c in ws[5]:
        c.font = bold

    def sheet(title, header, data, fill=None):
        s = wb.create_sheet(title)
        s.append(header)
        for c in s[1]:
            c.font = bold
            if fill:
                c.fill = PatternFill("solid", fgColor=fill)
        for r in data:
            s.append(r)
        for col, w in zip("ABCDEFGH", (12, 18, 40, 14, 14, 12, 18, 14)):
            s.column_dimensions[col].width = w

    sheet("In ledger only", ["Date", "Number", "Description", "Charge", "Payment"],
          [[l["date"], l.get("ref"), l["description"], l["charge"] or None, l["payment"] or None] for l in res["only_ledger"]], "FDECEC")
    sheet("In Odoo only", ["Date", "Odoo entry", "Reference", "Charge", "Payment"],
          [[e["date"], e["name"], e["ref"] or e["label"], e["charge"] or None, e["payment"] or None] for e in res["only_odoo"]], "FFF6DB")
    sheet("Amount differs", ["Ledger date", "Ledger number", "Description", "Ledger amount", "Odoo amount", "Odoo date", "Odoo entry", "Difference"],
          [[d["ledger"]["date"], d["ledger"].get("ref"), d["ledger"]["description"], d["ledger"]["charge"] or -d["ledger"]["payment"],
            d["odoo"]["amount"], d["odoo"]["date"], d["odoo"]["name"], d["diff"]] for d in res["diffs"]], "FDECEC")
    sheet("Bank, not on contact", ["Ledger date", "Ledger number", "Description", "Payment", "Bank/cash", "Line date", "Line text", "In Odoo"],
          [[r["ledger"]["date"], r["ledger"].get("ref"), r["ledger"]["description"], r["ledger"]["payment"], r["line"]["journal_id"][1],
            r["line"]["date"], r["line"]["payment_ref"], r["where"]] for r in (res.get("bank") or {}).get("rows", [])], "FDECEC")
    sheet("Matched", ["Ledger date", "Ledger number", "Description", "Amount", "Odoo date", "Odoo entry", "How"],
          [[p["ledger"]["date"], p["ledger"].get("ref"), p["ledger"]["description"], p["odoo"]["amount"], p["odoo"]["date"],
            p["odoo"]["name"], p["how"]] for p in res["pairs"]], "E7F6EC")
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def payment_evidence() -> list[dict]:
    """Payments and receipts written in Japan's manual ledgers, from the bank's side: a customer paying UFI is money
    in (+), UFI paying a vendor is money out (-). Only ledgers tied to an Odoo contact."""
    out = []
    for r in store.q("SELECT id, data FROM ledgers"):
        lg = store.jload(r["data"], {})
        if not lg.get("partner_id"):
            continue
        side = lg.get("side") or "customer"
        name = lg.get("party_printed_name") or lg.get("party_match") or ""
        for l in lg.get("lines") or []:
            pay = l.get("payment") or 0
            if not pay or not _d(l.get("date")):
                continue
            amt = abs(pay) if side == "customer" else -abs(pay)
            if pay < 0:          # a negative 'payment' is a refund the other way
                amt = -amt
            out.append({"ledger_id": r["id"], "partner_id": lg["partner_id"], "side": side, "who": name,
                        "date": l["date"][:10], "amount": amt, "ref": l.get("ref") or "", "text": l.get("description") or ""})
    return out
