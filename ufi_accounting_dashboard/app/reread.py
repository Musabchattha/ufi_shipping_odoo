"""Read bills/receipts again with the AI and show every change before anything is changed (also in Odoo)."""
from __future__ import annotations

import threading

from . import ai, bills, store
from .core import odoo, ref_data, yen

FIELDS = [("doc_type", "Type"), ("partner_english", "Shop / vendor"), ("partner_printed_name", "Printed name"),
          ("spent_by", "Spent by"), ("ref", "Number"), ("invoice_date", "Date"), ("printed_total", "Total")]
KEEP_IF_BLANK = ("partner_english", "partner_printed_name", "spent_by", "ref", "invoice_date")
_lock = threading.Lock()


def _keep_old(new: dict, cur: dict) -> dict:
    """A name, number or date the AI did not see this time is not a change: keep what is there."""
    for k in KEEP_IF_BLANK:
        if not new.get(k) and cur.get(k):
            new[k] = cur[k]
    return new


def start(doc_ids: list[int]) -> int:
    """Queue the ticked documents (whole files are read again once) and read them in the background."""
    n = 0
    for i in doc_ids:
        if store.q1("SELECT id FROM documents WHERE id=?", (i,)):
            store.ex("INSERT OR REPLACE INTO rereads(doc_id, proposed, note, status, at) VALUES(?,?,?,?,?)",
                     (i, None, None, "reading", store.now()))
            n += 1
    threading.Thread(target=_run, daemon=True).start()
    return n


def resume() -> None:
    if store.q1("SELECT doc_id FROM rereads WHERE status='reading'"):
        threading.Thread(target=_run, daemon=True).start()


def _lines_sig(d: dict) -> str:
    return "; ".join(f"{(l.get('english') or l.get('description') or '')[:40]} {yen((l.get('quantity') or 0) * (l.get('unit_price') or 0))}"
                     for l in d.get("lines") or [])


def _run():
    with _lock:
        waiting = store.q("SELECT r.doc_id, d.file_id, d.part FROM rereads r JOIN documents d ON d.id=r.doc_id WHERE r.status='reading'")
        by_file: dict[int, list] = {}
        for w in waiting:
            by_file.setdefault(w["file_id"], []).append(w)
        rd = ref_data()
        for fid, ws in by_file.items():
            f = store.q1("SELECT * FROM files WHERE id=?", (fid,))
            try:
                with open(f["path"], "rb") as fh:
                    data = fh.read()
                out = ai.read_bills(store.get_setting("openai_api_key"), store.get_setting("openai_model", ai.DEFAULT_MODEL),
                                    store.get_setting("rules"), rd["accounts"], rd["taxes"], rd["partners"], data, f["filename"], f["mime"])
                new = [bills.normalise(raw, rd) for raw in out.get("documents") or []]
                old = store.q("SELECT id, part, data FROM documents WHERE file_id=? ORDER BY part, id", (fid,))
                for w in ws:
                    cur = next(o for o in old if o["id"] == w["doc_id"])
                    cd = store.jload(cur["data"], {})
                    pick, note = None, None
                    if len(new) == len(old):
                        pick = new[[o["id"] for o in old].index(cur["id"])]
                    else:
                        same = [n for n in new if abs((n.get("printed_total") or 0) - (cd.get("printed_total") or 0)) < 0.5]
                        pick = same[0] if len(same) == 1 else None
                        note = f"The file now reads as {len(new)} document(s) (was {len(old)})." + ("" if pick else " This one could not be paired; check it by hand.")
                    if pick:
                        pick = _keep_old(pick, cd)
                    store.ex("UPDATE rereads SET proposed=?, note=?, status=? WHERE doc_id=?",
                             (store.jdump(pick) if pick else None, note, "ready" if pick else "error", w["doc_id"]))
            except Exception as e:
                for w in ws:
                    store.ex("UPDATE rereads SET note=?, status='error' WHERE doc_id=?", (f"Not read: {e}", w["doc_id"]))


