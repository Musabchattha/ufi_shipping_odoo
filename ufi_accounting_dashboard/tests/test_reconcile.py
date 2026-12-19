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


def test_mix_of_bills_payments_and_uploads(monkeypatch):
    from app import bills
    store.set_setting("fee_tolerance", "1000")
    store.ex("DELETE FROM documents")
    store.ex("DELETE FROM pending_pay")
    doc = store.ex("INSERT INTO documents(file_id,part,status,data,checks,created_at,updated_at) VALUES(1,1,'ready',?,?,?,?)",
                   (store.jdump({"doc_type": "in_receipt", "printed_total": 1130, "invoice_date": "2026-12-01", "lines": []}), "[]",
                    store.now(), store.now()))
    calls = []

    class O:
        def read(self, model, ids, fields):
            if model == "account.bank.statement.line":
                return [{"is_reconciled": False, "amount": -12440, "journal_id": [9, "Cash"], "date": "2026-12-02", "payment_ref": "Murad"}]
            if model == "account.move.line":
                return [{"id": 11, "amount_residual": -6210, "reconciled": False, "parent_state": "posted", "move_id": [1, "BILL/1"],
                         "move_name": "BILL/1", "account_id": [20, "Payable"], "payment_id": False},
                        {"id": 12, "amount_residual": -5080, "reconciled": False, "parent_state": "posted", "move_id": [2, "PAY/2"],
                         "move_name": "PAY/2", "account_id": [40, "Outstanding"], "payment_id": [5, "PAY/2"]}]
            return [{"state": "posted"}]

        def search_read(self, model, domain, fields, **k):
            return [{"id": 13, "amount_residual": -1130, "move_id": [3, "RCPT/3"], "move_name": "RCPT/3", "account_id": [20, "Payable"], "payment_id": False}]
    monkeypatch.setattr(reconcile, "odoo", lambda: O())
    monkeypatch.setattr(reconcile, "ref_data", lambda: {"acc_by_id": {20: {"account_type": "liability_payable"}, 40: {"account_type": "asset_current"}}})
    monkeypatch.setattr(bills, "create_draft", lambda i: (calls.append("draft"), store.ex("UPDATE documents SET odoo_id=3 WHERE id=?", (i,))))
    monkeypatch.setattr(bills, "post", lambda i: calls.append("post"))
    monkeypatch.setattr(bank, "booked_lines_for", lambda m: [])
    monkeypatch.setattr(bills, "recheck", lambda i: None)
    monkeypatch.setattr(bills, "can_post", lambda d: (True, ""))
    monkeypatch.setattr(reconcile, "_covered", lambda *a: "")
    monkeypatch.setattr(bank, "create_payment", lambda move, j, d: calls.append(("pay", move)) or {"item": 100 + move, "payment": {"name": f"P{move}"}})
    monkeypatch.setattr(bank, "reconcile", lambda line, outs, fee: calls.append(("match", sorted(outs), fee)))
    reconcile.reconcile_mix(5, [11, 12], [doc], 620)
    assert calls == ["draft", ("pay", 1), ("pay", 3), ("match", [12, 101, 103], 620)]


def test_mix_refuses_big_difference_before_anything(monkeypatch):
    class O:
        def read(self, model, ids, fields):
            if model == "account.bank.statement.line":
                return [{"is_reconciled": False, "amount": -50000, "journal_id": [9, "Cash"], "date": "2026-12-02", "payment_ref": "x"}]
            return [{"id": 11, "amount_residual": -6210, "reconciled": False, "parent_state": "posted", "move_id": [1, "B"], "move_name": "B",
                     "account_id": [20, "P"], "payment_id": False}]
    monkeypatch.setattr(reconcile, "odoo", lambda: O())
    made = []
    monkeypatch.setattr(bank, "create_payment", lambda *a: made.append(a))
    import pytest
    with pytest.raises(ValueError, match="Nothing was changed"):
        reconcile.reconcile_mix(5, [11], [], 620)
    assert made == []


def test_mix_checks_every_document_first(monkeypatch):
    from app import bills
    store.ex("DELETE FROM documents")
    ok = store.ex("INSERT INTO documents(file_id,part,status,data,checks,created_at,updated_at) VALUES(1,1,'ready',?,?,?,?)",
                  (store.jdump({"doc_type": "in_receipt", "printed_total": 1000, "invoice_date": "2026-12-01", "lines": []}), "[]", store.now(), store.now()))
    bad = store.ex("INSERT INTO documents(file_id,part,status,data,checks,created_at,updated_at) VALUES(1,1,'ready',?,?,?,?)",
                   (store.jdump({"doc_type": "in_receipt", "printed_total": 1000, "invoice_date": "2026-12-01", "ref": "BEAU5635531", "lines": []}),
                    "[]", store.now(), store.now()))

    class O:
        def read(self, model, ids, fields):
            return [{"is_reconciled": False, "amount": -2000, "journal_id": [9, "Cash"], "date": "2026-12-02", "payment_ref": "x"}]
    monkeypatch.setattr(reconcile, "odoo", lambda: O())
    monkeypatch.setattr(bills, "recheck", lambda i: None)
    monkeypatch.setattr(bills, "can_post", lambda d: (True, ""))
    monkeypatch.setattr(reconcile, "_covered", lambda o, conts, when, amt: "line 4357 booked to 500006" if conts else "")
    made = []
    monkeypatch.setattr(bills, "create_draft", lambda i: made.append(i))
    import pytest
    with pytest.raises(ValueError, match="counted already"):
        reconcile.reconcile_mix(5, [], [ok, bad], 620)
    assert made == []


