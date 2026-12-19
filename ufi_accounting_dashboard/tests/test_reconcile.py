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


def test_find_container_first_and_no_noise(monkeypatch):
    class O:
        def read(self, model, ids, fields):
            return [{"amount": -12420, "date": "2026-12-03", "payment_ref": "Toll BEAU5635531 Murad", "is_reconciled": False}]

        def search_read(self, model, domain, fields, **k):
            return []
    monkeypatch.setattr(reconcile, "odoo", lambda: O())
    monkeypatch.setattr(reconcile, "ref_data", lambda: {"bank_journals": [{"id": 9}]})
    store.ex("DELETE FROM documents")

    def doc(total, shop, cont, status="ready"):
        return store.ex("INSERT INTO documents(file_id,part,status,data,checks,created_at,updated_at) VALUES(1,1,?,?,?,?,?)",
                        (status, store.jdump({"doc_type": "in_receipt", "printed_total": total, "invoice_date": "2026-12-02",
                                              "partner_english": shop, "ref": cont, "lines": []}),
                         store.jdump([{"level": "warning", "text": "AI note"}] if status == "needs_review" else []), store.now(), store.now()))
    t1, t2 = doc(6210, "NEXCO", "BEAU5635531"), doc(6210, "NEXCO", "BEAU5635531", "needs_review")
    other = doc(6210, "NEXCO", "TGBU7070197")
    komeri = doc(11800, "Komeri", "")
    got = {c["id"]: c for c in reconcile.find(5)["candidates"] if c["kind"] == "doc"}
    assert set(got) == {t1, t2}
    assert got[t2]["can_ack"] and "Reconcile will post" in got[t1]["note"]


def test_find_refuses_matched_line(monkeypatch):
    class O:
        def read(self, model, ids, fields):
            return [{"amount": -100, "date": "2026-12-03", "payment_ref": "x", "is_reconciled": True}]
    monkeypatch.setattr(reconcile, "odoo", lambda: O())
    assert "already matched" in reconcile.find(5)["error"]


def test_ticket_already_expensed_is_blocked(monkeypatch):
    class O:
        def read(self, model, ids, fields):
            return [{"amount": -12420, "date": "2026-12-08", "payment_ref": "Toll BEAU5635531", "is_reconciled": False}]

        def search_read(self, model, domain, fields, **k):
            if model == "account.bank.statement.line":
                return [{"date": "2026-12-07", "payment_ref": "Toll BEAU5635531 no ticket", "move_id": [4357, "x"], "journal_id": [9, "Cash"]}]
            if any(isinstance(d, list) and d[0] == "account_id.account_type" and d[1] == "in" and "expense" in d[2] for d in domain) \
                    and any(isinstance(d, list) and d[0] == "move_id" for d in domain):
                return [{"move_id": [4357, "x"], "account_id": [6, "500006 Tolls"], "balance": 5080}]
            return []
    monkeypatch.setattr(reconcile, "odoo", lambda: O())
    monkeypatch.setattr(reconcile, "ref_data", lambda: {"bank_journals": [{"id": 9}]})
    reconcile._cov_cache.clear()
    store.ex("DELETE FROM documents")
    i = store.ex("INSERT INTO documents(file_id,part,status,data,checks,created_at,updated_at) VALUES(1,1,'ready',?,?,?,?)",
                 (store.jdump({"doc_type": "in_receipt", "printed_total": 5080, "invoice_date": "2026-12-07", "ref": "07520457 BEAU5635531",
                               "lines": []}), "[]", store.now(), store.now()))
    c = [c for c in reconcile.find(5)["candidates"] if c["id"] == i][0]
    assert c["blocked"] and "500006" in c["note"]


def test_covered_needs_enough_direct_cost_and_never_own_line(monkeypatch):
    class O:
        def __init__(self, line_amt):
            self.line_amt = line_amt

        def read(self, model, ids, fields):
            return [{"amount": self.line_amt, "date": "2026-12-05", "payment_ref": "BEAU5635531", "is_reconciled": False}]

        def search_read(self, model, domain, fields, **k):
            if model == "account.bank.statement.line":
                return [{"date": "2026-12-07", "payment_ref": "Toll BEAU5635531", "move_id": [4357, "x"], "journal_id": [9, "Cash"]}]
            if any(isinstance(d, list) and d[0] == "move_id" for d in domain) and model == "account.move.line":
                return [{"move_id": [4357, "x"], "account_id": [6, "500006 Tolls"], "balance": 5080}]
            return []
    monkeypatch.setattr(reconcile, "ref_data", lambda: {"bank_journals": [{"id": 9}]})
    store.ex("DELETE FROM documents")
    big = store.ex("INSERT INTO documents(file_id,part,status,data,checks,created_at,updated_at) VALUES(1,1,'ready',?,?,?,?)",
                   (store.jdump({"doc_type": "in_receipt", "printed_total": 60000, "invoice_date": "2026-12-05", "ref": "BEAU5635531", "lines": []}),
                    "[]", store.now(), store.now()))
    reconcile._cov_cache.clear()
    monkeypatch.setattr(reconcile, "odoo", lambda: O(-60000))
    c = [c for c in reconcile.find(5)["candidates"] if c["id"] == big][0]
    assert not c["blocked"]
    # the ¥5,080 direct cost does not cover a ¥60,000 document even on another line
    assert reconcile._covered(O(-99999), {"BEAU5635531"}, "2026-12-05", 60000) == ""
    assert "500006" in reconcile._covered(O(-99999), {"BEAU5635531"}, "2026-12-05", 5080)
