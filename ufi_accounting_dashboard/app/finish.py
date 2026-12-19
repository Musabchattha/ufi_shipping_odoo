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


def _docs(file_id: int | None, ids: list[int] | None = None) -> list[dict]:
    if ids:
        return store.q(f"SELECT * FROM documents WHERE id IN ({','.join('?' * len(ids))}) AND status!='skipped' ORDER BY id", ids)
    if file_id:
        return store.q("SELECT * FROM documents WHERE file_id=? AND status!='skipped' ORDER BY part, id", (file_id,))
    return store.q("SELECT * FROM documents WHERE status NOT IN ('skipped') ORDER BY id DESC LIMIT 500")


def _sign(t: str) -> int:
    return -1 if t in OUT_TYPES else 1 if t in IN_TYPES else 0


COMPANY_WORDS = {"TRD", "TRADING", "TRADE", "SHOJI", "SHOKAI", "KOGYO", "SANGYO", "UNYU", "LOGISTICS", "EXPRESS", "SERVICE",
                 "SERVICES", "MOTORS", "MOTOR", "AUTO", "CO", "LTD", "INC", "CORP", "KK", "GROUP", "INTERNATIONAL", "UFI", "SHIPPING"}


import re as _re0
_ABBR = _re0.compile(r"\b((?:[A-Za-z][.\s]){2,}[A-Za-z]\b\.?)")


def flat_abbr(text: str) -> str:
    """'E.A.A.' or 'E A A' -> 'EAA', so short company names count as names."""
    return _ABBR.sub(lambda m: _re0.sub(r"[.\s]", "", m.group(1)), text or "")


# words that say WHAT was bought, not WHO: they may support a suggestion but never make it "sure"
ACTIVITY_WORDS = {"DIESEL", "FUEL", "PETROL", "GASOLINE", "GAS", "OIL", "ADBLUE", "UREA", "YARD", "DRAYAGE", "INSTALLMENT",
                  "INSTALMENT", "ADVANCE", "GIGA", "HEAD", "BOARD", "PARTS", "PART", "REPAIR", "REPAIRS", "SALARY", "WAGES",
                  "RENT", "OFFICE", "PAYMENT", "TRANSFER", "CHARGE", "CHARGES", "FEE", "FEES", "PARKING", "TOLL", "TOLLS",
                  "HIGHWAY", "TRUCK", "TRAILER", "CONTAINER", "INSPECTION", "STORAGE", "FREIGHT", "SHIPPING", "TAX", "INSURANCE",
                  "CASH", "BANK", "RECEIPT", "INVOICE", "BILL", "TRIP", "LOAN", "DEPOSIT", "REFUND", "SUPPLIES", "TOOLS",
                  "FOOD", "MEAL", "LUNCH", "WATER", "ELECTRICITY", "PHONE", "INTERNET", "MAINTENANCE", "SERVICE", "TYRE", "TIRE"}


def strong(words: set[str]) -> set[str]:
    """The name words (person, shop, company) among shared words."""
    return {w for w in words if w not in ACTIVITY_WORDS}


def _text(d: dict) -> str:
    return flat_abbr(" ".join([d.get("spent_by") or "", d.get("partner_english") or "", d.get("partner_printed_name") or "", d.get("ref") or ""]
                              + [(l.get("english") or "") + " " + (l.get("description") or "") for l in d.get("lines") or []]))


def _conts(d: dict) -> set[str]:
    return bank.containers(_text(d))


def _tokens(d: dict, generic: set[str] = frozenset()) -> set[str]:
    """Name words that tie a document to a bank/cash text: who spent it, the shop or contact. Container numbers are
    compared on their own (see _cont_fit); company words and words printed on most documents of the upload (such as
    the trading company on every toll ticket) say nothing about which line it is."""
    return {w for w in bank.name_tokens(_text(d)) if w not in generic and w not in COMPANY_WORDS
            and not bank._CONT.fullmatch(w)}


def _cont_fit(a: set[str], b: set[str]) -> bool | None:
    """True: share a container (one-character slip allowed). False: both have containers and none fit. None: one has none."""
    if not a or not b:
        return None
    return any(x == y or bank.one_off(x, y) for x in a for y in b)


def _generic(rows: list[dict]) -> set[str]:
    """Words on most documents of this list (at least 3 and half of them): printed headers, not names."""
    from collections import Counter
    n = len(rows)
    c = Counter(w for r in rows for w in bank.name_tokens(_text(r["d"])))
    return {w for w, k in c.items() if n >= 3 and k >= max(3, n / 2)}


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


