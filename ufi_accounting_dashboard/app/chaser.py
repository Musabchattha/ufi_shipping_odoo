"""Missing-bill chaser: money paid out of bank or cash that has no bill behind it yet.

A payment line counts as "no bill" when, in Odoo:
- it is not matched yet (still on the suspense account), or
- it was booked straight to a cost/expense account and the entry has no document attached, or
- it went to a vendor's payable account but is not matched to any bill (paid on account).
Bank fees, internal transfers and accounts listed in Settings are left out.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta

from . import bank, store
from . import contacts
from .core import odoo, ref_data, rnd

COST_TYPES = {"expense", "expense_direct_cost", "expense_depreciation", "asset_prepayments"}


def skip_codes() -> set[str]:
    codes = {store.get_setting("fee_account_code", "620000")}
    x = bank.transfer_account()
    if x:
        codes.add(x["code"])
    codes |= {c.strip() for c in (store.get_setting("chaser_skip_codes", "") or "").replace(";", ",").split(",") if c.strip()}
    return codes


def missing(date_from: str | None = None, date_to: str | None = None, journal_id: int | None = None) -> list[dict]:
    rd = ref_data()
    o = odoo()
    date_to = date_to or date.today().isoformat()
    date_from = date_from or (date.fromisoformat(date_to) - timedelta(days=90)).isoformat()
    journals = [j for j in rd["bank_journals"] if not journal_id or j["id"] == journal_id]
    if not journals:
        return []
    jinfo = {j["id"]: j for j in o.read("account.journal", [j["id"] for j in journals], ["name", "default_account_id", "suspense_account_id"])}
    lines = o.search_read("account.bank.statement.line", [["journal_id", "in", list(jinfo)], ["amount", "<", 0],
                                                          ["date", ">=", date_from], ["date", "<=", date_to]],
                          ["date", "payment_ref", "amount", "journal_id", "move_id", "partner_id", "is_reconciled"], order="date,id")
    if not lines:
        return []
    move_ids = [l["move_id"][0] for l in lines]
    amls = []
    for i in range(0, len(move_ids), 400):
        amls += o.search_read("account.move.line", [["move_id", "in", move_ids[i:i + 400]]],
                              ["move_id", "account_id", "balance", "reconciled", "amount_residual", "partner_id"])
    by_move = defaultdict(list)
    for a in amls:
        by_move[a["move_id"][0]].append(a)
    attached = set()
    for i in range(0, len(move_ids), 400):
        for att in o.search_read("ir.attachment", [["res_model", "=", "account.move"], ["res_id", "in", move_ids[i:i + 400]]], ["res_id"]):
            attached.add(att["res_id"])
    skip = skip_codes()
    asked = {r["line_id"]: r for r in store.q("SELECT * FROM chaser")}
    out = []
    for l in lines:
        j = jinfo[l["journal_id"][0]]
        liq = j["default_account_id"][0] if j["default_account_id"] else None
        susp = j["suspense_account_id"][0] if j["suspense_account_id"] else None
        other = [a for a in by_move[l["move_id"][0]] if a["account_id"][0] != liq]
        text = l["payment_ref"] or ""
        if bank.looks_like_transfer(text) or any(bank.norm(w) in bank.norm(text) for w in bank.FEE_WORDS):
            continue
        # matched to a bill, a payment (outstanding payments account) or anything else in Odoo: it has its paperwork
        if any(a["reconciled"] for a in other):
            continue
        why = None
        for a in other:
            acc = rd["acc_by_id"].get(a["account_id"][0], {})
            if acc.get("code") in skip:
                why = None
                break
            if a["account_id"][0] == susp:
                why = "Not matched in Odoo yet"
            elif acc.get("account_type") == "liability_payable" and abs(a["amount_residual"]) >= 0.5:
                why = "Paid to the vendor, no bill matched (paid on account)"
            elif acc.get("account_type") in COST_TYPES and l["move_id"][0] not in attached:
                why = f"Booked straight to {acc.get('code')} {acc.get('name')}, no bill attached"
        if not why:
            continue
        partner = l["partner_id"][1] if l["partner_id"] else next((a["partner_id"][1] for a in other if a["partner_id"]), None)
        if not partner:
            row = store.q1("SELECT partner_name FROM aliases WHERE text=?", (bank.norm(text),))
            partner = row["partner_name"] if row else None
        a = asked.get(l["id"])
        out.append({"id": l["id"], "date": l["date"], "journal": l["journal_id"][1], "text": text, "amount": rnd(-l["amount"], 2),
                    "partner": partner, "why": why, "move_id": l["move_id"][0],
                    "asked": a["asked_at"] if a else None, "note": a["note"] if a else ""})
    return out


def mark(line_ids: list[int], note_by_id: dict[int, str], asked: bool) -> None:
    for lid in line_ids:
        if asked:
            store.ex("INSERT OR REPLACE INTO chaser(line_id, asked_at, note) VALUES(?,?,?)", (lid, store.now(), note_by_id.get(lid, "")))
        else:
            store.ex("DELETE FROM chaser WHERE line_id=?", (lid,))


def save_notes(note_by_id: dict[int, str]) -> None:
    for lid, note in note_by_id.items():
        row = store.q1("SELECT * FROM chaser WHERE line_id=?", (lid,))
        if row:
            store.ex("UPDATE chaser SET note=? WHERE line_id=?", (note, lid))
        elif note:
            store.ex("INSERT INTO chaser(line_id, asked_at, note) VALUES(?,?,?)", (lid, None, note))


def to_xlsx(rows: list[dict], date_from: str, date_to: str) -> bytes:
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Bills needed"
    ws.append([f"Payments with no bill yet, {date_from} to {date_to}"])
    ws["A1"].font = Font(bold=True, size=14)
    ws.append(["Please send the bill or receipt for each payment below. 下記の支払いの請求書・領収書を送ってください。"])
    ws.append([])
    head = ["Date 日付", "Bank / cash", "Bank text 摘要", "Amount 金額 (¥)", "Paid to 支払先", "What is missing", "Asked on", "Note"]
    ws.append(head)
    for c in ws[4]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="1557B0")
    for r in rows:
        ws.append([r["date"], r["journal"], r["text"], r["amount"], contacts.plain(r["partner"] or ""), r["why"], r["asked"] or "", r["note"] or ""])
        ws.cell(ws.max_row, 4).number_format = "#,##0"
    ws.append([])
    ws.append(["Total", "", "", sum(r["amount"] for r in rows)])
    ws.cell(ws.max_row, 1).font = Font(bold=True)
    ws.cell(ws.max_row, 4).font = Font(bold=True)
    ws.cell(ws.max_row, 4).number_format = "#,##0"
    for col, w in zip("ABCDEFGH", (12, 14, 46, 16, 28, 44, 16, 30)):
        ws.column_dimensions[col].width = w
    for row in ws.iter_rows(min_row=5):
        for c in row:
            c.alignment = Alignment(vertical="top", wrap_text=True)
    ws.freeze_panes = "A5"
    import io
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
