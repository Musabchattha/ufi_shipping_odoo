"""Bulk actions on Bills & invoices and failed uploads."""
import os
import tempfile

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())
os.environ.setdefault("APP_SECRET", "test-secret")
os.environ["ADMIN_PASSWORD"] = "pw"

from fastapi.testclient import TestClient

from app import bills, main, store

store.conn()
main.ADMIN_PASSWORD = "pw"


def client(monkeypatch):
    rd = {"me": {"currency": "JPY"}, "acc_by_id": {600: {"code": "600001", "name": "Tolls", "account_type": "expense"}},
          "tax_by_id": {}, "partner_by_id": {}, "accounts": [{"id": 600, "code": "600001", "name": "Tolls", "account_type": "expense"}]}
    monkeypatch.setattr(bills, "ref_data", lambda: rd)
    monkeypatch.setattr(main, "ref_data", lambda: rd)
    monkeypatch.setattr(bills, "odoo_checks", lambda *a: [])
    c = TestClient(main.app, headers={"origin": "http://testserver"})
    c.post("/login", data={"username": "admin", "password": "pw"})
    return c


def mk(warn=True, account=None, ref=""):
    d = {"doc_type": "in_receipt", "partner_printed_name": "NEXCO", "ref": ref, "invoice_date": "2026-12-01", "currency": "JPY",
         "printed_total": 1130, "confidence": "low" if warn else "high",
         "lines": [{"description": "toll", "quantity": 1, "unit_price": 1130, "account_id": account}]}
    i = store.ex("INSERT INTO documents(file_id,part,status,data,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                 (1, 1, "needs_review", store.jdump(d), store.now(), store.now()))
    bills.recheck(i)
    return i


def status(i):
    return store.q1("SELECT status FROM documents WHERE id=?", (i,))["status"]


def test_set_account_then_mark_warnings_checked(monkeypatch):
    c = client(monkeypatch)
    store.ex("DELETE FROM documents")
    a, b = mk(account=None, ref="0001"), mk(account=None, ref="0002")
    assert status(a) == "needs_review"
    c.post("/documents-bulk", data={"ids": [str(a), str(b)], "action": "set_account", "bulk_account": "600"})
    assert status(a) == "needs_review"          # low confidence warning still open
    c.post("/documents-bulk", data={"ids": [str(a), str(b)], "action": "ack"})
    assert status(a) == "ready" and status(b) == "ready"


def test_ack_does_not_clear_red(monkeypatch):
    c = client(monkeypatch)
    store.ex("DELETE FROM documents")
    a = mk(account=None)             # no account = red
    c.post("/documents-bulk", data={"ids": [str(a)], "action": "ack"})
    assert status(a) == "needs_review"


def test_skip_and_retry_all(monkeypatch):
    c = client(monkeypatch)
    store.ex("DELETE FROM documents")
    a = mk()
    c.post("/documents-bulk", data={"ids": [str(a)], "action": "skip"})
    assert status(a) == "skipped"
    fid = store.ex("INSERT INTO files(filename,kind,status,error,created_at) VALUES('x.pdf','bill','error','busy',?)", (store.now(),))
    monkeypatch.setattr(main.jobs, "put", lambda x: None)
    c.post("/files/0", data={"action": "retry_all"})
    assert store.q1("SELECT status FROM files WHERE id=?", (fid,))["status"] == "queued"


def test_finish_ticked_goes_to_finish_screen(monkeypatch):
    c = client(monkeypatch)
    r = c.post("/documents-bulk", data={"ids": ["3", "4"], "action": "finish"}, follow_redirects=False)
    assert r.headers["location"] == "/finish?ids=3,4"


def test_duplicates_are_not_acknowledged_in_bulk(monkeypatch):
    c = client(monkeypatch)
    store.ex("DELETE FROM documents")
    a, b = mk(account=600), mk(account=600)      # same receipt twice: possible duplicate warnings
    c.post("/documents-bulk", data={"ids": [str(a), str(b)], "action": "ack"})
    assert status(a) == "needs_review" and status(b) == "needs_review"
    ok, why = bills.can_post(store.q1("SELECT * FROM documents WHERE id=?", (a,)))
    assert not ok and "Possible duplicate" in why


def test_finish_filters_and_bulk_ack(monkeypatch):
    from app import finish
    c = client(monkeypatch)
    store.ex("DELETE FROM documents")
    monkeypatch.setattr(finish, "_open_lines", lambda lo, hi: [])
    monkeypatch.setattr(finish, "_odoo_moves", lambda ids: {})
    a, b = mk(account=600, ref="0001"), mk(account=600, ref="0002")    # low confidence warning: held back
    d = store.jload(store.q1("SELECT data FROM documents WHERE id=?", (b,))["data"]); d["spent_by"] = "Nasir"
    store.ex("UPDATE documents SET data=? WHERE id=?", (store.jdump(d), b)); bills.recheck(b)
    page = c.get("/finish?spent_by=Nasir").text
    assert f'href="/documents/{b}"' in page and f'href="/documents/{a}"' not in page
    assert 'name="fix"' in page
    c.post("/finish", data={"action": "ack", "fix": [str(a), str(b)], "back": "/finish"})
    assert status(a) == "ready" and status(b) == "ready"
    assert 'name="pick"' in c.get("/finish").text


def test_matched_have_their_own_tab(monkeypatch):
    from app import finish
    c = client(monkeypatch)
    store.ex("DELETE FROM documents")
    a, b = mk(account=600, ref="0001"), mk(account=600, ref="0002")
    store.ex("UPDATE documents SET status='posted', odoo_id=id+100")
    monkeypatch.setattr(finish, "pay_status", lambda docs: {d["id"]: ("matched" if d["id"] == a else "unpaid") for d in docs})
    main.finish.pay_status = finish.pay_status
    posted = c.get("/documents?status=posted").text
    matched = c.get("/documents?status=matched").text
    assert f'href="/documents/{b}"' in posted and f'href="/documents/{a}"' not in posted
    assert f'href="/documents/{a}"' in matched and f'href="/documents/{b}"' not in matched