def changes(cur: dict, new: dict) -> list[dict]:
    out = []
    for k, label in FIELDS:
        a, b = cur.get(k), new.get(k)
        if (a or "") != (b or "") and not (k == "printed_total" and a and b and abs(float(a) - float(b)) < 0.5):
            out.append({"field": label, "now": a, "new": b})
    if _lines_sig(cur) != _lines_sig(new):
        out.append({"field": "Lines", "now": _lines_sig(cur), "new": _lines_sig(new)})
    return out


def listing() -> list[dict]:
    rows = store.q("SELECT r.*, d.status AS doc_status, d.odoo_id, d.odoo_name, d.data FROM rereads r JOIN documents d ON d.id=r.doc_id "
                   "WHERE r.status IN ('reading','ready','error') ORDER BY r.doc_id DESC")
    for r in rows:
        cur = store.jload(r["data"], {})
        r["cur"] = cur
        r["changes"] = changes(cur, store.jload(r["proposed"], {})) if r["proposed"] else []
    return rows


def apply(doc_id: int) -> str:
    """Use the new reading. Not in Odoo / draft: updated. Posted and not paid: reset to draft, updated, posted
    again. Posted and paid: only the reference (shop, spent by) is changed; anything else must be done in Odoo."""
    r = store.q1("SELECT * FROM rereads WHERE doc_id=? AND status='ready'", (doc_id,))
    doc = store.q1("SELECT * FROM documents WHERE id=?", (doc_id,))
    if not r or not doc:
        raise ValueError("Nothing to apply; read it again.")
    cur, new = store.jload(doc["data"], {}), store.jload(r["proposed"], {})
    if not changes(cur, new):
        store.ex("UPDATE rereads SET status='applied' WHERE doc_id=?", (doc_id,))
        return "no change"
    merged = dict(new)
    if cur.get("partner_id") and not new.get("partner_id"):
        merged["partner_id"] = cur["partner_id"] if new.get("doc_type") != "in_receipt" else None
    for k in ("checked_warnings", "acked"):
        merged.pop(k, None)
    o = odoo()
    how = "updated"
    if doc["odoo_id"]:
        mv = o.read("account.move", [doc["odoo_id"]], ["state", "payment_state", "move_type"])[0]
        only_ref = all(c["field"] in ("Shop / vendor", "Printed name", "Spent by", "Number") for c in changes(cur, new))
        if mv["state"] == "posted" and mv["payment_state"] not in ("not_paid",):
            if not only_ref:
                raise ValueError("Already paid in Odoo: only the shop, number or spent-by can be changed here. Change the rest in Odoo.")
            o.write("account.move", [doc["odoo_id"]], {"ref": bills.receipt_ref({**cur, **{k: merged.get(k) for k in ("partner_english", "partner_printed_name", "spent_by", "ref")}})})
            for k in ("partner_english", "partner_printed_name", "spent_by", "ref"):
                cur[k] = merged.get(k)
            store.ex("UPDATE documents SET data=? WHERE id=?", (store.jdump(cur), doc_id))
            how = "reference changed in Odoo"
        else:
            store.ex("UPDATE documents SET data=? WHERE id=?", (store.jdump(merged), doc_id))
            was_posted = mv["state"] == "posted"
            if was_posted:
                o.call("account.move", "button_draft", ids=[doc["odoo_id"]])
            try:
                bills.update_draft(doc_id)
            except Exception:
                store.ex("UPDATE documents SET data=? WHERE id=?", (store.jdump(cur), doc_id))   # keep what Odoo still has
                raise
            finally:
                if was_posted:
                    o.call("account.move", "action_post", ids=[doc["odoo_id"]])
            how = "reset to draft, updated and posted again" if was_posted else "draft updated in Odoo"
    else:
        store.ex("UPDATE documents SET data=? WHERE id=?", (store.jdump(merged), doc_id))
    bills.recheck(doc_id)
    store.ex("UPDATE rereads SET status='applied' WHERE doc_id=?", (doc_id,))
    store.log("read again applied", {"document": doc_id, "how": how})
    return how


def drop(doc_id: int) -> None:
    store.ex("UPDATE rereads SET status='dropped' WHERE doc_id=?", (doc_id,))
