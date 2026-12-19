"""Reconcile screen: one press per line, and the Find search."""
import os
import tempfile

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())
os.environ.setdefault("APP_SECRET", "test-secret")

from fastapi.testclient import TestClient

from app import bank, finish, main, reconcile, store

store.conn()
main.ADMIN_PASSWORD = "pw"
RD = {"acc_by_code": {"620000": {"id": 620}}, "bank_journals": [], "accounts": []}


def client(monkeypatch):
    monkeypatch.setattr(main, "ref_data", lambda: RD)
    c = TestClient(main.app, headers={"origin": "http://testserver"})
    c.post("/login", data={"username": "admin", "password": "pw"})
    return c


def test_one_press_makes_payment_then_matches(monkeypatch):
    c = client(monkeypatch)
    calls = []
    monkeypatch.setattr(bank, "create_payments_for_line", lambda *a, **k: calls.append(("pay", a[0], a[1])) or ["PAY/1"])
    monkeypatch.setattr(bank, "match_pending", lambda line, fee: calls.append(("match", line, fee)) or {"reconciled": True})
    c.post("/match", data={"journal_id": "7", "action": "reconcile", "pick": "5", "kind_5": "pay", "items_5": "11"})
    assert calls == [("pay", 5, [11]), ("match", 5, 620)]


def test_one_press_for_uploaded_documents(monkeypatch):
    c = client(monkeypatch)
    got = []
    monkeypatch.setattr(finish, "run", lambda picks: got.append(picks) or ["x: paid"])
    c.post("/match", data={"journal_id": "7", "action": "reconcile", "pick": ["5", "5"], "kind_5": "doc", "docs_5": "3,4"})
    assert got == [{3: 5, 4: 5}]


def test_two_step_buttons_still_wait(monkeypatch):
    c = client(monkeypatch)
    calls = []
    monkeypatch.setattr(bank, "match_pending", lambda *a: calls.append(a))
    c.post("/match", data={"journal_id": "7", "action": "match", "pick": "5", "kind_5": "pay", "items_5": "11"})
    assert calls == []


def test_find_lists_open_items_payments_and_uploads(monkeypatch):
    class O:
        def read(self, model, ids, fields):
            return [{"amount": -1130, "date": "2026-12-02", "payment_ref": "Toll", "is_reconciled": False}]

        def search_read(self, model, domain, fields, **k):
            pay = any(d[0] == "payment_id" for d in domain if isinstance(d, list))
            return [{"id": 77 if pay else 55, "move_id": [1, "x"], "move_name": "PAY/9" if pay else "BILL/1", "partner_id": [3, "NEXCO"],
                     "date": "2026-12-01", "ref": "", "amount_residual": -1130, "account_id": [1, "a"], "name": ""}]
    monkeypatch.setattr(reconcile, "odoo", lambda: O())
    store.ex("DELETE FROM documents")
    store.ex("INSERT INTO documents(file_id,part,status,data,created_at,updated_at) VALUES(1,1,'ready',?,?,?)",
             (store.jdump({"doc_type": "in_receipt", "printed_total": 1130, "invoice_date": "2026-12-01", "ref": "0001"}), store.now(), store.now()))
    kinds = sorted(c["kind"] for c in reconcile.find(5)["candidates"])
    assert kinds == ["doc", "item", "payment"]