def test_suggestions_include_uploads_not_in_odoo_and_held_ones(monkeypatch):
    store.ex("DELETE FROM documents")
    def doc(total, status, checks):
        return store.ex("INSERT INTO documents(file_id,part,status,data,checks,created_at,updated_at) VALUES(1,1,?,?,?,?,?)",
                        (status, store.jdump({"doc_type": "in_receipt", "printed_total": total, "invoice_date": "2026-12-01",
                                              "spent_by": "Nasir", "lines": []}), store.jdump(checks), store.now(), store.now()))
    ready = doc(3300, "ready", [])
    held = doc(4400, "needs_review", [{"level": "warning", "text": "AI note"}])
    doc(5500, "needs_review", [{"level": "error", "text": "Already in Odoo: BILL/1 (ref x, posted)."}])
    lines = [{"id": 1, "amount": -3300, "date": "2026-12-02", "payment_ref": "Fuel Nasir"},
             {"id": 2, "amount": -4400, "date": "2026-12-02", "payment_ref": "Fuel Nasir"},
             {"id": 3, "amount": -5500, "date": "2026-12-02", "payment_ref": "Fuel Nasir"}]
    out = reconcile.doc_suggestions(lines)
    assert out[1]["doc"]["id"] == ready and out[1]["sure"] and not out[1]["held"]
    assert out[2]["doc"]["id"] == held and out[2]["held"] and out[2]["can_ack"]
    assert 3 not in out


def test_suggestions_need_a_shared_name_and_one_journal_only(monkeypatch):
    store.ex("DELETE FROM documents")
    d1 = store.ex("INSERT INTO documents(file_id,part,status,data,checks,created_at,updated_at) VALUES(1,1,'ready',?,?,?,?)",
                  (store.jdump({"doc_type": "in_invoice", "printed_total": 9800, "invoice_date": "2026-12-01", "partner_english": "E.A.A. Co., Ltd.",
                                "lines": []}), "[]", store.now(), store.now()))
    store.ex("INSERT INTO documents(file_id,part,status,data,checks,created_at,updated_at) VALUES(1,1,'ready',?,?,?,?)",
             (store.jdump({"doc_type": "in_receipt", "printed_total": 21780, "invoice_date": "2026-12-01", "partner_english": "Kitaseki",
                           "spent_by": "Ali", "lines": []}), "[]", store.now(), store.now()))

    class O:
        def search_read(self, model, domain, fields, **k):     # the same EAA payment also open in the bank journal, earlier
            return [{"id": 900, "date": "2026-12-01", "payment_ref": "Transfer EAA", "amount": -9800}]
    monkeypatch.setattr(reconcile, "odoo", lambda: O())
    monkeypatch.setattr(reconcile, "ref_data", lambda: {"bank_journals": [{"id": 7}]})
    lines = [{"id": 1, "amount": -21780, "date": "2026-12-02", "payment_ref": "Office Windows licence"},
             {"id": 2, "amount": -9800, "date": "2026-12-02", "payment_ref": "EAA"}]
    out = reconcile.doc_suggestions(lines)
    assert 1 not in out                     # same amount only: no suggestion
    assert 2 not in out                     # EAA's invoice goes to the closer bank line 900 in the other journal
    out2 = reconcile.doc_suggestions(lines[1:])
    monkeypatch.setattr(reconcile, "odoo", lambda: type("X", (), {"search_read": lambda *a, **k: []})())
    out3 = reconcile.doc_suggestions(lines[1:])
    assert out3[2]["doc"]["id"] == d1 and "EAA" in out3[2]["why"]


def test_activity_words_never_make_it_sure(monkeypatch):
    store.ex("DELETE FROM documents")
    store.ex("INSERT INTO documents(file_id,part,status,data,checks,created_at,updated_at) VALUES(1,1,'ready',?,?,?,?)",
             (store.jdump({"doc_type": "in_receipt", "printed_total": 8000, "invoice_date": "2026-12-01",
                           "lines": [{"english": "Diesel", "description": ""}]}), "[]", store.now(), store.now()))
    monkeypatch.setattr(reconcile, "odoo", lambda: type("X", (), {"search_read": lambda *a, **k: []})())
    monkeypatch.setattr(reconcile, "ref_data", lambda: {"bank_journals": [{"id": 7}]})
    out = reconcile.doc_suggestions([{"id": 1, "amount": -8000, "date": "2026-12-02", "payment_ref": "Diesel yard"}])
    assert out[1] and not out[1]["sure"] and "only a shared word" in out[1]["why"]
