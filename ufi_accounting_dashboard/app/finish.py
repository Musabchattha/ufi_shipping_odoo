"""One screen per upload: every bill/receipt in the file, what is still to do (draft, post, payment, match) and the
bank or cash line that pays it. Sure rows are ticked; one press does the ticked rows, nothing happens without it."""
from __future__ import annotations

from datetime import date, timedelta

from . import bank, bills, store
from .core import guarded, odoo, ref_data, rnd, yen

OUT_TYPES = {"in_invoice", "in_receipt"}       # money paid out
IN_TYPES = {"out_invoice"}                     # money received
BEFORE, AFTER = 7, 30                          # a payment line may be up to 7 days before and 30 days after the bill date
SURE_DAYS = 7                                  # ticked for you only within a week


def _docs(file_id: int | None) -> list[dict]:
    if file_id:
        return store.q("SELECT * FROM documents WHERE file_id=? AND status!='skipped' ORDER BY part, id", (file_id,))
    return store.q("SELECT * FROM documents WHERE status NOT IN ('skipped') AND paid_line IS NULL ORDER BY id DESC LIMIT 300")


def _sign(t: str) -> int:
    return -1 if t in OUT_TYPES else 1 if t in IN_TYPES else 0


def _tokens(d: dict) -> set[str]:
    """Words that tie a document to a bank/cash text: who spent it, the shop/contact, container numbers."""
    words = " ".join([d.get("spent_by") or "", d.get("partner_english") or "", d.get("ref") or ""]
                     + [l.get("english") or "" for l in d.get("lines") or []])
    return bank.name_tokens(words)


def _odoo_moves(ids: list[int]) -> dict:
    if not ids:
        return {}
    rows = odoo().read("account.move", ids, ["state", "payment_state", "amount_residual", "amount_total", "partner_id", "name"])
    return {r["id"]: r for r in rows}


def _open_lines(lo_date: str, hi_date: str) -> list[dict]:
    jids = [j["id"] for j in ref_data()["bank_journals"]]
    return odoo().search_read("account.bank.statement.line",
                              [["journal_id", "in", jids], ["is_reconciled", "=", False], ["date", ">=", lo_date], ["date", "<=", hi_date]],
                              ["date", "payment_ref", "amount", "journal_id", "partner_id"], order="date", limit=5000)


def plan(file_id: int | None = None) -> list[dict]:
    docs = _docs(file_id)
    moves = _odoo_moves([d["odoo_id"] for d in docs if d["odoo_id"]])
    rows = []
    for doc in docs:
        d = store.jload(doc["data"], {})
        mv = moves.get(doc["odoo_id"]) if doc["odoo_id"] else None
        r = {"doc": doc, "d": d, "move": mv, "steps": [], "cands": [], "pick": None, "tick": False, "note": "", "block": "",
             "sign": _sign(d.get("doc_type") or ""), "total": d.get("printed_total"), "group": None}
        if mv and mv["state"] == "cancel":
            r["block"] = "Cancelled in Odoo."
        elif mv and mv["payment_state"] in ("paid", "in_payment", "reversed") and not mv["amount_residual"]:
            r["done"] = True
            r["note"] = ("Paid and matched in Odoo." if doc["paid_line"] or mv["payment_state"] == "paid"
                         else "Payment is in Odoo; the Match page matches it with its bank/cash line.")
        elif doc["status"] == "needs_review":
            r["block"] = "Check this one first (red or yellow items)."
        elif not r["sign"]:
            r["block"] = "Credit notes and refunds are matched on the Match page."
        else:
            if not mv:
                r["steps"].append("create in Odoo")
            if not mv or mv["state"] == "draft":
                r["steps"].append("post")
        rows.append(r)
    _find_lines(rows)
    return rows


