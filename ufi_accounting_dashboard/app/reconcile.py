"""Reconcile screen helpers: find what a bank/cash line pays (Odoo open items, unmatched payments, or uploaded
bills/receipts/invoices not posted yet) and do the whole job for a ticked line in one press."""
from __future__ import annotations

from datetime import date

from . import bank, finish, store
from .core import guarded, odoo, ref_data, rnd, yen

DOC_STATES = ("ready", "draft", "posted", "needs_review")


def _amount_q(q: str):
    t = (q or "").replace(",", "").replace("¥", "").replace("￥", "").strip()
    try:
        return abs(float(t))
    except ValueError:
        return None


def find(line_id: int, q: str = "") -> dict:
    """Candidates for one line. Empty q: same amount (within the fee tolerance). A number: that amount. Text: contact,
    number, reference or shop name. Only the right side: money in pays customer invoices, money out pays bills."""
    o = odoo()
    st = o.read("account.bank.statement.line", [line_id], ["amount", "date", "payment_ref", "is_reconciled"])[0]
    if st["is_reconciled"]:
        return {"error": "This line is already matched in Odoo. Refresh the page.", "candidates": []}
    amt = rnd(st["amount"], 2)
    tol = float(store.get_setting("fee_tolerance", "1000") or 0)
    want = _amount_q(q)
    text = (q or "").strip() if want is None else ""
    out = []
    # 1) Odoo: open invoices/bills/receipts (need a payment) and payments not matched yet (only a match)
    base = [["reconciled", "=", False], ["parent_state", "=", "posted"], ["amount_residual", "!=", 0],
            ["amount_residual", ">" if amt > 0 else "<", 0]]
    if want is not None:
        lo, hi = sorted([(1 if amt > 0 else -1) * want - 0.5, (1 if amt > 0 else -1) * want + 0.5])
        base += [["amount_residual", ">=", lo], ["amount_residual", "<=", hi]]
    elif not text:
        # the item may be up to the fee tolerance bigger than the line (a bank fee taken off), never smaller
        lo, hi = sorted([amt, amt + tol])
        base += [["amount_residual", ">=", lo - 0.5], ["amount_residual", "<=", hi + 0.5]]
    if text:
        base += ["|", "|", "|", ["partner_id.name", "ilike", text], ["move_id.name", "ilike", text], ["move_id.ref", "ilike", text],
                 ["name", "ilike", text]]
    fields = ["move_id", "move_name", "partner_id", "date", "ref", "amount_residual", "account_id", "name"]
    items = o.search_read("account.move.line", base + [["account_id.account_type", "in", ["asset_receivable", "liability_payable"]]],
                          fields, limit=25, order="date desc")
    pays = o.search_read("account.move.line", base + [["account_id.reconcile", "=", True], ["payment_id", "!=", False],
                                                      ["account_id.account_type", "not in", ["asset_receivable", "liability_payable"]]],
                         fields, limit=15, order="date desc")
    for i in items:
        out.append({"kind": "item", "id": i["id"], "label": f"{i['move_name']}" + (f" ({i['ref']})" if i["ref"] else ""),
                    "who": i["partner_id"][1] if i["partner_id"] else "", "date": i["date"], "amount": i["amount_residual"],
                    "note": "open in Odoo: Reconcile makes the payment and matches"})
    for i in pays:
        out.append({"kind": "payment", "id": i["id"], "label": i["move_name"], "who": i["partner_id"][1] if i["partner_id"] else "",
                    "date": i["date"], "amount": i["amount_residual"], "note": "payment already in Odoo: Reconcile only matches it"})
    # 2) uploaded documents not posted yet (posted ones still unpaid are already in 1)
    sign = 1 if amt > 0 else -1
    lconts = bank.containers(st["payment_ref"] or "")
    ltoks = {w for w in bank.name_tokens(st["payment_ref"] or "") if w not in finish.COMPANY_WORDS and not bank._CONT.fullmatch(w)}
    for d in store.q("SELECT * FROM documents WHERE status IN ('ready','draft','needs_review') AND paid_line IS NULL ORDER BY id DESC LIMIT 3000"):
        x = store.jload(d["data"], {})
        if finish._sign(x.get("doc_type") or "") != sign or not x.get("printed_total"):
            continue
        if any(c.get("text", "").startswith("Already in Odoo") for c in store.jload(d["checks"], [])):
            continue        # a second upload of something already in Odoo
        tot = abs(x["printed_total"])
        fit = finish._cont_fit(finish._conts(x), lconts)
        named = bool(finish._tokens(x) & ltoks)
        if want is not None and abs(tot - want) >= 0.5:
            continue
        try:
            days = (date.fromisoformat(st["date"]) - date.fromisoformat(x.get("invoice_date") or "")).days
        except ValueError:
            days = 0
        if want is None and not text:
            # empty search: the same amount (dated up to 30 days before / 7 after), or, for a line paying several
            # tickets, a smaller document with the line's container; a name alone only within 3 days and only when the
            # line has no container. Never another container's, never unrelated shops.
            if fit is False:
                continue
            exact = abs(tot - abs(amt)) < 0.5 and -7 <= days <= 30
            part = tot < abs(amt) and (fit is True or (named and not lconts and abs(days) <= 3))
            if not exact and not part:
                continue
        if text and not finish._matches(d, x, {"q": text}):
            continue
        # a document of exactly this line's amount is this line's own paper, never "counted already" elsewhere
        covered = "" if abs(tot - abs(amt)) < 0.5 else _covered(o, finish._conts(x), x.get("invoice_date"), tot)
        checks = store.jload(d["checks"], [])
        red = any(c["level"] == "error" for c in checks)
        dup = any(c["level"] == "warning" and c["text"].startswith("Possible duplicate") for c in checks)
        blocked = d["status"] == "needs_review"
        out.append({"kind": "doc", "id": d["id"], "label": f"#{d['id']} " + (x.get("ref") or ""),
                    "who": x.get("partner_english") or x.get("partner_printed_name") or "", "date": x.get("invoice_date") or "",
                    "amount": sign * tot, "blocked": blocked or bool(covered), "can_ack": blocked and not red and not dup and not covered,
                    "cont": fit is True,
                    "note": (f"probably counted already: {covered}" if covered else ("red items to fix on its page" if red else "possible duplicate: check it on its page" if dup else
                              "warnings to confirm: press ✓") if blocked else
                             ("draft in Odoo" if d["odoo_id"] else "not in Odoo yet") + ": Reconcile will post, pay and match it")})
    # the line's container: Odoo entries that name it too
    if lconts and want is None and not text:
        seen = {(c["kind"], c["id"]) for c in out}
        for cn in sorted(lconts):
            for i in o.search_read("account.move.line", [["reconciled", "=", False], ["parent_state", "=", "posted"],
                                                         ["amount_residual", "<" if amt < 0 else ">", 0],
                                                         ["account_id.account_type", "in", ["asset_receivable", "liability_payable"]],
                                                         "|", ["move_id.ref", "ilike", cn], ["name", "ilike", cn]], fields, limit=20):
                if ("item", i["id"]) not in seen and abs(i["amount_residual"]) <= abs(amt) + 0.5:
                    out.append({"kind": "item", "id": i["id"], "label": f"{i['move_name']}" + (f" ({i['ref']})" if i["ref"] else ""),
                                "who": i["partner_id"][1] if i["partner_id"] else "", "date": i["date"], "amount": i["amount_residual"],
                                "cont": True, "note": "open in Odoo, same container: Reconcile makes the payment and matches"})
    # closest date first, exact amounts first
    d0 = date.fromisoformat(st["date"])

    def key(c):
        try:
            days = abs((date.fromisoformat(c["date"]) - d0).days)
        except (TypeError, ValueError):
            days = 999
        return (not c.get("cont"), abs(abs(c["amount"]) - abs(amt)) >= 0.5, days)
    out.sort(key=key)
    return {"line": {"id": line_id, "amount": amt, "date": st["date"], "text": st["payment_ref"]}, "candidates": out[:40],
            "container": ", ".join(sorted(lconts))}


