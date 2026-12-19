"""Safety checks that need no real Odoo or OpenAI: run with  DATA_DIR=/tmp/x python -m pytest tests"""
import os
import tempfile
import threading
import time

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())
os.environ.setdefault("APP_SECRET", "test-secret")

import httpx
import pytest

from app import ai, bank, bills, core, store

store.conn()


class FakeOdoo:
    """Just enough of Odoo for reconcile(): one bank line on suspense, open items, records every write."""

    def __init__(self, amount, items):
        self.amount, self.items, self.writes = amount, {i["id"]: i for i in items}, []

    def read(self, model, ids, fields):
        if model == "account.bank.statement.line":
            return [{"id": ids[0], "is_reconciled": False, "amount": self.amount, "move_id": [50, "BNK/1"], "journal_id": [7, "Bank"],
                     "payment_ref": "PB TEST", "date": "2026-12-01"}]
        if model == "account.move.line":
            return [dict(self.items[i]) for i in ids if i in self.items]
        if model == "account.journal":
            return [{"suspense_account_id": [99, "Suspense"]}]
        raise AssertionError(model)

    def search_read(self, model, domain, fields, **k):
        if model == "account.move.line" and domain[0][0] == "move_id":
            return [{"id": 500, "account_id": [99, "Suspense"], "balance": -self.amount}]
        return []

    def write(self, *a):
        self.writes.append(a)

    def call(self, *a, **k):
        self.writes.append(a)

    def create(self, *a, **k):
        self.writes.append(a)
        return [1]


def item(i, residual):
    return {"id": i, "amount_residual": residual, "reconciled": False, "partner_id": [3, "Vendor"], "account_id": [20, "Payable"],
            "move_name": f"BILL/{i}", "parent_state": "posted", "move_id": [i, f"BILL/{i}"]}


@pytest.fixture
def fake(monkeypatch):
    def make(amount, items):
        f = FakeOdoo(amount, items)
        monkeypatch.setattr(bank, "odoo", lambda: f)
        return f
    store.set_setting("fee_tolerance", "1000")
    return make


def test_big_difference_never_goes_to_bank_fees(fake):
    f = fake(-60000, [item(1, -10000)])
    with pytest.raises(ValueError, match="difference"):
        bank.reconcile(1, [1], fee_account_id=620)
    assert f.writes == [], "nothing may be written to Odoo"


def test_small_difference_needs_a_fee_account(fake):
    f = fake(-10440, [item(1, -10000)])
    with pytest.raises(ValueError, match="no account for the difference"):
        bank.reconcile(1, [1], fee_account_id=None)
    assert f.writes == []


def test_step1_refuses_payments_that_do_not_add_up(fake):
    f = fake(-60000, [item(1, -10000)])
    with pytest.raises(ValueError, match="Nothing was created"):
        bank.create_payments_for_line(1, [1])
    assert f.writes == []


def test_step1_refuses_wrong_side(fake):
    f = fake(10000, [item(1, -10000)])
    with pytest.raises(ValueError, match="other side"):
        bank.create_payments_for_line(1, [1])
    assert f.writes == []


def test_step1_not_twice_for_the_same_line(fake, monkeypatch):
    f = fake(-10000, [item(1, -10000)])
    store.ex("INSERT OR REPLACE INTO pending_pay(line_id, items, payments, rest, rest_account, fee, at) VALUES(?,?,?,?,?,?,?)",
             (1, store.jdump([77]), store.jdump(["PAY/1"]), 0, None, 1, store.now()))
    monkeypatch.setattr(f, "search_read", lambda model, domain, fields, **k: [{"id": 77}])
    with pytest.raises(ValueError, match="already made"):
        bank.create_payments_for_line(1, [1])
    store.ex("DELETE FROM pending_pay")


def test_toll_part_without_ticket_still_allowed(fake, monkeypatch):
    f = fake(-6210, [item(1, -5080)])
    made = []
    monkeypatch.setattr(bank, "create_payment", lambda *a, **k: made.append(a) or {"item": 901, "payment": {"name": "PAY/9"}})
    bank.create_payments_for_line(1, [1], rest=1130, rest_account_id=600)
    assert len(made) == 1
    store.ex("DELETE FROM pending_pay")


def test_second_press_refused_while_first_runs():
    started, release, errors = threading.Event(), threading.Event(), []

    @core.guarded("line")
    def slow(line_id):
        started.set()
        release.wait(2)

    t = threading.Thread(target=slow, args=(5,))
    t.start()
    started.wait(1)
    try:
        slow(5)
    except ValueError as e:
        errors.append(str(e))
    release.set()
    t.join()
    assert errors and "already being done" in errors[0]
    slow(6)  # another line is free
    release.set()


