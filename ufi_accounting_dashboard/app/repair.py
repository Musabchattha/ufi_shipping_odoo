"""Find bank/cash lines booked to the wrong kind of account and put them right, only when you press Fix."""
from __future__ import annotations

from . import bank, learn, store
from .core import odoo, ref_data


def _dashboard_fee_lines(fee_id: int) -> set[int]:
    ids = set()
    for r in store.q("SELECT detail FROM log WHERE action='booked to account'"):
        d = store.jload(r["detail"], {})
        if d.get("account_id") == fee_id and d.get("bank_line"):
            ids.add(int(d["bank_line"]))
    return ids


def wrong_lines() -> list[dict]:
    """Bank/cash lines whose other side is
    - an outstanding payments/receipts (or other open-item) account with no payment behind it, or
    - the bank fee account although the text is no bank fee (booked by the dashboard)."""
    o, rd = odoo(), ref_data()
    jids = [j["id"] for j in rd["bank_journals"]]
    xacc = None
    try:
        xacc = bank.transfer_account()
    except Exception:
        pass
    open_acc = [a["id"] for a in rd["accounts"] if a.get("reconcile") and a["account_type"] not in ("asset_receivable", "liability_payable")
                and not (xacc and a["id"] == xacc["id"]) and a["id"] not in bank.blocked_ids(rd)]
    found = {}
    if open_acc:
        for a in o.search_read("account.move.line", [["account_id", "in", open_acc], ["reconciled", "=", False], ["parent_state", "=", "posted"],
                                                     ["journal_id", "in", jids], ["move_id.statement_line_id", "!=", False]],
                               ["move_id", "account_id", "balance"]):
            found[a["move_id"][0]] = {"aml": a, "why": "Booked to a payment account, but no payment is behind it"}
    fee = rd["acc_by_code"].get(store.get_setting("fee_account_code", "620000"))
    fee_lines = _dashboard_fee_lines(fee["id"]) if fee else set()
    st_fee = o.read("account.bank.statement.line", list(fee_lines), ["move_id", "payment_ref"]) if fee_lines else []
    fee_moves = {s["move_id"][0] for s in st_fee if not bank.is_bank_fee(s["payment_ref"] or "")}
    if fee_moves:
        amls = o.search_read("account.move.line", [["move_id", "in", list(fee_moves)]], ["move_id", "account_id", "balance"])
        for m in fee_moves:
            mine = [a for a in amls if a["move_id"][0] == m and a["account_id"][0] == fee["id"]]
            others = [a for a in amls if a["move_id"][0] == m and a["account_id"][0] != fee["id"]]
            if len(mine) == 1 and len(others) == 1:      # plain booking, not an ATM withdrawal with its fee split off
                found.setdefault(m, {"aml": mine[0], "why": "Booked to bank fees, but the text is not a bank fee"})
    if not found:
        return []
    lines = o.search_read("account.bank.statement.line", [["move_id", "in", list(found)]],
                          ["date", "payment_ref", "amount", "journal_id", "move_id", "partner_id"], order="date,id")
    hist = {}
    out = []
    for l in lines:
        f = found[l["move_id"][0]]
        jid = l["journal_id"][0]
        if jid not in hist:
            try:
                hist[jid] = [h for h in learn.bank_history(jid) if h.get("move_id") not in found]   # not the wrong ones
            except Exception:
                hist[jid] = []
        g = learn.bank_guess(l["payment_ref"] or "", l["amount"], hist[jid]) or {}
        sug = g.get("account_id") if g.get("account_id") and g["account_id"] != f["aml"]["account_id"][0] \
            and bank.bookable(g["account_id"], l["payment_ref"] or "", rd) else None
        out.append({**l, "aml_id": f["aml"]["id"], "wrong": f["aml"]["account_id"], "why": f["why"], "suggest": sug,
                    "sample": g.get("sample") if sug else None, "examples": g.get("examples") if sug else None})
    return out


def fix(line_id: int, aml_id: int, account_id: int) -> None:
    """Point the wrong side of one bank/cash line to the right account: reset to draft, change, post again."""
    o, rd = odoo(), ref_data()
    st = o.read("account.bank.statement.line", [line_id], ["move_id", "payment_ref", "amount"])[0]
    if not bank.bookable(account_id, st["payment_ref"] or "", rd):
        raise ValueError("That account cannot take a bank/cash line straight; pick the cost or income account.")
    a = o.read("account.move.line", [aml_id], ["move_id", "account_id", "reconciled"])
    if not a or a[0]["move_id"][0] != st["move_id"][0] or a[0]["reconciled"]:
        raise ValueError("This line was changed in Odoo since; refresh the page.")
    old = a[0]["account_id"]
    move_id = st["move_id"][0]
    o.call("account.move", "button_draft", ids=[move_id])
    try:
        o.write("account.move.line", [aml_id], {"account_id": account_id})
    finally:
        o.call("account.move", "action_post", ids=[move_id])
    store.ex("INSERT OR REPLACE INTO account_memory(text, account_id) VALUES(?,?)", (bank.norm(st["payment_ref"] or ""), account_id))
    learn.clear()
    store.log("booking corrected", {"bank_line": line_id, "text": st["payment_ref"], "amount": st["amount"],
                                    "from": old[1] if old else None, "to_account_id": account_id})