_cov_cache: dict = {}


def _covered(o, conts: set[str], when: str | None, amount: float) -> str:
    """A cash/bank line for this ticket's container, dated 3 days before to 10 after, is already reconciled with a
    cost line straight to a cost account (e.g. 500006) of at least this ticket's amount: the ticket's cost is
    probably in Odoo already. Returns a sentence, or ''."""
    if not conts or not when or not amount:
        return ""
    try:
        d0 = date.fromisoformat(when)
    except ValueError:
        return ""
    from datetime import timedelta
    import time
    amount = abs(amount)
    for cn in sorted(conts):
        key = (cn, when)
        hit = _cov_cache.get(key)
        if hit and hit[0] > time.time() - 60:
            costs = hit[1]
        else:
            jids = [j["id"] for j in ref_data()["bank_journals"]]
            lines = o.search_read("account.bank.statement.line", [
                ["journal_id", "in", jids], ["is_reconciled", "=", True], ["amount", "<", 0], ["payment_ref", "ilike", cn[4:]],
                ["date", ">=", (d0 - timedelta(days=3)).isoformat()], ["date", "<=", (d0 + timedelta(days=10)).isoformat()]],
                ["date", "payment_ref", "move_id", "journal_id"], limit=10)
            costs = []
            if lines:
                by = {l["move_id"][0]: l for l in lines}
                for c in o.search_read("account.move.line", [["move_id", "in", list(by)],
                                                             ["account_id.account_type", "in", list(bank.COST_TYPES)]],
                                       ["move_id", "account_id", "balance"]):
                    l = by[c["move_id"][0]]
                    costs.append((abs(c["balance"]), f"{l['journal_id'][1]} {l['date']} “{l['payment_ref']}” is already booked straight to "
                                                     f"{c['account_id'][1]} (¥{abs(c['balance']):,.0f})"))
            _cov_cache[key] = (time.time(), costs)
        for bal, text in costs:
            if bal >= amount - 0.5:
                return text
    return ""