def _matches(doc: dict, d: dict, f: dict) -> bool:
    if f.get("spent_by") and (d.get("spent_by") or "").strip().lower() != f["spent_by"].lower():
        return False
    if f.get("doc_type") and d.get("doc_type") != f["doc_type"]:
        return False
    when = d.get("invoice_date") or ""
    if f.get("date_from") and (not when or when < f["date_from"]):
        return False
    if f.get("date_to") and (not when or when > f["date_to"]):
        return False
    if f.get("q"):
        hay = " ".join(str(x or "") for x in (d.get("partner_printed_name"), d.get("partner_english"), d.get("ref"), d.get("spent_by"),
                                              doc.get("odoo_name"), d.get("printed_total"), when,
                                              *((l.get("description") or "") + " " + (l.get("english") or "") for l in d.get("lines") or []))).lower()
        hay += " " + hay.replace(",", "")
        return all(w.replace(",", "").replace("¥", "") in hay for w in f["q"].lower().split())
    return True


def plan(file_id: int | None = None, ids: list[int] | None = None, filt: dict | None = None) -> list[dict]:
    docs = _docs(file_id, ids)
    if filt and any(filt.values()):
        docs = [x for x in docs if _matches(x, store.jload(x["data"], {}), filt)]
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
            checks = store.jload(doc["checks"], [])
            red = [c["text"] for c in checks if c["level"] == "error"]
            yellow = [c["text"] for c in checks if c["level"] == "warning"]
            r["checks"] = "\n".join(["✗ " + t for t in red] + ["! " + t for t in yellow])
            r["only_yellow"] = not red
            r["block"] = (f"{len(red)} red item(s) to fix" if red else
                          "Possible duplicate: check it on its page" if any(t.startswith("Possible duplicate") for t in yellow) else
                          f"{len(yellow)} warning(s) to confirm")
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
    generic = _generic(todo)
    for l in lines:
        l["conts"] = bank.containers(l["payment_ref"] or "")
        l["toks"] = {w for w in bank.name_tokens(l["payment_ref"] or "") if w not in generic and w not in COMPANY_WORDS
                     and not bank._CONT.fullmatch(w)}
    for r in todo:
        r["conts"], r["toks"] = _conts(r["d"]), _tokens(r["d"], generic)
    used: set[int] = set()
    # 1) one line for one document: exact amount, closest date; never across containers. Sure (ticked) only when the
    #    line names this document's container or person, and no other line in the week does too.
    scored = []
    for r in todo:
        want = rnd(r["sign"] * abs(r["total"]), 2)
        d0 = date.fromisoformat(r["d"]["invoice_date"])
        for l in lines:
            days = (date.fromisoformat(l["date"]) - d0).days
            if abs(l["amount"] - want) >= 0.5 or not -BEFORE <= days <= AFTER:
                continue
            fit = _cont_fit(r["conts"], l["conts"])
            if fit is False:
                continue
            words = r["toks"] & l["toks"]
            named = fit is True or bool(strong(words))          # only a container or a name makes it sure
            r["cands"].append({**l, "days": days, "named": named, "cont": fit is True, "words": sorted(words)})
        r["cands"].sort(key=lambda c: (not c["cont"], not c["named"], abs(c["days"])))
        for c in r["cands"]:
            scored.append((not c["cont"], not c["named"], abs(c["days"]), r["doc"]["id"], c["id"], r, c))
    scored.sort(key=lambda x: x[:5])
    taken_docs: set[int] = set()
    for *_, did, lid, r, c in scored:
        if did in taken_docs or lid in used:
            continue
        taken_docs.add(did)
        used.add(lid)
        r["pick"] = c
        rivals = [x for x in r["cands"] if x["id"] != c["id"] and x["named"] and abs(x["days"]) <= SURE_DAYS]
        r["tick"] = c["named"] and abs(c["days"]) <= SURE_DAYS and not rivals
        why = "same container" if c["cont"] else ("the line names " + ", ".join(c["words"])[:60]) if c["named"] else ""
        r["note"] = f"Same amount{', ' + why if why else ''}, {abs(c['days'])} day(s) {'after' if c['days'] >= 0 else 'before'} the bill."
        if not r["tick"]:
            r["note"] += " Not sure: check it is this line." if not c["named"] else " Another line also fits: check it is this one."
    # 2) one cash/bank line for several receipts of this upload (the tolls of one trip): only receipts of ONE day, and
    #    when the line has a container, only that container's receipts; a receipt with another container never joins
    left = [r for r in todo if not r["pick"] and r["sign"] < 0 and r["d"].get("doc_type") == "in_receipt"]
    if len(left) >= 2:
        for l in sorted(lines, key=lambda x: x["date"]):
            if l["id"] in used or l["amount"] >= 0:
                continue
            ld = date.fromisoformat(l["date"])
            pool = []
            for r in left:
                if r["pick"] or not 0 <= (ld - date.fromisoformat(r["d"]["invoice_date"])).days <= 3:
                    continue
                fit = _cont_fit(r["conts"], l["conts"])
                if l["conts"]:
                    if fit:
                        pool.append(r)
                elif r["toks"] & l["toks"] and len(r["conts"]) <= 1:
                    pool.append(r)
            by_key: dict = {}
            for r in pool:   # one day, one container per group
                key = (r["d"]["invoice_date"], next(iter(sorted(r["conts"])), "") if not l["conts"] else "")
                by_key.setdefault(key, []).append(r)
            for key, grp in sorted(by_key.items()):
                if len(grp) < 2:
                    continue
                got = _subset([(r, int(round(abs(r["total"])))) for r in grp], int(round(-l["amount"])))
                if not got:
                    continue
                used.add(l["id"])
                ids = [r["doc"]["id"] for r in got]
                by_cont = bool(l["conts"])
                words = set.intersection(*[r["toks"] & l["toks"] for r in got]) if not by_cont else set()
                for r in got:
                    r["pick"] = {**l, "days": (ld - date.fromisoformat(r["d"]["invoice_date"])).days, "named": True}
                    r["group"] = ids
                    r["tick"] = by_cont      # sure only when the line's container is on every ticket
                    r["note"] = (f"{len(got)} receipts of {key[0]} together make this line exactly"
                                 + (f", all for container {', '.join(sorted(l['conts']))}." if by_cont else
                                    f" (all name {', '.join(sorted(words))}). No container to confirm it: check they belong together."))
                break
    # a ticket whose container's cash line is already booked straight to a cost account: probably counted already
    from .reconcile import _covered
    for r in rows:
        if r["pick"] and r.get("conts") and abs(abs(r["pick"]["amount"]) - abs(r["total"])) >= 0.5:
            try:
                cov = _covered(odoo(), r["conts"], r["d"].get("invoice_date"), r["total"])
            except Exception:
                cov = ""
            if cov:
                r["pick"], r["tick"], r["group"] = None, False, None
                r["note"] = f"Not paid from a line: probably counted already, {cov}. Check it on Fix bookings."
    for r in rows:
        if r["block"] or r.get("done"):
            continue
        if not r["pick"] and r["sign"]:
            r["note"] = r["note"] or ("No bank or cash line fits yet (same amount, and never another container's line). "
                                      "Upload the statement or cash book, or post it now; tickets that only cover part of a "
                                      "line are matched on the Match page.")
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