def _find_lines(rows: list[dict]) -> None:
    todo = [r for r in rows if not r["block"] and not r.get("done") and r["d"].get("invoice_date") and r["total"]]
    if not todo:
        return
    dates = [date.fromisoformat(r["d"]["invoice_date"]) for r in todo]
    lines = _open_lines((min(dates) - timedelta(days=BEFORE)).isoformat(), (max(dates) + timedelta(days=AFTER)).isoformat())
    pending = {p["line_id"] for p in store.q("SELECT line_id FROM pending_pay")}
    lines = [l for l in lines if l["id"] not in pending]
    for l in lines:
        l["toks"] = bank.name_tokens(l["payment_ref"] or "")
    used: set[int] = set()
    # 1) one line for one document: exact amount, closest date; a named line (driver, shop, container) wins
    scored = []
    for r in todo:
        want = rnd(r["sign"] * abs(r["total"]), 2)
        d0 = date.fromisoformat(r["d"]["invoice_date"])
        toks = _tokens(r["d"])
        for l in lines:
            days = (date.fromisoformat(l["date"]) - d0).days
            if abs(l["amount"] - want) < 0.5 and -BEFORE <= days <= AFTER:
                named = bool(toks & l["toks"])
                r["cands"].append({**l, "days": days, "named": named})
        r["cands"].sort(key=lambda c: (not c["named"], abs(c["days"])))
        for c in r["cands"]:
            scored.append((not c["named"], abs(c["days"]), r["doc"]["id"], c["id"], r, c))
    scored.sort(key=lambda x: x[:4])
    taken_docs: set[int] = set()
    for _, _, did, lid, r, c in scored:
        if did in taken_docs or lid in used:
            continue
        taken_docs.add(did)
        used.add(lid)
        r["pick"] = c
        near = [x for x in r["cands"] if abs(x["days"]) <= SURE_DAYS]
        r["tick"] = abs(c["days"]) <= SURE_DAYS and (c["named"] and sum(x["named"] for x in near) == 1 or len(near) == 1)
        r["note"] = ("Same amount" + (", and the line names " + ", ".join(sorted(_tokens(r["d"]) & c["toks"]))[:60] if c["named"] else "")
                     + f", {abs(c['days'])} day(s) {'after' if c['days'] >= 0 else 'before'} the bill.")
        if not r["tick"]:
            r["note"] += " Other lines have the same amount: check it is this one."
    # 2) one cash/bank line for several receipts of this upload (tolls of one trip, receipts one person handed in)
    left = [r for r in todo if not r["pick"] and r["sign"] < 0 and r["d"].get("doc_type") == "in_receipt"]
    if len(left) >= 2:
        for l in sorted(lines, key=lambda x: x["date"]):
            if l["id"] in used or l["amount"] >= 0:
                continue
            ld = date.fromisoformat(l["date"])
            pool = [r for r in left if not r["pick"] and -1 <= (ld - date.fromisoformat(r["d"]["invoice_date"])).days <= 7
                    and _tokens(r["d"]) & l["toks"]]
            if len(pool) < 2:
                continue
            got = _subset([(r, int(round(abs(r["total"])))) for r in pool], int(round(-l["amount"])))
            if not got:
                continue
            used.add(l["id"])
            ids = [r["doc"]["id"] for r in got]
            words = set.intersection(*[_tokens(r["d"]) & l["toks"] for r in got])
            for r in got:
                r["pick"] = {**l, "days": (ld - date.fromisoformat(r["d"]["invoice_date"])).days, "named": True}
                r["group"] = ids
                r["tick"] = bool(words)
                r["note"] = (f"{len(got)} receipts together make this line exactly"
                             + (f" (all name {', '.join(sorted(words))})." if words else ". Check they belong together."))
    for r in rows:
        if r["block"] or r.get("done"):
            continue
        if not r["pick"] and r["sign"]:
            r["note"] = r["note"] or ("No bank or cash line with this amount yet. Upload the statement or cash book, "
                                      "or post it now and it is matched later.")
        if r["pick"]:
            r["steps"] += ["payment", "match"]