def doc_suggestions(lines: list[dict]) -> dict[int, dict]:
    """For lines with no Odoo suggestion: an uploaded document (not posted yet) with exactly this amount, dated up to
    30 days before / 7 after, that shares the container or a name (person, shop, company) with the line; never
    another container's. Each document goes to one line only, across all bank and cash journals."""
    docs = []
    for d in store.q("SELECT * FROM documents WHERE status IN ('ready','draft','needs_review') AND paid_line IS NULL ORDER BY id DESC LIMIT 3000"):
        x = store.jload(d["data"], {})
        checks = store.jload(d["checks"], [])
        if any(c.get("text", "").startswith("Already in Odoo") for c in checks):
            continue        # a second upload of something already in Odoo
        if x.get("printed_total") and x.get("invoice_date") and finish._sign(x.get("doc_type") or ""):
            d = dict(d)
            d["_red"] = any(c["level"] == "error" for c in checks)
            d["_dup"] = any(c["level"] == "warning" and c["text"].startswith("Possible duplicate") for c in checks)
            docs.append((d, x))
    if not docs or not lines:
        return {}
    # the other journals' open lines too, so one document is not offered in two places
    mine = {l["id"] for l in lines}
    try:
        amounts = sorted({rnd(finish._sign(x["doc_type"]) * abs(x["printed_total"]), 2) for _, x in docs})
        others = odoo().search_read("account.bank.statement.line", [["journal_id", "in", [j["id"] for j in ref_data()["bank_journals"]]],
                                                                    ["is_reconciled", "=", False], ["amount", "in", amounts]],
                                    ["date", "payment_ref", "amount"], limit=5000)
    except Exception:
        others = []
    pool = list(lines) + [l for l in others if l["id"] not in mine]
    generic = finish._generic([{"d": x} for _, x in docs])
    tok = lambda text: {w for w in bank.name_tokens(finish.flat_abbr(text or "")) if w not in generic and w not in finish.COMPANY_WORDS
                        and not bank._CONT.fullmatch(w)}
    scored = []
    for l in pool:
        ld = date.fromisoformat(l["date"])
        lc = bank.containers(l["payment_ref"] or "")
        lt = tok(l["payment_ref"])
        for d, x in docs:
            if abs(finish._sign(x["doc_type"]) * abs(x["printed_total"]) - l["amount"]) >= 0.5:
                continue
            days = (ld - date.fromisoformat(x["invoice_date"])).days
            if not -7 <= days <= 30:
                continue
            fit = finish._cont_fit(finish._conts(x), lc)
            if fit is False:
                continue
            words = finish._tokens(x, generic) & lt
            if not (fit is True or words):
                continue        # the same amount alone is no evidence (office software vs a fuel receipt)
            scored.append(((d["status"] == "needs_review", fit is not True, not finish.strong(words), abs(days)), l, d, x, fit is True, words, days))
    scored.sort(key=lambda z: (z[0], z[1]["id"], z[2]["id"]))
    out, used_d, used_l = {}, set(), set()
    for k, l, d, x, cont, words, days in scored:
        if d["id"] in used_d or l["id"] in used_l:
            continue
        if finish._conts(x) and abs(abs(x["printed_total"]) - abs(l["amount"])) >= 0.5 and \
                _covered(odoo(), finish._conts(x), x.get("invoice_date"), x["printed_total"]):
            continue
        used_d.add(d["id"])
        used_l.add(l["id"])
        if l["id"] not in mine:
            continue        # it belongs to a line in another journal
        held = d["status"] == "needs_review"
        out[l["id"]] = {"doc": d, "d": x, "sure": abs(days) <= 7 and not held and (cont or bool(finish.strong(words))), "held": held,
                        "can_ack": held and not d["_red"] and not d["_dup"],
                        "held_why": ("red items to fix on its page" if d["_red"] else "possible duplicate: check it on its page"
                                     if d["_dup"] else "warnings to confirm"),
                        "why": ("same container" if cont else ("the line names " if finish.strong(words) else "only a shared word: ")
                                + ", ".join(sorted(words))[:40]) + f", {abs(days)} day(s) apart"}
    return out


