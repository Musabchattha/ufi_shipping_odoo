"""Bills, receipts and invoices: read with AI, check, create as draft in Odoo, post."""
from __future__ import annotations

import base64
import os
import re
from collections import Counter
from datetime import date, datetime, timedelta

from . import ai, jpbank, learn, store
from .bank import norm as _norm
from .core import guarded, odoo, ref_data, rnd, yen

DOC_TYPES = {
    "in_invoice": "Vendor bill",
    "in_refund": "Vendor refund",
    "in_receipt": "Purchase receipt",
    "out_invoice": "Customer invoice",
    "out_refund": "Customer credit note",
    "not_accounting": "Not an accounting document",
}
PURCHASE_TYPES = {"in_invoice", "in_refund", "in_receipt"}

STATUS_LABELS = {
    "reading": "Reading…",
    "needs_review": "Needs your check",
    "ready": "Ready for Odoo",
    "draft": "Draft in Odoo",
    "posted": "Posted",
    "error": "Problem",
    "skipped": "Skipped",
}


# -- reading -------------------------------------------------------------
def process_file(file_id: int) -> None:
    f = store.q1("SELECT * FROM files WHERE id=?", (file_id,))
    try:
        rd = ref_data()
        with open(f["path"], "rb") as fh:
            data = fh.read()
        out = ai.read_bills(store.get_setting("openai_api_key"), store.get_setting("openai_model", ai.DEFAULT_MODEL),
                            store.get_setting("rules"), rd["accounts"], rd["taxes"], rd["partners"],
                            data, f["filename"], f["mime"])
        docs = out.get("documents") or []
        if not docs:
            raise ai.AIError("No invoice, bill or receipt was found in this file.")
        # read before (a retry, or a restart in the middle): drop the old readings that never went to Odoo, keep the
        # ones already in Odoo and do not add their part again (that would make a second entry in Odoo)
        store.ex("DELETE FROM documents WHERE file_id=? AND odoo_id IS NULL", (file_id,))
        in_odoo = {r["part"] for r in store.q("SELECT part FROM documents WHERE file_id=?", (file_id,))}
        for i, raw in enumerate(docs, 1):
            if i in in_odoo:
                continue
            d = normalise(raw, rd)
            try:
                apply_history(d, rd)
            except Exception as e:
                d.setdefault("ai_warnings", []).append(f"Could not compare with earlier entries in Odoo: {e}")
            st = "skipped" if d["doc_type"] == "not_accounting" else "needs_review"
            doc_id = store.ex("INSERT INTO documents(file_id,part,status,data,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                              (file_id, i, st, store.jdump(d), store.now(), store.now()))
            recheck(doc_id)
        store.ex("UPDATE files SET status='done', error=NULL WHERE id=?", (file_id,))
        if len(docs) == 1:
            file_neatly(file_id, docs and store.jload(store.q1("SELECT data FROM documents WHERE file_id=?", (file_id,))["data"]))
        store.log("read", {"file": f["filename"], "documents": len(docs)})
        if store.get_setting("auto_draft", "1") == "1":
            for d in store.q("SELECT id,status FROM documents WHERE file_id=?", (file_id,)):
                if d["status"] == "ready":
                    try:
                        create_draft(d["id"])
                    except Exception as e:  # keep going, the error is shown on the document
                        store.ex("UPDATE documents SET error=? WHERE id=?", (str(e), d["id"]))
    except Exception as e:
        store.ex("UPDATE files SET status='error', error=? WHERE id=?", (str(e), file_id))
        store.log("read failed", {"file": f["filename"], "error": str(e)})


def normalise(raw: dict, rd: dict) -> dict:
    """Turn the AI answer into the form the review screen edits, with Odoo ids."""
    partner = rd["partner_by_name"].get(raw.get("partner_match") or "")
    if raw.get("doc_type") == "in_receipt":
        partner = None  # purchase receipts have no vendor in Odoo; the shop name goes into the reference
    elif not partner and raw.get("partner_printed_name"):  # a contact you picked before for the same printed name
        row = store.q1("SELECT partner_id FROM aliases WHERE text=?", (_norm(raw["partner_printed_name"]),))
        partner = rd["partner_by_id"].get(row["partner_id"]) if row else None
    lines = []
    for l in raw.get("lines") or []:
        acc = rd["acc_by_code"].get((l.get("account_code") or "").strip())
        tax = rd["tax_by_name"].get(l.get("tax_name") or "")
        qty = l.get("quantity") or 1
        price = l.get("unit_price") or 0
        converted = False
        if l.get("price_includes_tax") and tax and not tax["price_include"] and tax["amount_type"] == "percent":
            price = round(price / (1 + tax["amount"] / 100), 2)
            converted = True
        lines.append({
            "description": l.get("description") or "",
            "english": jpbank.remembered(l.get("description") or "") or l.get("english") or "",
            "quantity": qty,
            "unit_price": price,
            "printed_price": l.get("unit_price"),
            "converted_from_inclusive": converted,
            "account_id": acc["id"] if acc else None,
            "tax_id": tax["id"] if tax else None,
            "why": l.get("why") or "",
        })
    inv_date = _clean_date(raw.get("invoice_date"))
    return {
        "doc_type": raw.get("doc_type") or "in_invoice",
        "partner_id": partner["id"] if partner else None,
        "partner_printed_name": raw.get("partner_printed_name") or "",
        "partner_english": raw.get("partner_english") or "",
        "spent_by": (raw.get("spent_by") or "").strip(),
        "ref": raw.get("ref") or "",
        "invoice_date": inv_date,
        "date": inv_date,
        "due_date": _clean_date(raw.get("due_date")),
        "currency": (raw.get("currency") or "JPY").upper(),
        "lines": lines,
        "printed_subtotal": raw.get("printed_subtotal"),
        "printed_tax": raw.get("printed_tax"),
        "printed_total": raw.get("printed_total"),
        "pages": raw.get("pages") or "",
        "confidence": raw.get("confidence") or "low",
        "ai_warnings": raw.get("warnings") or [],
        "checked_warnings": False,
    }


def _clean_date(s):
    if not s:
        return ""
    try:
        return datetime.strptime(s[:10], "%Y-%m-%d").strftime("%Y-%m-%d")
    except ValueError:
        return ""


def apply_history(d: dict, rd: dict) -> None:
    """Book the lines the way the same contact's earlier documents were booked in Odoo."""
    if not d.get("lines") or d.get("doc_type") == "not_accounting":
        return
    if d.get("partner_id"):
        rows = learn.partner_history(d["partner_id"], d["doc_type"])
        if not rows:
            d["history_note"] = "No earlier documents of this kind from this contact in Odoo; booked from the rules."
            return
        name = rd["partner_by_id"].get(d["partner_id"], {}).get("name", "")
        key = store.get_setting("openai_api_key")
        before_taxes = [l.get("tax_id") for l in d["lines"]]
        pt = d.get("printed_total")
        matched_before = pt is not None and abs(totals(d, rd)["total"] - pt) < 0.5
        try:
            out = ai.refine_lines(key, store.get_setting("openai_model", ai.DEFAULT_MODEL), store.get_setting("rules"),
                                  rd["accounts"], rd["taxes"], name, d["doc_type"], d["lines"], learn.history_text(rows, rd))
            for r in out.get("lines", []):
                i = r["line"] - 1
                if 0 <= i < len(d["lines"]):
                    l = d["lines"][i]
                    acc = rd["acc_by_code"].get((r.get("account_code") or "").strip())
                    if acc:
                        l["account_id"] = acc["id"]
                    if r.get("tax_name") in rd["tax_by_name"]:
                        new_tax = rd["tax_by_name"][r["tax_name"]]["id"]
                        if new_tax != l.get("tax_id") and l.get("converted_from_inclusive"):
                            pass  # keep the converted price consistent with the tax it was converted for
                        else:
                            l["tax_id"] = new_tax
                    elif r.get("tax_name") is None and not l.get("converted_from_inclusive"):
                        l["tax_id"] = None
                    l["learned"] = r.get("why") or ""
        except ai.AIError as e:
            d.setdefault("ai_warnings", []).append(f"Could not compare with earlier entries: {e}")
        if matched_before and abs(totals(d, rd)["total"] - pt) >= 0.5:
            # the past practice would break the printed total, so the document's own tax wins
            for l, t in zip(d["lines"], before_taxes):
                l["tax_id"] = t
            d.setdefault("ai_warnings", []).append(
                "Earlier entries from this contact used different taxes, but those would not match the printed total, "
                "so the tax shown on this document was kept. Please check the tax.")
        for l in d["lines"]:
            dist = learn.usual_analytic(rows, l.get("account_id"))
            if dist:
                l["analytic_distribution"] = dist
                l["analytic_label"] = learn.analytic_names(dist)
        d["history_note"] = f"Compared with {len(rows)} earlier lines from {name} in Odoo."
    elif d.get("doc_type") == "in_receipt":
        rows = learn.label_history("in_receipt")
        hits = 0
        for l in d["lines"]:
            best, score = learn.best_label_match(l.get("english") or l["description"], rows)
            if best and best["account_id"]:
                l["account_id"] = best["account_id"][0]
                l["learned"] = f"Like the earlier receipt line “{best['name']}” ({best['date']})."
                if best.get("analytic_distribution"):
                    l["analytic_distribution"] = best["analytic_distribution"]
                    l["analytic_label"] = learn.analytic_names(best["analytic_distribution"])
                hits += 1
        d["history_note"] = f"{hits} of {len(d['lines'])} line(s) booked like earlier receipts in Odoo." if rows else ""


# -- maths and checks ----------------------------------------------------
def totals(d: dict, rd: dict) -> dict:
    """Same rounding as Odoo for JPY: each line and its tax rounded half up to whole yen."""
    sub = tax = 0.0
    for l in d["lines"]:
        s = rnd((l.get("quantity") or 0) * (l.get("unit_price") or 0))
        t = rd["tax_by_id"].get(l.get("tax_id"))
        tx = rnd(s * t["amount"] / 100) if t and t["amount_type"] == "percent" else 0
        sub += s
        tax += tx
    return {"subtotal": sub, "tax": tax, "total": sub + tax}


def run_checks(doc: dict, rd: dict) -> list[dict]:
    d = store.jload(doc["data"], {})
    out: list[dict] = []

    def err(t):
        out.append({"level": "error", "text": t})

    def warn(t):
        out.append({"level": "warning", "text": t})

    def ok(t):
        out.append({"level": "ok", "text": t})

    t = d.get("doc_type")
    if t == "not_accounting":
        err("The AI thinks this is not a bill, receipt or invoice. Change the type if it is.")
        return out
    if t not in DOC_TYPES:
        err("Pick a document type.")
    # partner
    if d.get("partner_id"):
        ok("Contact found in Odoo: " + rd["partner_by_id"].get(d["partner_id"], {}).get("name", "?"))
    elif t == "in_receipt":
        ok("Purchase receipt without a contact (as agreed).")
    else:
        err(f"Contact not found in Odoo for “{d.get('partner_printed_name') or '?'}”. Pick it, or create it in Odoo first.")
    # dates
    if not d.get("invoice_date"):
        err("The bill date is missing.")
    else:
        dt = datetime.strptime(d["invoice_date"], "%Y-%m-%d").date()
        if dt > date.today():
            err(f"The bill date {d['invoice_date']} is in the future.")
        elif (date.today() - dt).days > 400:
            warn(f"The bill date {d['invoice_date']} is more than a year ago.")
        else:
            ok(f"Bill date {d['invoice_date']}.")
    if d.get("currency") and d["currency"] != rd["me"]["currency"]:
        err(f"The document is in {d['currency']} but the company currency is {rd['me']['currency']}. Enter it in Odoo by hand.")
    if not d.get("ref") and t != "in_receipt":
        warn("No bill number was read. Duplicates are harder to catch without it.")
    # lines
    if not d.get("lines"):
        err("There are no lines.")
    for i, l in enumerate(d.get("lines", []), 1):
        acc = rd["acc_by_id"].get(l.get("account_id"))
        if not acc:
            err(f"Line {i}: pick an account.")
        tax = rd["tax_by_id"].get(l.get("tax_id"))
        if tax:
            want = "purchase" if t in PURCHASE_TYPES else "sale"
            if tax["type_tax_use"] != want:
                err(f"Line {i}: tax “{tax['name']}” is a {tax['type_tax_use']} tax, not a {want} tax.")
        if not (l.get("quantity") or 0) or (l.get("unit_price") is None):
            err(f"Line {i}: quantity or price is missing.")
        if l.get("converted_from_inclusive"):
            ok(f"Line {i}: tax-inclusive price {yen(l.get('printed_price'))} turned into {yen(l['unit_price'])} before tax.")
    # totals
    tt = totals(d, rd)
    pt = d.get("printed_total")
    if pt is None:
        err("The document total could not be read, so the amounts cannot be checked.")
    elif abs(tt["total"] - pt) < 0.5:
        ok(f"Lines add up to the printed total {yen(pt)}.")
    else:
        diff = tt["total"] - pt
        err(f"Lines add up to {yen(tt['total'])} but the document says {yen(pt)} (difference {yen(diff)}).")
    if d.get("printed_tax") is not None and pt is not None and abs(tt["tax"] - d["printed_tax"]) >= 0.5:
        warn(f"Tax works out to {yen(tt['tax'])} but the document shows {yen(d['printed_tax'])}.")
    if doc.get("odoo_id") and doc.get("odoo_total") is not None and pt is not None:
        if abs(doc["odoo_total"] - pt) < 0.5:
            ok(f"Odoo's own total for the draft is {yen(doc['odoo_total'])}, same as the document.")
        else:
            err(f"Odoo's total for the draft is {yen(doc['odoo_total'])}, not {yen(pt)}. Fix the draft before posting.")
    # AI
    if d.get("confidence") == "low":
        warn("The AI was not confident reading this document.")
    for w in d.get("ai_warnings") or []:
        warn("AI note: " + w)
    # Odoo duplicates and history
    if d.get("partner_id") or d.get("ref") or (t == "in_receipt" and d.get("invoice_date") and d.get("printed_total")):
        try:
            out.extend(odoo_checks(doc, d, rd, tt))
        except Exception as e:
            warn(f"Could not check Odoo for duplicates: {e}")
    # duplicates inside the dashboard
    if d.get("ref"):
        others = [o for o in store.q("SELECT id,data,status FROM documents WHERE id!=? AND status!='skipped'", (doc["id"],))
                  if (store.jload(o["data"], {}).get("ref") or "").strip().lower() == d["ref"].strip().lower()
                  and store.jload(o["data"], {}).get("partner_id") == d.get("partner_id")]
        if others:
            err(f"Another uploaded document has the same contact and number {d['ref']} (document #{others[0]['id']}).")
    if t == "in_receipt" and d.get("printed_total") and d.get("invoice_date"):
        # receipts have no contact: the same shop (or no shop name), date and amount is most likely the same receipt
        # uploaded twice (a second photo or scan)
        shop = _norm(d.get("partner_printed_name") or "")
        for o in store.q("SELECT id,data FROM documents WHERE id!=? AND status!='skipped'", (doc["id"],)):
            od = store.jload(o["data"], {})
            if (od.get("doc_type") == "in_receipt" and od.get("invoice_date") == d["invoice_date"]
                    and abs((od.get("printed_total") or 0) - d["printed_total"]) < 0.5
                    and (not shop or not od.get("partner_printed_name") or _norm(od["partner_printed_name"]) == shop)
                    # two tolls of ¥1,130 on one day are real: different printed receipt numbers mean different receipts
                    and not (d.get("ref") and od.get("ref") and _norm(d["ref"]) != _norm(od["ref"]))):
                warn(f"Possible duplicate: uploaded receipt #{o['id']} has the same date {d['invoice_date']} and amount "
                     f"{yen(d['printed_total'])}{' from the same shop' if shop else ''}.")
                break
    if d.get("partner_id") and d.get("printed_total"):
        same = []
        for o in store.q("SELECT id,data FROM documents WHERE id!=? AND status!='skipped'", (doc["id"],)):
            od = store.jload(o["data"], {})
            same_ref = d.get("ref") and (od.get("ref") or "").strip().lower() == d["ref"].strip().lower()
            if od.get("partner_id") == d["partner_id"] and abs((od.get("printed_total") or 0) - d["printed_total"]) < 0.5 and not same_ref:
                same.append(o)
        if same:
            warn(f"Possible duplicate: uploaded document #{same[0]['id']} has the same contact and amount {yen(d['printed_total'])}.")
    return out


def odoo_checks(doc, d, rd, tt) -> list[dict]:
    o = odoo()
    out = []
    t = d["doc_type"]
    base = [["move_type", "=", t], ["state", "!=", "cancel"]]
    if doc.get("odoo_id"):
        base.append(["id", "!=", doc["odoo_id"]])
    if d.get("partner_id"):
        base.append(["partner_id", "=", d["partner_id"]])
    found = []
    if d.get("ref"):
        found = o.search_read("account.move", base + [["ref", "=ilike", d["ref"].strip()]], ["id", "name", "ref", "state"], limit=3)
    if not found and d.get("partner_id") and d.get("invoice_date") and d.get("printed_total"):
        found = o.search_read("account.move", base + [["invoice_date", "=", d["invoice_date"]],
                                                    ["amount_total", "=", d["printed_total"]]], ["id", "name", "ref", "state"], limit=3)
    receipt_twin = False
    if not found and t == "in_receipt" and not d.get("partner_id") and d.get("invoice_date") and d.get("printed_total"):
        # a receipt with no contact: same date and total, and the shop name in the reference when there is one
        dom = base + [["invoice_date", "=", d["invoice_date"]], ["amount_total", "=", d["printed_total"]]]
        for f in o.search_read("account.move", dom, ["name", "ref", "state"], limit=5):
            shop = (d.get("partner_english") or d.get("partner_printed_name") or "").strip().lower()
            same_shop = not shop or not f["ref"] or shop[:12] in f["ref"].lower()
            other_number = d.get("ref") and f["ref"] and d["ref"].strip().lower() not in f["ref"].lower()
            if same_shop and not other_number:
                out.append({"level": "warning", "text": f"Possible duplicate: {f['name'] or 'a draft'} in Odoo is a purchase receipt "
                            f"with the same date and amount {yen(d['printed_total'])} (ref {f['ref'] or '–'}). Check it is a different receipt."})
                receipt_twin = True
                break
    if found:
        f = found[0]
        out.append({"level": "error", "text": f"Already in Odoo: {f['name'] or 'draft'} (ref {f['ref'] or '–'}, {f['state']}). This looks like a duplicate.",
                    "dup_of": f["id"]})
    elif not receipt_twin:
        out.append({"level": "ok", "text": "Not in Odoo yet (no bill with the same contact and number or date and total)."})
        # softer look-alikes: they may be real, so they wait for you instead of blocking
        near = []
        others = [["move_type", "=", t], ["state", "!=", "cancel"]] + ([["id", "!=", doc["odoo_id"]]] if doc.get("odoo_id") else [])
        if d.get("ref"):
            for f in o.search_read("account.move", others + [["ref", "=ilike", d["ref"].strip()]], ["name", "ref", "partner_id", "state"], limit=3):
                near.append(f"the same number {d['ref']} is on {f['name'] or 'a draft'} from {f['partner_id'][1] if f['partner_id'] else 'no contact'}")
        if d.get("partner_id") and d.get("printed_total") and d.get("invoice_date"):
            try:
                d0 = date.fromisoformat(d["invoice_date"])
                win = [["invoice_date", ">=", (d0 - timedelta(days=60)).isoformat()], ["invoice_date", "<=", (d0 + timedelta(days=60)).isoformat()]]
            except ValueError:
                win = []
            for f in o.search_read("account.move", base + win + [["amount_total", "=", d["printed_total"]]], ["name", "ref", "invoice_date", "state"], limit=3):
                near.append(f"{f['name'] or 'a draft'} from this contact has the same amount {yen(d['printed_total'])} (dated {f['invoice_date']}, ref {f['ref'] or '–'})")
        for n in near:
            out.append({"level": "warning", "text": f"Possible duplicate: {n}. Check it is a different bill before posting."})
    if d.get("partner_id"):
        hist = o.search_read("account.move.line", [["partner_id", "=", d["partner_id"]], ["move_id.move_type", "=", t],
                                                    ["parent_state", "=", "posted"], ["display_type", "=", "product"]],
                             ["account_id"], limit=40, order="date desc")
        used = Counter(h["account_id"][0] for h in hist if h["account_id"])
        if used:
            for i, l in enumerate(d["lines"], 1):
                if l.get("account_id") and l["account_id"] not in used:
                    top = rd["acc_by_id"].get(used.most_common(1)[0][0], {})
                    out.append({"level": "warning", "text": f"Line {i}: earlier documents from this contact never used this account; they mostly used {top.get('code')} {top.get('name')}."})
    return out


def recheck(doc_id: int) -> dict:
    doc = store.q1("SELECT * FROM documents WHERE id=?", (doc_id,))
    rd = ref_data()
    checks = run_checks(doc, rd)
    errors = any(c["level"] == "error" for c in checks)
    warnings = any(c["level"] == "warning" for c in checks)
    d = store.jload(doc["data"], {})
    status = doc["status"]
    if status in ("needs_review", "ready"):
        dup_open = any(c["level"] == "warning" and c["text"].startswith("Possible duplicate") and c["text"] not in (d.get("acked") or [])
                       for c in checks)
        status = "ready" if not errors and not dup_open and (not warnings or d.get("checked_warnings")) else "needs_review"
    store.ex("UPDATE documents SET checks=?, status=?, updated_at=? WHERE id=?", (store.jdump(checks), status, store.now(), doc_id))
    return {"checks": checks, "status": status}


def ack_warnings(doc_id: int) -> bool:
    """Same as ticking "I have checked the warnings" on the document page, for bulk use. Possible duplicates are left
    for a look one by one; returns True when one is still open. Red items still block posting."""
    recheck(doc_id)
    doc = store.q1("SELECT * FROM documents WHERE id=?", (doc_id,))
    d = store.jload(doc["data"], {})
    checks = store.jload(doc["checks"], [])
    d["checked_warnings"] = True
    d["acked"] = sorted(set(d.get("acked") or []) | {c["text"] for c in checks if c["level"] == "warning"
                                                    and not c["text"].startswith("Possible duplicate")})
    store.ex("UPDATE documents SET data=? WHERE id=?", (store.jdump(d), doc_id))
    recheck(doc_id)
    return any(c["level"] == "warning" and c["text"].startswith("Possible duplicate") and c["text"] not in d["acked"] for c in checks)


def can_post(doc: dict) -> tuple[bool, str]:
    checks = store.jload(doc["checks"], [])
    d = store.jload(doc["data"], {})
    if any(c["level"] == "error" for c in checks):
        return False, "Fix the red items first."
    if any(c["level"] == "warning" for c in checks) and not d.get("checked_warnings"):
        return False, "Tick “I have checked the warnings” first."
    new_dup = [c["text"] for c in checks if c["level"] == "warning" and c["text"].startswith("Possible duplicate")
               and c["text"] not in (d.get("acked") or [])]
    if new_dup:
        return False, new_dup[0] + " (found after you ticked the warnings box; tick it again once checked)."
    return True, ""


# -- Odoo ------------------------------------------------------------------
def receipt_ref(d: dict) -> str:
    """Odoo reference: the printed number; for a purchase receipt with no vendor, the shop name in front of it."""
    ref = (d.get("ref") or "").strip()
    if d.get("doc_type") == "in_receipt" and not d.get("partner_id"):
        shop = (d.get("partner_english") or d.get("partner_printed_name") or "").strip()
        if shop and shop.lower() not in ref.lower():
            ref = f"{shop} {ref}".strip()
    who = (d.get("spent_by") or "").strip()
    if who and d.get("doc_type") == "in_receipt" and f"spent by {who}".lower() not in ref.lower():
        ref = f"{ref} · spent by {who}".strip(" ·")     # the person's name in Odoo, so the cash line can be found
    return ref


def set_type(doc_id: int, doc_type: str) -> str:
    """Re-sort a document as a vendor bill or a purchase receipt (no vendor), also on its Odoo draft."""
    doc = store.q1("SELECT * FROM documents WHERE id=?", (doc_id,))
    if doc["status"] == "posted":
        raise ValueError("already posted in Odoo")
    d = store.jload(doc["data"])
    d["doc_type"] = doc_type
    if doc_type == "in_receipt":
        d["partner_id"] = None
    elif not d.get("partner_id") and d.get("partner_printed_name"):
        row = store.q1("SELECT partner_id FROM aliases WHERE text=?", (_norm(d["partner_printed_name"]),))
        d["partner_id"] = row["partner_id"] if row else None
    store.ex("UPDATE documents SET data=?, updated_at=? WHERE id=?", (store.jdump(d), store.now(), doc_id))
    if doc["odoo_id"]:
        update_draft(doc_id)  # same Odoo draft, new type and contact; nothing is deleted
    else:
        recheck(doc_id)
    return "receipt" if doc_type == "in_receipt" else "bill"



def create_partner(doc_id: int, name: str = "") -> tuple[int, str]:
    """A vendor that is not in Odoo yet: create it with the English name (the printed name goes in its notes)."""
    doc = store.q1("SELECT * FROM documents WHERE id=?", (doc_id,))
    d = store.jload(doc["data"])
    name = name or d.get("partner_english") or d.get("partner_printed_name")
    if not name:
        raise ValueError("Type the contact's name first.")
    rd = ref_data()
    if name in rd["partner_by_name"]:
        pid = rd["partner_by_name"][name]["id"]
    else:
        out = d["doc_type"] in ("out_invoice", "out_refund")
        pid = odoo().create("res.partner", [{"name": name, "is_company": True,
                                              **({"customer_rank": 1} if out else {"supplier_rank": 1}),
                                              **({"comment": f"Name as printed: {d['partner_printed_name']}"} if d.get("partner_printed_name") and d["partner_printed_name"] != name else {})}])[0]
        store.log("contact created", {"document": doc_id, "name": name, "partner_id": pid})
        from .core import clear_cache
        clear_cache()
    d["partner_id"] = pid
    if d.get("partner_printed_name"):
        store.ex("INSERT OR REPLACE INTO aliases(text,partner_id,partner_name,source) VALUES(?,?,?,?)",
                 (_norm(d["partner_printed_name"]), pid, name, "you"))
    store.ex("UPDATE documents SET data=? WHERE id=?", (store.jdump(d), doc_id))
    recheck(doc_id)
    return pid, name



def no_vendor(doc: dict, d: dict) -> bool:
    """A vendor bill (not a shop receipt) whose vendor is not in Odoo yet."""
    return (d.get("doc_type") in ("in_invoice", "in_refund") and not d.get("partner_id")
            and doc.get("status") not in ("posted", "skipped"))


def add_vendor(doc_id: int, name: str = "") -> tuple[str, int]:
    """Create the missing vendor in Odoo (English name), pick it on this bill and on every other bill printed
    with the same name, and update any Odoo drafts. Returns (name, number of bills that got it)."""
    doc = store.q1("SELECT * FROM documents WHERE id=?", (doc_id,))
    printed = store.jload(doc["data"]).get("partner_printed_name")
    pid, name = create_partner(doc_id, name)
    ids = [doc_id]
    if printed:
        for o in store.q("SELECT * FROM documents WHERE id!=? AND status NOT IN ('posted','skipped')", (doc_id,)):
            od = store.jload(o["data"])
            if not od.get("partner_id") and od.get("doc_type") in ("in_invoice", "in_refund") \
                    and _norm(od.get("partner_printed_name") or "") == _norm(printed):
                od["partner_id"] = pid
                store.ex("UPDATE documents SET data=? WHERE id=?", (store.jdump(od), o["id"]))
                recheck(o["id"])
                ids.append(o["id"])
    for i in ids:
        r = store.q1("SELECT odoo_id, status FROM documents WHERE id=?", (i,))
        if r["odoo_id"] and r["status"] == "draft":
            try:
                update_draft(i)
            except Exception as e:
                store.log("draft not updated with new vendor", {"document": i, "error": str(e)})
    return name, len(ids)


def move_vals(d: dict) -> dict:
    vals = {
        "move_type": d["doc_type"],
        "invoice_date": d["invoice_date"],
        "date": d.get("date") or d["invoice_date"],
        "ref": receipt_ref(d) or False,
        "partner_id": d.get("partner_id") or False,
        "invoice_line_ids": [[0, 0, {
            "name": jpbank.odoo_text(l.get("english") or "", l["description"] or "", "bill_text") or "/",
            "quantity": l["quantity"],
            "price_unit": l["unit_price"],
            "account_id": l["account_id"],
            "tax_ids": [[6, 0, [l["tax_id"]] if l.get("tax_id") else []]],
            **({"analytic_distribution": l["analytic_distribution"]} if l.get("analytic_distribution") else {}),
        }] for l in d["lines"]],
    }
    if d.get("due_date"):
        vals["invoice_date_due"] = d["due_date"]
    return vals


@guarded("doc")
def create_draft(doc_id: int) -> None:
    doc = store.q1("SELECT * FROM documents WHERE id=?", (doc_id,))
    if doc["odoo_id"]:
        raise ValueError("This document is already in Odoo.")
    recheck(doc_id)
    doc = store.q1("SELECT * FROM documents WHERE id=?", (doc_id,))
    okay, why = can_post(doc)
    if not okay:
        raise ValueError(why)
    d = store.jload(doc["data"])
    o = odoo()
    move_id = o.create("account.move", [move_vals(d)])[0]
    mv = o.read("account.move", [move_id], ["amount_total", "name", "state"])[0]
    store.ex("UPDATE documents SET odoo_id=?, odoo_name=?, odoo_total=?, status='draft', error=NULL, updated_at=? WHERE id=?",
             (move_id, mv["name"] or None, mv["amount_total"], store.now(), doc_id))
    store.log("draft created", {"document": doc_id, "odoo_id": move_id, "total": mv["amount_total"]})
    _attach(o, doc, move_id)
    recheck(doc_id)
    doc = store.q1("SELECT * FROM documents WHERE id=?", (doc_id,))
    if store.get_setting("auto_post", "0") == "1":
        checks = store.jload(doc["checks"], [])
        if not any(c["level"] in ("error", "warning") for c in checks):
            post(doc_id)


def _attach(o, doc, move_id):
    f = store.q1("SELECT * FROM files WHERE id=?", (doc["file_id"],))
    if not f or not os.path.exists(f["path"]):
        return
    with open(f["path"], "rb") as fh:
        b64 = base64.b64encode(fh.read()).decode()
    try:
        o.create("ir.attachment", [{"name": os.path.basename(f["path"]), "datas": b64, "res_model": "account.move",
                                    "res_id": move_id, "mimetype": f["mime"] or "application/pdf"}])
    except Exception as e:
        store.log("attach failed", {"document": doc["id"], "error": str(e)})


@guarded("doc")
def update_draft(doc_id: int) -> None:
    """Send the edited lines to the draft already in Odoo."""
    doc = store.q1("SELECT * FROM documents WHERE id=?", (doc_id,))
    o = odoo()
    mv = o.read("account.move", [doc["odoo_id"]], ["state", "invoice_line_ids"])[0]
    if mv["state"] != "draft":
        raise ValueError("The entry in Odoo is no longer a draft, so it was not changed.")
    d = store.jload(doc["data"])
    vals = move_vals(d)
    vals["invoice_line_ids"] = [[2, i, 0] for i in mv["invoice_line_ids"]] + vals["invoice_line_ids"]
    o.write("account.move", [doc["odoo_id"]], vals)
    total = o.read("account.move", [doc["odoo_id"]], ["amount_total"])[0]["amount_total"]
    store.ex("UPDATE documents SET odoo_total=?, updated_at=? WHERE id=?", (total, store.now(), doc_id))
    store.log("draft updated", {"document": doc_id, "odoo_id": doc["odoo_id"], "total": total})
    recheck(doc_id)


@guarded("doc")
def post(doc_id: int) -> None:
    doc = store.q1("SELECT * FROM documents WHERE id=?", (doc_id,))
    if not doc["odoo_id"]:
        raise ValueError("Create the draft in Odoo first.")
    recheck(doc_id)
    doc = store.q1("SELECT * FROM documents WHERE id=?", (doc_id,))
    okay, why = can_post(doc)
    if not okay:
        raise ValueError(why)
    d = store.jload(doc["data"])
    o = odoo()
    mv = o.read("account.move", [doc["odoo_id"]], ["state", "amount_total"])[0]
    if mv["state"] == "posted":
        pass
    elif mv["state"] != "draft":
        raise ValueError(f"The entry in Odoo is {mv['state']}, so it was not posted.")
    elif abs(mv["amount_total"] - (d.get("printed_total") or 0)) >= 0.5:
        raise ValueError(f"Odoo's total {yen(mv['amount_total'])} differs from the document {yen(d.get('printed_total'))}. Not posted.")
    else:
        o.call("account.move", "action_post", ids=[doc["odoo_id"]])
    mv = o.read("account.move", [doc["odoo_id"]], ["name", "state", "amount_total"])[0]
    store.ex("UPDATE documents SET status='posted', odoo_name=?, odoo_total=?, updated_at=? WHERE id=?",
             (mv["name"], mv["amount_total"], store.now(), doc_id))
    store.log("posted", {"document": doc_id, "odoo": mv["name"], "total": mv["amount_total"]})


# -- tidy file names -----------------------------------------------------
def _safe(s: str) -> str:
    s = re.sub(r"[\\/:*?\"<>|\s]+", "_", s or "").strip("_.")
    return s[:60] or "unknown"


def file_neatly(file_id: int, d: dict | None) -> None:
    """Move the upload to files/<year-month>/<type>/<date>_<contact>_<number>.<ext>."""
    if not d:
        return
    f = store.q1("SELECT * FROM files WHERE id=?", (file_id,))
    rd = ref_data()
    who = rd["partner_by_id"].get(d.get("partner_id"), {}).get("name") or d.get("partner_english") or d.get("partner_printed_name") or "no-contact"
    month = (d.get("invoice_date") or "undated")[:7]
    folder = os.path.join(store.FILES_DIR, month, DOC_TYPES.get(d.get("doc_type"), "other").replace(" ", "_"))
    os.makedirs(folder, exist_ok=True)
    ext = os.path.splitext(f["filename"])[1].lower() or ".pdf"
    name = f"{d.get('invoice_date') or 'undated'}_{_safe(who)}_{_safe(d.get('ref') or str(file_id))}{ext}"
    target = os.path.join(folder, name)
    n = 2
    while os.path.exists(target) and target != f["path"]:
        target = os.path.join(folder, name.replace(ext, f"_{n}{ext}"))
        n += 1
    if target != f["path"]:
        os.replace(f["path"], target)
        store.ex("UPDATE files SET path=? WHERE id=?", (target, file_id))
