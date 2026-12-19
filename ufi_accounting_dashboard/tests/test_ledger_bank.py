"""Ledger payments found in the bank but matched elsewhere."""
import os
import tempfile

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())
os.environ.setdefault("APP_SECRET", "test-secret")

from app import ledgers, store

store.conn()

RD = {"bank_journals": [{"id": 7, "name": "Bank", "suspense_account_id": [99, "Suspense"]}],
      "acc_by_id": {20: {"account_type": "liability_payable"}, 60: {"account_type": "expense"}, 99: {"account_type": "asset_current"}}}


class O:
    def __init__(self, lines, counter):
        self.lines, self.counter = lines, counter

    def search_read(self, model, domain, fields, **k):
        if model == "account.bank.statement.line":
            return self.lines
        if model == "account.move.line":
            return self.counter
        if model == "res.partner":
            return [{"id": 5}]
        return []


def bl(i, amount, day, rec=True, text="PB"):
    return {"id": i, "amount": amount, "date": day, "payment_ref": text, "journal_id": [7, "Bank"], "move_id": [100 + i, "BNK"],
            "is_reconciled": rec, "partner_id": False}


def run(monkeypatch, lines, counter):
    monkeypatch.setattr(ledgers, "ref_data", lambda: RD)
    monkeypatch.setattr(ledgers, "odoo", lambda: O(lines, counter))
    lg = {"side": "vendor", "partner_id": 5}
    led = [{"date": "2026-11-10", "payment": 88000, "charge": 0, "description": "Paid", "ref": ""},
           {"date": "2026-11-20", "payment": 5000, "charge": 0, "description": "Paid", "ref": ""},
           {"date": "2026-11-25", "payment": 7000, "charge": 0, "description": "Paid", "ref": ""}]
    return ledgers.bank_check(lg, led)["rows"]


def test_matched_to_other_contact_and_account_and_open(monkeypatch):
    lines = [bl(1, -88000, "2026-11-11"), bl(2, -5000, "2026-11-20"), bl(3, -7000, "2026-11-26", rec=False)]
    counter = [{"move_id": [101, "x"], "account_id": [20, "Payable"], "partner_id": [8, "Other Vendor"], "balance": 88000},
               {"move_id": [102, "x"], "account_id": [60, "600001 Fuel"], "partner_id": False, "balance": 5000},
               {"move_id": [103, "x"], "account_id": [99, "Suspense"], "partner_id": False, "balance": 7000}]
    rows = run(monkeypatch, lines, counter)
    kinds = {r["ledger"]["payment"]: r["kind"] for r in rows}
    assert kinds == {88000: "other_contact", 5000: "account", 7000: "open"}
    assert "Other Vendor" in rows[0]["where"]


def test_money_in_is_not_a_vendor_payment(monkeypatch):
    rows = run(monkeypatch, [bl(1, 88000, "2026-11-11")], [])
    assert rows == []


class O2(O):
    """Bank line matched on 101403 with two payments; who they are for decides."""

    def __init__(self, lines, counter, pay_partner):
        super().__init__(lines, counter)
        self.pay_partner = pay_partner

    def read(self, model, ids, fields):
        return [{"id": i, "matching_number": "A1"} for i in ids]

    def search_read(self, model, domain, fields, **k):
        if model == "account.move.line" and domain[0][0] == "matching_number":
            return [{"move_id": [501, "PMSB/1"], "partner_id": self.pay_partner}, {"move_id": [502, "PMSB/2"], "partner_id": self.pay_partner}]
        return super().search_read(model, domain, fields, **k)


RD2 = {**RD, "acc_by_id": {**RD["acc_by_id"], 40: {"account_type": "asset_current", "reconcile": True}}}


def run2(monkeypatch, pay_partner):
    monkeypatch.setattr(ledgers, "ref_data", lambda: RD2)
    monkeypatch.setattr(ledgers, "odoo", lambda: O2([bl(1, -1768940, "2026-11-11")],
                                                    [{"id": 9, "move_id": [101, "x"], "account_id": [40, "101403 Outstanding Payments"],
                                                      "partner_id": False, "balance": 1768940}], pay_partner))
    lg = {"side": "vendor", "partner_id": 5}
    return ledgers.bank_check(lg, [{"date": "2026-11-10", "payment": 1768940, "charge": 0, "description": "Paid", "ref": ""}])["rows"]


def test_split_payments_to_same_contact_are_fine(monkeypatch):
    rows = run2(monkeypatch, [5, "Taj"])
    assert rows[0]["kind"] == "split" and "2 payment" in rows[0]["where"]


def test_payments_to_another_contact_are_red(monkeypatch):
    rows = run2(monkeypatch, [8, "Other"])
    assert rows[0]["kind"] == "other_contact" and "Other" in rows[0]["where"]


def test_contact_name_sanity():
    rd = {"partner_by_id": {6: {"name": "Tokyo Investments"}, 28: {"name": "Mayo Japan Co., Ltd."}}}
    assert ledgers.contact_fit({"partner_id": 6, "party_printed_name": "Mayo Japan"}, rd)
    assert ledgers.contact_fit({"partner_id": 28, "party_printed_name": "MAYO JAPAN"}, rd) is None


def test_spaces_inside_a_name_are_fine():
    rd = {"partner_by_id": {4: {"name": "Alphinity Corporation"}}}
    assert ledgers.contact_fit({"partner_id": 4, "party_printed_name": "Al Phinity"}, rd) is None