PAY_LABELS = {
    "matched": ("green", "Matched with bank/cash"),
    "waiting": ("yellow", "Paid, bank line not matched yet"),
    "partial": ("yellow", "Part paid"),
    "unpaid": ("red", "Not paid yet"),
    "not_posted": ("", "Not posted yet"),
    "reversed": ("", "Reversed"),
    "duplicate": ("", "Duplicate of an entry already in Odoo"),
}
import re as _re
_DUP = _re.compile(r"^Already in Odoo: (\S+)")


def pay_status(docs: list[dict]) -> dict[int, str]:
    """Payment state of each document, from Odoo: matched (its payment is matched with a bank/cash line), waiting
    (paid by a payment whose bank/cash line is not matched yet, or step 1 done), part paid, not paid, not posted."""
    # a second upload of something already in Odoo: show the original's payment state instead of "not posted"
    dup_of, dup_names = {}, {}
    for d in docs:
        if d.get("odoo_id"):
            continue
        for c in store.jload(d.get("checks"), []) if d.get("checks") else []:
            if c.get("level") == "error" and c.get("text", "").startswith("Already in Odoo"):
                if c.get("dup_of"):
                    dup_of[d["id"]] = c["dup_of"]
                else:
                    m = _DUP.match(c["text"])
                    if m and m.group(1) != "draft":
                        dup_names[d["id"]] = m.group(1)
                break
    o = odoo() if (docs and (any(d.get("odoo_id") for d in docs) or dup_of or dup_names)) else None
    if dup_names:
        found = {m["name"]: m["id"] for m in o.search_read("account.move", [["name", "in", sorted(set(dup_names.values()))]], ["name"])}
        for did, n in dup_names.items():
            if n in found:
                dup_of[did] = found[n]
    ids = sorted({d["odoo_id"] for d in docs if d.get("odoo_id")} | set(dup_of.values()))
    moves = {}
    if ids:
        for m in o.read("account.move", ids, ["state", "payment_state", "name"]):
            moves[m["id"]] = m
    out = {}
    for d in docs:
        if d["id"] in dup_of or d["id"] in dup_names:
            m = moves.get(dup_of.get(d["id"]))
            what = "" if not m else (" · " + ("draft" if m["state"] != "posted" else {"paid": "matched", "in_payment": "paid, bank line not matched",
                                                                                     "partial": "part paid"}.get(m["payment_state"], "not paid")))
            d["dup_note"] = f"Duplicate of {m['name'] if m else dup_names.get(d['id'], 'an entry in Odoo')}{what}"
            out[d["id"]] = "duplicate"
            continue
        m = moves.get(d.get("odoo_id"))
        if not m or m["state"] != "posted":
            out[d["id"]] = "not_posted"
        elif m["payment_state"] == "reversed":
            out[d["id"]] = "reversed"
        elif m["payment_state"] == "paid":
            out[d["id"]] = "matched"
        elif m["payment_state"] == "in_payment":
            out[d["id"]] = "waiting"
        elif m["payment_state"] == "partial":
            out[d["id"]] = "partial"
        else:
            out[d["id"]] = "unpaid"
    return out