def _subset(cands: list[tuple[dict, int]], target: int, max_n: int = 8):
    """Smallest set of documents whose totals add up to target exactly (at least two)."""
    cands = sorted(cands, key=lambda x: -x[1])[:16]
    best = None

    def dfs(k, left, chosen):
        nonlocal best
        if left == 0 and len(chosen) >= 2:
            if best is None or len(chosen) < len(best):
                best = list(chosen)
            return
        if left < 0 or k == len(cands) or len(chosen) >= max_n or (best and len(chosen) >= len(best)):
            return
        chosen.append(cands[k][0])
        dfs(k + 1, left - cands[k][1], chosen)
        chosen.pop()
        dfs(k + 1, left, chosen)
    dfs(0, target, [])
    return best


def run(picks: dict[int, int | None]) -> list[str]:
    """picks: document id -> bank/cash line id (or None: only draft + post). Returns one sentence per document.
    Order per document: create the draft, post, record the payment on the line's date in the line's journal, match."""
    out = []
    groups: dict[int, list[int]] = {}
    for did, lid in picks.items():
        doc = store.q1("SELECT * FROM documents WHERE id=?", (did,))
        name = (store.jload(doc["data"], {}).get("ref") or f"document #{did}") if doc else f"document #{did}"
        try:
            if not doc:
                raise ValueError("not found")
            if not doc["odoo_id"]:
                bills.create_draft(did)
                doc = store.q1("SELECT * FROM documents WHERE id=?", (did,))
            mv = odoo().read("account.move", [doc["odoo_id"]], ["state", "name"])[0]
            if mv["state"] == "draft":
                bills.post(did)
            if not lid:
                out.append(f"{name}: posted.")
                continue
            booked = bank.booked_lines_for(doc["odoo_id"])
            if booked:
                out.append(f"{name}: posted, but not paid, so the cost is not counted twice: {bank.booked_text(booked)}.")
                continue
            groups.setdefault(lid, []).append(did)
        except Exception as e:
            out.append(f"{name}: stopped: {e}")
    for lid, dids in groups.items():
        try:
            out.append(_pay_and_match(lid, dids))
        except Exception as e:
            out.append(f"Line {lid}: stopped: {e}")
    return out


@guarded("line")
def _pay_and_match(line_id: int, doc_ids: list[int]) -> str:
    o = odoo()
    docs = [store.q1("SELECT * FROM documents WHERE id=?", (i,)) for i in doc_ids]
    st = o.read("account.bank.statement.line", [line_id], ["is_reconciled", "amount", "journal_id", "date", "payment_ref"])[0]
    if st["is_reconciled"]:
        raise ValueError("this bank/cash line was matched meanwhile.")
    items = o.search_read("account.move.line", [["move_id", "in", [d["odoo_id"] for d in docs]], ["reconciled", "=", False],
                                                 ["account_id.account_type", "in", ["asset_receivable", "liability_payable"]]],
                          ["id", "amount_residual", "move_id"])
    if len({i["move_id"][0] for i in items}) != len(docs):
        raise ValueError("one of them is already paid in Odoo. Refresh the page.")
    if abs(rnd(sum(i["amount_residual"] for i in items), 2) - rnd(st["amount"], 2)) >= 0.5:
        raise ValueError(f"they no longer add up to the line {yen(st['amount'])}. Refresh the page.")
    names = ", ".join(i["move_id"][1] for i in items)
    if len(items) > 1:
        bank.pay_receipts_with_line(line_id, [i["id"] for i in items])
    else:
        # step 1: the payment, kept as waiting so a failed match can be finished on the Match page
        p = bank.create_payment(items[0]["move_id"][0], st["journal_id"][0], st["date"])
        store.ex("INSERT OR REPLACE INTO pending_pay(line_id, items, payments, rest, rest_account, fee, at) VALUES(?,?,?,?,?,?,?)",
                 (line_id, store.jdump([p["item"]]), store.jdump([p["payment"]["name"]]), 0, None, 1, store.now()))
        bank.match_pending(line_id, None)
    store.ex(f"UPDATE documents SET paid_line=? WHERE id IN ({','.join('?' * len(doc_ids))})", (line_id, *doc_ids))
    store.log("upload finished", {"line": line_id, "text": st["payment_ref"], "documents": names})
    return f"{names}: paid from {st['journal_id'][1]} and matched with “{st['payment_ref']}” of {st['date']}."