def test_same_request_may_nest():
    @core.guarded("line")
    def outer(x):
        return inner(x)

    @core.guarded("line")
    def inner(x):
        return "ok"
    assert outer(1) == "ok"


def test_openai_busy_is_retried(monkeypatch):
    calls = []

    def post(url, **k):
        calls.append(1)
        req = httpx.Request("POST", url)
        if len(calls) < 3:
            return httpx.Response(429, json={"error": {"code": "rate_limit_exceeded", "message": "slow down"}}, request=req)
        return httpx.Response(200, json={"output": [{"type": "message", "content": [{"type": "output_text", "text": "{\"a\": 1}"}]}]}, request=req)
    monkeypatch.setattr(ai.httpx, "post", post)
    monkeypatch.setattr(ai, "RETRY_WAIT", 0)
    assert ai._call("k", "m", "s", [], {}, "n") == {"a": 1}
    assert len(calls) == 3


def test_openai_no_credit_not_retried(monkeypatch):
    calls = []

    def post(url, **k):
        calls.append(1)
        return httpx.Response(429, json={"error": {"code": "insufficient_quota", "message": "quota"}}, request=httpx.Request("POST", url))
    monkeypatch.setattr(ai.httpx, "post", post)
    with pytest.raises(ai.AIError, match="no credit"):
        ai._call("k", "m", "s", [], {}, "n")
    assert len(calls) == 1


RD = {"me": {"currency": "JPY"}, "acc_by_id": {600: {"code": "600001", "name": "Fuel"}}, "tax_by_id": {}, "partner_by_id": {}}


def receipt(ref, total=1130, shop="NEXCO East"):
    d = {"doc_type": "in_receipt", "partner_id": None, "partner_printed_name": shop, "ref": ref, "invoice_date": "2026-12-01",
         "currency": "JPY", "lines": [{"description": "toll", "quantity": 1, "unit_price": total, "account_id": 600}],
         "printed_total": total, "confidence": "high"}
    return store.ex("INSERT INTO documents(file_id,part,status,data,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                    (1, 1, "needs_review", store.jdump(d), store.now(), store.now()))


def test_same_receipt_twice_is_flagged(monkeypatch):
    monkeypatch.setattr(bills, "odoo_checks", lambda *a: [])
    store.ex("DELETE FROM documents")
    receipt("")
    b = receipt("")
    texts = [c["text"] for c in bills.run_checks(store.q1("SELECT * FROM documents WHERE id=?", (b,)), RD)]
    assert any(t.startswith("Possible duplicate") for t in texts)


def test_two_different_tolls_same_day_are_fine(monkeypatch):
    monkeypatch.setattr(bills, "odoo_checks", lambda *a: [])
    store.ex("DELETE FROM documents")
    receipt("0001")
    b = receipt("0002")
    texts = [c["text"] for c in bills.run_checks(store.q1("SELECT * FROM documents WHERE id=?", (b,)), RD)]
    assert not any(t.startswith("Possible duplicate") for t in texts)


def test_reading_a_file_again_keeps_what_is_in_odoo(monkeypatch, tmp_path):
    p = tmp_path / "r.pdf"
    p.write_bytes(b"%PDF")
    store.ex("DELETE FROM documents")
    fid = store.ex("INSERT INTO files(filename,path,sha256,mime,kind,status,created_at) VALUES(?,?,?,?,?,?,?)",
                   ("r.pdf", str(p), "x", "application/pdf", "bill", "reading", store.now()))
    store.ex("INSERT INTO documents(file_id,part,status,data,odoo_id,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
             (fid, 1, "draft", "{}", 9461, store.now(), store.now()))
    store.ex("INSERT INTO documents(file_id,part,status,data,created_at,updated_at) VALUES(?,?,?,?,?,?)",
             (fid, 2, "needs_review", "{}", store.now(), store.now()))
    raw = {"doc_type": "in_receipt", "lines": [], "printed_total": 100, "invoice_date": "2026-12-01"}
    monkeypatch.setattr(bills, "ref_data", lambda: {**RD, "accounts": [], "taxes": [], "partners": [], "partner_by_name": {},
                                                   "acc_by_code": {}, "tax_by_name": {}})
    monkeypatch.setattr(bills.ai, "read_bills", lambda *a: {"documents": [raw, raw]})
    monkeypatch.setattr(bills, "apply_history", lambda *a: None)
    monkeypatch.setattr(bills, "recheck", lambda *a: None)
    monkeypatch.setattr(bills, "file_neatly", lambda *a: None)
    store.set_setting("auto_draft", "0")
    bills.process_file(fid)
    rows = store.q("SELECT part, odoo_id FROM documents WHERE file_id=? ORDER BY part", (fid,))
    assert [(r["part"], r["odoo_id"]) for r in rows] == [(1, 9461), (2, None)]