@guarded("line")
def reconcile_mix(line_id: int, item_ids: list[int], doc_ids: list[int], fee_account_id: int | None) -> str:
    """One bank/cash line against any mix of: Odoo invoices/bills/receipts (a payment is made for each), payments
    already in Odoo (only matched) and uploaded documents (created, posted, then paid). Everything is checked before
    anything is created: right side, and the total within the fee tolerance of the line (the gap goes to bank fees).
    If something fails after payments were made, they wait as step 2 on this page."""
    from . import bills
    o = odoo()
    st = o.read("account.bank.statement.line", [line_id], ["is_reconciled", "amount", "journal_id", "date", "payment_ref"])[0]
    if st["is_reconciled"]:
        raise ValueError("this line is already matched in Odoo")
    amt = rnd(st["amount"], 2)
    tol = float(store.get_setting("fee_tolerance", "1000") or 0)
    items = o.read("account.move.line", item_ids, ["amount_residual", "reconciled", "parent_state", "move_id", "move_name",
                                                   "account_id", "payment_id"]) if item_ids else []
    if len(items) != len(item_ids) or any(i["reconciled"] or i["parent_state"] != "posted" or not i["amount_residual"] for i in items):
        raise ValueError("one of the picked entries was paid or changed in Odoo; search again")
    docs = [store.q1("SELECT * FROM documents WHERE id=?", (d,)) for d in doc_ids]
    if any(not d for d in docs):
        raise ValueError("a picked document is gone; search again")
    total = sum(i["amount_residual"] for i in items)
    for d in docs:
        x = store.jload(d["data"], {})
        s = finish._sign(x.get("doc_type") or "")
        if not s or not x.get("printed_total"):
            raise ValueError(f"document #{d['id']} has no total or type")
        if d["status"] == "needs_review":
            raise ValueError(f"document #{d['id']} needs your check first")
        total += s * abs(x["printed_total"])
    for i in items:
        if (i["amount_residual"] > 0) != (amt > 0):
            raise ValueError(f"{i['move_name']} is on the other side (money in pays invoices, money out pays bills)")
    gap = rnd(total - amt, 2)
    if abs(gap) >= 0.5 and (abs(gap) > tol or not fee_account_id):
        raise ValueError(f"the picked entries come to {yen(total)} but the line is {yen(amt)} (difference {yen(gap)}, allowed "
                         f"{yen(tol)}). Nothing was changed")
    # every document is checked before the first one is created or posted, so nothing is left half done
    for d in docs:
        bills.recheck(d["id"])
        d2 = store.q1("SELECT * FROM documents WHERE id=?", (d["id"],))
        okay, why = bills.can_post(d2)
        if not okay and not (d2["odoo_id"] and d2["status"] == "posted"):
            raise ValueError(f"document #{d['id']}: {why} Nothing was changed")
        x = store.jload(d2["data"], {})
        if abs(abs(x["printed_total"]) - abs(amt)) >= 0.5:
            cov = _covered(o, finish._conts(x), x.get("invoice_date"), x["printed_total"])
            if cov:
                raise ValueError(f"document #{d['id']} is probably counted already: {cov}. Nothing was changed")
        if d2["odoo_id"] and bank.booked_lines_for(d2["odoo_id"]):
            raise ValueError(f"document #{d['id']}: its cost may already be booked straight on another line. Nothing was changed")
    # 1) uploaded documents: create + post, then their open item joins the list
    for d in docs:
        if not d["odoo_id"]:
            bills.create_draft(d["id"])
            d = store.q1("SELECT * FROM documents WHERE id=?", (d["id"],))
        if o.read("account.move", [d["odoo_id"]], ["state"])[0]["state"] == "draft":
            bills.post(d["id"])
        if bank.booked_lines_for(d["odoo_id"]):
            raise ValueError(f"document #{d['id']} was posted but not paid: its cost may already be booked on another line")
        got = o.search_read("account.move.line", [["move_id", "=", d["odoo_id"]], ["reconciled", "=", False],
                                                  ["account_id.account_type", "in", ["asset_receivable", "liability_payable"]]],
                            ["id", "amount_residual", "move_id", "move_name", "account_id", "payment_id"])
        items += got
    # 2) a payment for each open invoice/bill/receipt, in the line's journal on its date; existing payments as they are
    outs, made = [], []
    try:
        for i in items:
            atype = (ref_data()["acc_by_id"].get(i["account_id"][0]) or {}).get("account_type")
            if atype in ("asset_receivable", "liability_payable"):
                p = bank.create_payment(i["move_id"][0], st["journal_id"][0], st["date"])
                outs.append(p["item"])
                made.append(p["payment"]["name"])
            else:
                outs.append(i["id"])
    finally:
        if made:
            store.ex("INSERT OR REPLACE INTO pending_pay(line_id, items, payments, rest, rest_account, fee, at) VALUES(?,?,?,?,?,?,?)",
                     (line_id, store.jdump(outs), store.jdump(made), 0, None, 1, store.now()))
    # 3) match the line with all of them; a small gap goes to the fee account
    bank.reconcile(line_id, outs, fee_account_id)
    store.ex("DELETE FROM pending_pay WHERE line_id=?", (line_id,))
    if doc_ids:
        store.ex(f"UPDATE documents SET paid_line=? WHERE id IN ({','.join('?' * len(doc_ids))})", (line_id, *doc_ids))
    store.log("line reconciled with several", {"line": line_id, "text": st["payment_ref"], "items": [i.get("move_name") for i in items],
                                               "payments": made, "difference": gap})
    return f"“{st['payment_ref']}”: {len(items)} entr{'y' if len(items) == 1 else 'ies'}" + (f", {len(made)} payment(s) made" if made else "")
