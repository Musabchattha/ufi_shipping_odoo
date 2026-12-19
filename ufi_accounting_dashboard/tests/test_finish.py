"""Finish screen: which bank/cash line pays which uploaded document, and the order of the steps."""
import os
import tempfile

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())
os.environ.setdefault("APP_SECRET", "test-secret")

from app import finish, store

store.conn()


def doc(total, day="2026-12-01", spent="", shop="NEXCO", t="in_receipt", ref="", status="ready", odoo_id=None, lines=None):
    d = {"doc_type": t, "printed_total": total, "invoice_date": day, "spent_by": spent, "partner_english": shop, "ref": ref,
         "lines": lines or []}
    return store.ex("INSERT INTO documents(file_id,part,status,data,odoo_id,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                    (1, 1, status, store.jdump(d), odoo_id, store.now(), store.now()))


def line(i, amount, day, text, journal="Cash"):
    return {"id": i, "amount": amount, "date": day, "payment_ref": text, "journal_id": [9, journal], "partner_id": False}


def setup(monkeypatch, lines):
    store.ex("DELETE FROM documents")
    store.ex("DELETE FROM pending_pay")
    monkeypatch.setattr(finish, "_open_lines", lambda lo, hi: [dict(l) for l in lines])
    monkeypatch.setattr(finish, "_odoo_moves", lambda ids: {})


def by_id(rows):
    return {r["doc"]["id"]: r for r in rows}


def test_named_line_is_picked_and_ticked(monkeypatch):
    setup(monkeypatch, [line(1, -3300, "2026-12-02", "Fuel Nasir"), line(2, -3300, "2026-12-03", "Stationery")])
    a = doc(3300, spent="Nasir", shop="ENEOS")
    r = by_id(finish.plan(1))[a]
    assert r["pick"]["id"] == 1 and r["tick"]
    assert r["steps"] == ["create in Odoo", "post", "payment", "match"]


def test_two_same_amount_lines_without_names_are_not_ticked(monkeypatch):
    setup(monkeypatch, [line(1, -500, "2026-12-02", "Misc"), line(2, -500, "2026-12-03", "Misc")])
    a = doc(500, shop="Lawson")
    r = by_id(finish.plan(1))[a]
    assert r["pick"] and not r["tick"]


def test_each_line_used_once(monkeypatch):
    setup(monkeypatch, [line(1, -1130, "2026-12-01", "Toll Ali")])
    a, b = doc(1130, spent="Ali", ref="1"), doc(1130, spent="Ali", ref="2")
    rows = by_id(finish.plan(1))
    assert [rows[a]["pick"] is not None, rows[b]["pick"] is not None].count(True) == 1


def test_tolls_of_one_trip_make_one_cash_line(monkeypatch):
    setup(monkeypatch, [line(1, -6210, "2026-12-02", "Toll Ali TGHU1234567 round trip")])
    a, b = doc(1130, spent="Ali", ref="1 TGHU1234567"), doc(5080, spent="Ali", ref="2 TGHU 123456 7")
    c = doc(999, spent="Ali", ref="3 TGHU1234567")
    rows = by_id(finish.plan(1))
    assert rows[a]["pick"]["id"] == 1 and rows[b]["pick"]["id"] == 1 and rows[a]["tick"]
    assert sorted(rows[a]["group"]) == sorted([a, b])
    assert rows[c]["pick"] is None


def test_unchecked_document_is_blocked(monkeypatch):
    setup(monkeypatch, [line(1, -3300, "2026-12-02", "x")])
    a = doc(3300, status="needs_review")
    r = by_id(finish.plan(1))[a]
    assert r["block"] and not r["pick"]


def test_customer_invoice_matches_money_in(monkeypatch):
    setup(monkeypatch, [line(1, -50000, "2026-12-05", "Out"), line(2, 50000, "2026-12-05", "Received from Chatta Motors", "Bank")])
    a = doc(50000, t="out_invoice", shop="Chatta Motors")
    r = by_id(finish.plan(1))[a]
    assert r["pick"]["id"] == 2


def test_run_order_and_double_cost_guard(monkeypatch):
    store.ex("DELETE FROM documents")
    a = doc(3300)
    calls = []

    class O:
        def read(self, model, ids, fields):
            return [{"state": "draft", "name": "/"}]
    monkeypatch.setattr(finish, "odoo", lambda: O())

    def draft(i):
        calls.append("draft")
        store.ex("UPDATE documents SET odoo_id=5 WHERE id=?", (i,))
    monkeypatch.setattr(finish.bills, "create_draft", draft)
    monkeypatch.setattr(finish.bills, "post", lambda i: calls.append("post"))
    monkeypatch.setattr(finish.bank, "booked_lines_for", lambda m: [{"date": "2026-12-01", "journal_id": [1, "Cash"], "payment_ref": "fuel",
                                                                     "amount": -3300, "account": "600001"}])
    monkeypatch.setattr(finish, "_pay_and_match", lambda *a: calls.append("pay") or "paid")
    res = finish.run({a: 77})
    assert calls == ["draft", "post"] and "not paid" in res[0]


def murad(total, cont, day="2026-12-01", ref=""):
    return doc(total, day=day, shop="Murad Trd", spent="Abdullah", ref=ref,
               lines=[{"english": f"Highway toll container {cont}", "description": "通行料金 Murad Trd"}])


def test_trading_company_on_every_ticket_is_not_a_name(monkeypatch):
    # live case: every ticket says Murad Trd; the cash line for TGBU must not take an ECMU ticket
    setup(monkeypatch, [line(4356, -1130, "2026-12-01", "Toll Murad TGBU7070197")])
    ecmu = murad(1130, "ECMU7426607")
    murad(5080, "FFAU1111111"); murad(2000, "BEAU2222222")
    r = by_id(finish.plan(1))[ecmu]
    assert r["pick"] is None


def test_group_never_spans_containers_or_days(monkeypatch):
    setup(monkeypatch, [line(4369, -12420, "2026-12-03", "Murad round trip tolls")])
    ids = [murad(6210, "TGBU7070197", "2026-12-01"), murad(3105, "ECMU7426607", "2026-12-02"), murad(3105, "FFAU1111111", "2026-12-03")]
    rows = by_id(finish.plan(1))
    assert all(rows[i]["pick"] is None for i in ids)


def test_group_by_container_is_ticked(monkeypatch):
    setup(monkeypatch, [line(4380, -6210, "2026-12-02", "Toll FFAU1111111 Murad")])
    a, b = murad(1130, "FFAU1111111", ref="1"), murad(5080, "FFAU 111111 1", ref="2")
    other = murad(5080, "TGBU7070197", ref="3")
    rows = by_id(finish.plan(1))
    assert rows[a]["tick"] and rows[b]["tick"] and rows[other]["pick"] is None


def test_one_char_container_slip_still_fits(monkeypatch):
    setup(monkeypatch, [line(1, -1130, "2026-12-01", "Toll SEKU5781872")])
    a = murad(1130, "SEKU5781873")
    murad(9, "X"); murad(8, "Y")
    assert by_id(finish.plan(1))[a]["tick"]


def test_amount_only_is_never_ticked(monkeypatch):
    setup(monkeypatch, [line(1, -777, "2026-12-01", "Misc")])
    a = doc(777, shop="Lawson")
    r = by_id(finish.plan(1))[a]
    assert r["pick"] and not r["tick"]


def test_payment_status_labels(monkeypatch):
    class O:
        def read(self, model, ids, fields):
            st = {1: ("posted", "paid"), 2: ("posted", "in_payment"), 3: ("posted", "not_paid"), 4: ("draft", "not_paid"), 5: ("posted", "partial")}
            return [{"id": i, "state": st[i][0], "payment_state": st[i][1]} for i in ids]
    monkeypatch.setattr(finish, "odoo", lambda: O())
    docs = [{"id": 10 + i, "odoo_id": i} for i in range(1, 6)] + [{"id": 99, "odoo_id": None}]
    assert finish.pay_status(docs) == {11: "matched", 12: "waiting", 13: "unpaid", 14: "not_posted", 15: "partial", 99: "not_posted"}


def test_duplicate_shows_original_payment(monkeypatch):
    class O:
        def search_read(self, model, domain, fields, **k):
            return [{"id": 24, "name": "BILL/2026/12/0024"}]

        def read(self, model, ids, fields):
            return [{"id": 24, "state": "posted", "payment_state": "paid", "name": "BILL/2026/12/0024"}]
    monkeypatch.setattr(finish, "odoo", lambda: O())
    docs = [{"id": 53, "odoo_id": None, "checks": store.jdump([{"level": "error",
             "text": "Already in Odoo: BILL/2026/12/0024 (ref SEKU, posted). This looks like a duplicate."}])}]
    assert finish.pay_status(docs) == {53: "duplicate"}
    assert docs[0]["dup_note"] == "Duplicate of BILL/2026/12/0024 · matched"
