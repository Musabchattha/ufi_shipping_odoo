"""UFI accounting dashboard: upload bills and bank statements, check them, send them to Odoo."""
from __future__ import annotations

import hashlib
import hmac
import mimetypes
import os
import queue
import secrets
import threading
import time
import traceback
from urllib.parse import quote, urlparse

from fastapi import FastAPI, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from . import ai, bank, bills, chaser, contacts, finish, reconcile, jpbank, repair, reread, learn, ledgers, mailbox, store
from .core import clear_cache, ref_data, yen
from .rules import DEFAULT_RULES

HERE = os.path.dirname(__file__)
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, max_body_size=400 * 1024 * 1024)
app.mount("/static", StaticFiles(directory=os.path.join(HERE, "static")), name="static")
tpl = Jinja2Templates(directory=os.path.join(HERE, "templates"))
tpl.env.filters["yen"] = yen
tpl.env.filters["en"] = contacts.show
tpl.env.filters["en_plain"] = contacts.plain
tpl.env.globals.update(DOC_TYPES=bills.DOC_TYPES, STATUS=bills.STATUS_LABELS)

ADMIN_USER = os.environ.get("ADMIN_USER", "admin")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
MAX_UPLOAD = 40 * 1024 * 1024
ALLOWED = (".pdf", ".png", ".jpg", ".jpeg", ".webp", ".csv", ".xlsx", ".xlsm", ".txt")

# -- background reader ---------------------------------------------------------
jobs: queue.Queue = queue.Queue()


def worker():
    while True:
        fid = jobs.get()
        try:
            f = store.q1("SELECT * FROM files WHERE id=?", (fid,))
            if f:
                store.ex("UPDATE files SET status='reading' WHERE id=?", (fid,))
                {"statement": bank.process_file, "cash": bank.process_file, "ledger": ledgers.process_file}.get(f["kind"], bills.process_file)(fid)
        except Exception:
            store.ex("UPDATE files SET status='error', error=? WHERE id=?", (traceback.format_exc()[-800:], fid))
        finally:
            jobs.task_done()


@app.on_event("startup")
def startup():
    store.conn()
    if not store.get_setting("rules"):
        store.set_setting("rules", DEFAULT_RULES)
    for f in store.q("SELECT id FROM files WHERE status IN ('queued','reading') ORDER BY id"):
        jobs.put(f["id"])
    for _ in range(int(os.environ.get("WORKERS", "2"))):
        threading.Thread(target=worker, daemon=True).start()
    threading.Thread(target=mailbox.loop, args=(add_file,), daemon=True).start()
    reread.resume()   # read-agains cut off by a restart carry on

    def clean_memory():
        try:
            bank.purge_memory()
        except Exception as e:
            store.log("remembered accounts not cleaned", str(e))
        # warm the caches so the first Match page does not wait for Odoo
        try:
            for j in ref_data()["bank_journals"]:
                learn.bank_history(j["id"])
            bank.open_items()
        except Exception:
            pass
    threading.Thread(target=clean_memory, daemon=True).start()


# -- auth and CSRF -------------------------------------------------------------
_fails: dict[str, list[float]] = {}


@app.middleware("http")
async def guard(request: Request, call_next):
    path = request.url.path
    if path.startswith("/static") or path in ("/login", "/health"):
        return await call_next(request)
    if not request.session.get("user"):
        if path.endswith(".json"):
            return HTMLResponse("Signed out", 401)
        nxt = path + ("?" + request.url.query if request.url.query else "") if request.method == "GET" else ""
        if not nxt:  # a form sent after the session ran out: go back to the page it came from
            ref = urlparse(request.headers.get("referer") or "")
            if ref.netloc == request.headers.get("host"):
                nxt = ref.path + ("?" + ref.query if ref.query else "")
        return RedirectResponse("/login" + ("?next=" + quote(nxt, safe="") if nxt and nxt != "/" else ""), 303)
    if request.method == "POST":
        # The session cookie is SameSite=strict; also refuse posts that come from another site.
        origin = request.headers.get("origin") or request.headers.get("referer") or ""
        if origin and urlparse(origin).netloc != request.headers.get("host"):
            return HTMLResponse("Refused: this form was sent from another website.", 403)
    return await call_next(request)


# added after guard so that it runs first (outermost)
app.add_middleware(SessionMiddleware, secret_key=hashlib.sha256(("session:" + os.environ.get("APP_SECRET", "")).encode()).hexdigest(),
                   session_cookie="ufi_dash", max_age=12 * 3600, same_site="strict",
                   https_only=os.environ.get("COOKIE_SECURE", "0") == "1")


def render(request: Request, name: str, **ctx):
    ctx.setdefault("flash", request.session.pop("flash", None))
    ctx["csrf"] = request.session.get("csrf", "")
    ctx["request"] = request
    ctx["counts"] = counts()
    ctx["receipt_ref"] = bills.receipt_ref
    return tpl.TemplateResponse(request, name, ctx)


def flash(request: Request, text: str, kind: str = "ok"):
    request.session["flash"] = {"text": text, "kind": kind}


def counts():
    c = {r["status"]: r["n"] for r in store.q("SELECT status, COUNT(*) n FROM documents GROUP BY status")}
    c["reading"] = store.q1("SELECT COUNT(*) n FROM files WHERE status IN ('queued','reading')")["n"]
    c["file_errors"] = store.q1("SELECT COUNT(*) n FROM files WHERE status='error'")["n"]
    c["statements_open"] = store.q1("SELECT COUNT(*) n FROM statements WHERE status IN ('needs_review','ready')")["n"]
    return c


@app.get("/health")
def health():
    return {"ok": True}


def _safe_next(v: str | None) -> str:
    v = v or ""
    return v if v.startswith("/") and not v.startswith("//") and "\\" not in v and not v.startswith("/login") else "/"


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    return tpl.TemplateResponse(request, "login.html", {"request": request, "error": None, "next": _safe_next(request.query_params.get("next")),
                                                        "no_password": not ADMIN_PASSWORD})


@app.post("/login")
async def login(request: Request):
    form = await request.form(max_fields=50000, max_files=300)
    ip = request.client.host if request.client else "?"
    recent = [t for t in _fails.get(ip, []) if t > time.time() - 900]
    if len(recent) >= 8:
        return tpl.TemplateResponse(request, "login.html", {"request": request, "error": "Too many tries. Wait 15 minutes.", "no_password": False,
                                                            "next": _safe_next(form.get("next"))})
    good = ADMIN_PASSWORD and hmac.compare_digest(str(form.get("username", "")), ADMIN_USER) \
        and hmac.compare_digest(str(form.get("password", "")), ADMIN_PASSWORD)
    if not good:
        _fails[ip] = recent + [time.time()]
        return tpl.TemplateResponse(request, "login.html", {"request": request, "error": "Wrong name or password.", "no_password": not ADMIN_PASSWORD,
                                                            "next": _safe_next(form.get("next"))})
    request.session.clear()
    request.session.update(user=ADMIN_USER, csrf=secrets.token_urlsafe(24))
    store.log("login", {"ip": ip})
    return RedirectResponse(_safe_next(form.get("next")), 303)


@app.get("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", 303)


# -- home and upload -----------------------------------------------------------
@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    configured = bool(store.get_setting("odoo_url") and store.get_setting("odoo_api_key") and store.get_setting("openai_api_key"))
    files = store.q("SELECT * FROM files ORDER BY id DESC LIMIT 15")
    todo = {"unmatched": None}
    if configured:
        try:
            rd = ref_data()
            todo["unmatched"] = [{"id": j["id"], "name": j["name"],
                                  "n": odoo_count("account.bank.statement.line", [["journal_id", "=", j["id"]], ["is_reconciled", "=", False]])}
                                 for j in rd["bank_journals"]]
        except Exception:
            pass
    return render(request, "home.html", configured=configured, files=files, todo=todo)


def odoo_count(model, domain):
    from .core import odoo
    return odoo().call(model, "search_count", domain=domain)


def add_file(name: str, data: bytes, kind: str, mime: str | None = None) -> str | None:
    """Save one upload and queue it for reading. Returns why it was skipped, or None."""
    name = os.path.basename(name or "file")
    if not name.lower().endswith(ALLOWED):
        return "type not supported"
    if len(data) > MAX_UPLOAD:
        return "over 40 MB"
    digest = hashlib.sha256(data).hexdigest()
    if store.q1("SELECT id FROM files WHERE sha256=?", (digest,)):
        return "already uploaded"
    inbox = os.path.join(store.FILES_DIR, "inbox")
    os.makedirs(inbox, exist_ok=True)
    fid = store.ex("INSERT INTO files(filename,sha256,mime,kind,status,created_at) VALUES(?,?,?,?,?,?)",
                   (name, digest, mime or mimetypes.guess_type(name)[0] or "", kind, "queued", store.now()))
    path = os.path.join(inbox, f"{fid}_{bills._safe(os.path.splitext(name)[0])}{os.path.splitext(name)[1].lower()}")
    with open(path, "wb") as fh:
        fh.write(data)
    store.ex("UPDATE files SET path=? WHERE id=?", (path, fid))
    jobs.put(fid)
    return None


@app.post("/upload")
async def upload(request: Request):
    form = await request.form(max_fields=50000, max_files=300)
    kind = form.get("kind") or "bill"
    if kind not in ("bill", "statement", "cash", "ledger"):
        kind = "bill"
    files: list[UploadFile] = [f for f in form.getlist("files") if hasattr(f, "filename") and f.filename]
    added, skipped = 0, []
    for up in files:
        name = os.path.basename(up.filename)
        why = add_file(name, await up.read(), kind, up.content_type)
        if why:
            skipped.append(f"{name} ({why})")
        else:
            added += 1
    msg = f"{added} file(s) uploaded. The AI is reading them now; this page updates by itself." if added else "Nothing new was uploaded."
    if skipped:
        msg += " Skipped: " + "; ".join(skipped)
    flash(request, msg, "ok" if added else "warn")
    if request.headers.get("x-upload") == "1":  # upload sent by the page script (progress bar)
        return {"redirect": "/"}
    return RedirectResponse("/", 303)


@app.get("/files/{fid}/raw")
def raw_file(fid: int):
    f = store.q1("SELECT * FROM files WHERE id=?", (fid,))
    if not f or not f["path"] or not os.path.exists(f["path"]):
        return HTMLResponse("File not found", 404)
    return FileResponse(f["path"], media_type=f["mime"] or None, filename=os.path.basename(f["path"]),
                        content_disposition_type="inline")


@app.post("/files/{fid}")
async def file_action(request: Request, fid: int):
    form = await request.form(max_fields=50000, max_files=300)
    act = form.get("action")
    f = store.q1("SELECT * FROM files WHERE id=?", (fid,))
    if not f and act != "retry_all":
        return RedirectResponse("/", 303)
    if act == "retry_all":
        bad = store.q("SELECT id FROM files WHERE status='error'")
        for b in bad:
            store.ex("UPDATE files SET status='queued', error=NULL WHERE id=?", (b["id"],))
            jobs.put(b["id"])
        flash(request, f"Reading {len(bad)} file(s) again.")
        return RedirectResponse("/", 303)
    if act == "retry":
        store.ex("UPDATE files SET status='queued', error=NULL WHERE id=?", (fid,))
        jobs.put(fid)
        flash(request, f"Reading {f['filename']} again.")
    elif act == "delete":
        in_odoo = store.q1("SELECT COUNT(*) n FROM documents WHERE file_id=? AND odoo_id IS NOT NULL", (fid,))["n"]
        if in_odoo:
            flash(request, "This file already has entries in Odoo, so it was kept.", "warn")
        else:
            store.ex("DELETE FROM documents WHERE file_id=?", (fid,))
            store.ex("DELETE FROM statements WHERE file_id=?", (fid,))
            store.ex("DELETE FROM ledgers WHERE file_id=?", (fid,))
            store.ex("DELETE FROM files WHERE id=?", (fid,))
            if f["path"] and os.path.exists(f["path"]):
                os.remove(f["path"])
            store.log("file deleted", f["filename"])
            flash(request, f"Deleted {f['filename']}.")
    return RedirectResponse(form.get("back") or "/", 303)


@app.get("/status.json")
def status_json():
    return {"reading": counts()["reading"]}


# -- documents -------------------------------------------------------------------
# -- finish an upload: draft, post, payment and match in one press --------------------------------------
@app.get("/finish", response_class=HTMLResponse)
def finish_page(request: Request, file: int = 0, ids: str = ""):
    rows, error = [], None
    f = store.q1("SELECT * FROM files WHERE id=?", (file,)) if file else None
    only = [int(x) for x in ids.split(",") if x.isdigit()]
    qp = request.query_params
    filt = {k: (qp.get(k) or "").strip() for k in ("q", "spent_by", "doc_type", "date_from", "date_to")}
    try:
        rows = finish.plan(file or None, only or None, filt)
    except Exception as e:
        error = str(e)
    people = sorted({(r["d"].get("spent_by") or "").strip() for r in rows if (r["d"].get("spent_by") or "").strip()}, key=str.lower)
    try:
        ps = finish.pay_status([r["doc"] for r in rows])
    except Exception:
        ps = {}
    for r in rows:
        r["pay"] = ps.get(r["doc"]["id"])
        if r["pay"] == "duplicate":
            r["pay_note"] = r["doc"].get("dup_note")
    show = qp.get("show") or "todo"          # pending by default; matched ones and duplicates have their own tabs
    n_matched = sum(1 for r in rows if r["pay"] == "matched")
    n_dup = sum(1 for r in rows if r["pay"] == "duplicate")
    n_todo = len(rows) - n_matched - n_dup
    if show == "todo":
        rows = [r for r in rows if r["pay"] not in ("matched", "duplicate")]
    elif show != "all":
        rows = [r for r in rows if r["pay"] == show]
    return render(request, "finish.html", show=show, PAY=finish.PAY_LABELS, n_matched=n_matched, n_dup=n_dup, n_todo=n_todo, rows=rows, error=error, file=f, doc_types=bills.DOC_TYPES, ids=",".join(map(str, only)),
                  filt=filt, people=people, filtering=any(filt.values()),
                  reading=store.q1("SELECT COUNT(*) n FROM files WHERE status IN ('queued','reading')")["n"])


@app.post("/finish")
async def finish_do(request: Request):
    form = await request.form(max_fields=50000, max_files=300)
    picks = {}
    for k in form.getlist("pick"):
        if k.isdigit():
            line = form.get(f"line_{k}") or ""
            picks[int(k)] = int(line) if line.isdigit() else None
    file = form.get("file") or ""
    if form.get("action") == "ack":
        fix = [int(k) for k in form.getlist("fix") if k.isdigit()]
        dups, done = [], 0
        for i in fix:
            try:
                if bills.ack_warnings(i):
                    dups.append(f"#{i}")
                done += 1
            except Exception as e:
                dups.append(f"#{i} ({e})")
        flash(request, f"Warnings marked as checked on {done} document(s)." + (f" Still to look at one by one (possible duplicate): {', '.join(dups[:12])}." if dups else ""),
              "warn" if dups else "ok")
        picks = {}
    elif not picks:
        flash(request, "Nothing was ticked.", "warn")
    else:
        res = finish.run(picks)
        bad = [r for r in res if "stopped" in r or "not paid" in r]
        flash(request, " | ".join(res), "warn" if bad else "ok")
    back = form.get("back") or ""
    if back.startswith("/finish"):
        return RedirectResponse(back, 303)
    ids = form.get("ids") or ""
    return RedirectResponse("/finish" + (f"?file={file}" if file.isdigit() else f"?ids={ids}" if ids else ""), 303)


@app.get("/documents", response_class=HTMLResponse)
def documents(request: Request, status: str = ""):
    sql = "SELECT d.*, f.filename FROM documents d JOIN files f ON f.id=d.file_id"
    args = ()
    matched_tab = status == "matched"      # matched with bank/cash: their own tab, left out of every other tab
    dup_tab = status == "duplicate"        # second uploads of entries already in Odoo: their own tab too
    if matched_tab:
        sql += " WHERE d.status='posted'"
    elif dup_tab:
        sql += " WHERE d.odoo_id IS NULL AND d.status!='skipped'"
    elif status:
        sql += " WHERE d.status=?"
        args = (status,)
    qp = request.query_params
    f = {k: (qp.get(k) or "").strip() for k in ("q", "spent_by", "doc_type", "date_from", "date_to")}
    filtering = any(f.values())
    rows = store.q(sql + f" ORDER BY d.id DESC LIMIT {5000 if filtering else 500}", args)
    try:
        rd = ref_data()
    except Exception:
        rd = None
    for r in rows:
        r["d"] = store.jload(r["data"], {})
        r["errors"] = sum(1 for c in store.jload(r["checks"], []) if c["level"] == "error")
        r["warnings"] = sum(1 for c in store.jload(r["checks"], []) if c["level"] == "warning")
        r["check_text"] = "\n".join(("✗ " if c["level"] == "error" else "! ") + c["text"]
                                    for c in store.jload(r["checks"], []) if c["level"] in ("error", "warning"))
        r["partner"] = (rd["partner_by_id"].get(r["d"].get("partner_id"), {}).get("name") if rd else None) or r["d"].get("partner_english") or r["d"].get("partner_printed_name")
        r["no_vendor"] = bills.no_vendor(r, r["d"])
    people = sorted({(r["d"].get("spent_by") or "").strip() for r in rows if (r["d"].get("spent_by") or "").strip()}, key=str.lower)
    if filtering:
        rows = [r for r in rows if _doc_matches(r, f)]
    try:
        ps = finish.pay_status(rows)
    except Exception:
        ps = {}
    for r in rows:
        r["pay"] = ps.get(r["id"])
        if r["pay"] == "duplicate":
            r["pay_note"] = r.get("dup_note")
    pay_f = qp.get("pay") or ""
    pay_counts = {}
    for r in rows:
        pay_counts[r["pay"]] = pay_counts.get(r["pay"], 0) + 1
    n_matched = pay_counts.get("matched", 0)
    if not matched_tab and not dup_tab and status not in ("", "posted"):
        try:      # the tab count covers every posted document, not only this tab's
            posted = store.q("SELECT id, odoo_id FROM documents WHERE status='posted' AND odoo_id IS NOT NULL ORDER BY id DESC LIMIT 5000")
            n_matched = sum(1 for v in finish.pay_status(posted).values() if v == "matched")
        except Exception:
            pass
    n_dup = store.q1("SELECT COUNT(*) n FROM documents WHERE odoo_id IS NULL AND status!='skipped' AND checks LIKE '%Already in Odoo%'")["n"]
    rows = [r for r in rows if (r["pay"] == "matched") == matched_tab and (r["pay"] == "duplicate") == dup_tab]
    if pay_f:
        rows = [r for r in rows if r["pay"] == pay_f or (pay_f == "open" and r["pay"] in ("unpaid", "partial", "waiting"))]
    n_novendor = sum(1 for r in rows if r["no_vendor"])
    if request.query_params.get("novendor"):
        rows = [r for r in rows if r["no_vendor"]]
    accounts = [a for a in (rd["accounts"] if rd else []) if a["account_type"] not in bank.BLOCKED_TYPES]
    return render(request, "documents.html", rows=rows, status=status, n_novendor=n_novendor, accounts=accounts,
                  pay_f=pay_f, pay_counts=pay_counts, PAY=finish.PAY_LABELS, n_matched=n_matched,
                  novendor=bool(request.query_params.get("novendor")), f=f, people=people, filtering=filtering,
                  total=sum(r["d"].get("printed_total") or 0 for r in rows))


def _doc_matches(r: dict, f: dict) -> bool:
    d = r["d"]
    if f["spent_by"] and (d.get("spent_by") or "").strip().lower() != f["spent_by"].lower():
        return False
    if f["doc_type"] and d.get("doc_type") != f["doc_type"]:
        return False
    when = d.get("invoice_date") or ""
    if f["date_from"] and (not when or when < f["date_from"]):
        return False
    if f["date_to"] and (not when or when > f["date_to"]):
        return False
    if f["q"]:
        hay = " ".join(str(x) for x in (
            r.get("partner"), d.get("partner_printed_name"), d.get("partner_english"), d.get("ref"), d.get("spent_by"),
            r.get("odoo_name"), r.get("filename"), d.get("printed_total"), d.get("invoice_date"),
            *(f"{l.get('description', '')} {l.get('english', '')}" for l in d.get("lines") or []))).lower()
        hay += " " + hay.replace(",", "").replace(".0 ", " ")
        for w in f["q"].lower().split():
            if w.replace(",", "").replace("¥", "") not in hay:
                return False
    return True


@app.get("/documents/{doc_id}", response_class=HTMLResponse)
def document(request: Request, doc_id: int):
    doc = store.q1("SELECT * FROM documents WHERE id=?", (doc_id,))
    if not doc:
        return RedirectResponse("/documents", 303)
    f = store.q1("SELECT * FROM files WHERE id=?", (doc["file_id"],))
    try:
        rd = ref_data()
    except Exception as e:
        flash(request, f"Cannot load accounts from Odoo: {e}", "error")
        return RedirectResponse("/settings", 303)
    d = store.jload(doc["data"], {})
    t = bills.totals(d, rd)
    can, why = bills.can_post(doc)
    nxt = store.q1("SELECT id FROM documents WHERE status='needs_review' AND id!=? ORDER BY id LIMIT 1", (doc_id,))
    pay = None
    if doc["status"] == "posted" and doc["odoo_id"]:
        try:
            pay = bank.lines_for_document(doc["odoo_id"])
            if pay.get("open_item") and pay.get("mode") == "bill":
                try:
                    pay["booked"] = bank.booked_lines_for(doc["odoo_id"])
                except Exception:
                    pay["booked"] = []
        except Exception as e:
            pay = {"error": str(e)}
    odoo_url = store.get_setting("odoo_url").rstrip("/")
    return render(request, "document.html", doc=doc, d=d, f=f, rd=rd, totals=t, checks=store.jload(doc["checks"], []),
                  can_post=can, why=why, next_id=nxt["id"] if nxt else None, odoo_url=odoo_url, pay=pay)


def _num(v, default=0.0):
    try:
        return float(str(v).replace(",", "").replace("¥", "").strip())
    except (TypeError, ValueError):
        return default


@app.post("/documents/{doc_id}")
async def document_action(request: Request, doc_id: int):
    form = await request.form(max_fields=50000, max_files=300)
    act = form.get("action", "save")
    doc = store.q1("SELECT * FROM documents WHERE id=?", (doc_id,))
    if not doc:
        return RedirectResponse("/documents", 303)
    d = store.jload(doc["data"], {})
    if doc["status"] != "posted" and act in ("save", "draft", "update_draft", "post", "new_partner"):
        d["doc_type"] = form.get("doc_type") or d.get("doc_type")
        d["partner_id"] = int(form.get("partner_id")) if (form.get("partner_id") or "").isdigit() else None
        for k in ("ref", "invoice_date", "date", "due_date"):
            d[k] = (form.get(k) or "").strip()
        if "spent_by" in form:
            d["spent_by"] = (form.get("spent_by") or "").strip()
        d["printed_total"] = _num(form.get("printed_total"), None) if form.get("printed_total") not in (None, "") else None
        d["checked_warnings"] = form.get("checked_warnings") == "1"
        # the warnings you saw when you ticked the box; a duplicate found later still stops posting
        d["acked"] = [c["text"] for c in store.jload(doc["checks"], []) if c["level"] == "warning"] if d["checked_warnings"] else []
        desc, qty, price, acc, tax, eng = (form.getlist(k) for k in ("l_description", "l_quantity", "l_unit_price", "l_account_id", "l_tax_id", "l_english"))
        old = d.get("lines", [])
        lines = []
        for i in range(len(desc)):
            e = eng[i].strip() if i < len(eng) else ""
            if not desc[i].strip() and not e and not price[i].strip():
                continue
            prev = old[i] if i < len(old) else {}
            new_price = _num(price[i])
            lines.append({
                "description": desc[i].strip(), "english": e, "quantity": _num(qty[i], 1), "unit_price": new_price,
                "account_id": int(acc[i]) if acc[i].isdigit() else None,
                "tax_id": int(tax[i]) if tax[i].isdigit() else None,
                "why": prev.get("why", ""),
                "printed_price": prev.get("printed_price"),
                "converted_from_inclusive": prev.get("converted_from_inclusive") and prev.get("unit_price") == new_price,
                "learned": prev.get("learned", "") if prev.get("description", "").strip() == desc[i].strip() else "",
                "analytic_distribution": prev.get("analytic_distribution") if prev.get("account_id") == (int(acc[i]) if acc[i].isdigit() else None) else None,
                "analytic_label": prev.get("analytic_label") if prev.get("account_id") == (int(acc[i]) if acc[i].isdigit() else None) else "",
            })
        for l, p in zip(lines, old):
            if l["description"] and l["english"] and l["english"] != (p.get("english") or ""):
                jpbank.remember(l["description"], l["english"])  # your English is used next time
        d["lines"] = lines
        if d["partner_id"] and d.get("partner_printed_name"):  # this printed name means this contact from now on
            pname = ref_data()["partner_by_id"].get(d["partner_id"], {}).get("name", "")
            bank.remember_alias(d["partner_printed_name"], d["partner_id"], pname)
        store.ex("UPDATE documents SET data=?, updated_at=? WHERE id=?", (store.jdump(d), store.now(), doc_id))
    try:
        if act == "save":
            bills.recheck(doc_id)
            flash(request, "Saved and checked again.")
        elif act == "draft":
            bills.create_draft(doc_id)
            flash(request, "Created as a draft in Odoo. Check it, then press Post.")
        elif act == "update_draft":
            bills.update_draft(doc_id)
            flash(request, "The draft in Odoo was updated.")
        elif act == "post":
            if doc["odoo_id"]:
                if doc["status"] == "draft":
                    bills.update_draft(doc_id)
            else:
                bills.create_draft(doc_id)
            bills.post(doc_id)
            paid = ""
            try:
                paid = bank.auto_pay_receipt(doc_id)
            except Exception as e:
                paid = f" It could not be paid by itself: {e}"
            flash(request, "Posted in Odoo." + paid, "ok" if not paid or paid.startswith(" Paid") else "warn")
            if paid:
                return RedirectResponse(f"/documents/{doc_id}", 303)
            try:
                if bank.lines_for_document(store.q1("SELECT odoo_id FROM documents WHERE id=?", (doc_id,))["odoo_id"])["candidates"]:
                    flash(request, "Posted in Odoo. A bank or cash line that looks like its payment is shown below: press “Pay with this line” to match it.")
                    return RedirectResponse(f"/documents/{doc_id}", 303)
            except Exception:
                pass
            nxt = store.q1("SELECT id FROM documents WHERE status IN ('needs_review','ready','draft') AND id!=? ORDER BY id LIMIT 1", (doc_id,))
            if nxt and form.get("go_next") == "1":
                return RedirectResponse(f"/documents/{nxt['id']}", 303)
        elif act == "new_partner":
            pid, name = bills.create_partner(doc_id, (form.get("new_partner_name") or "").strip())
            flash(request, f"Contact “{name}” created in Odoo and picked for this bill.")
        elif act == "skip":
            store.ex("UPDATE documents SET status='skipped' WHERE id=?", (doc_id,))
            flash(request, "Marked as skipped. Nothing was sent to Odoo.")
        elif act == "unskip":
            store.ex("UPDATE documents SET status='needs_review' WHERE id=?", (doc_id,))
            bills.recheck(doc_id)
        elif act == "reread":
            if doc["odoo_id"]:
                raise ValueError("This document is already in Odoo; change it there.")
            if store.q1("SELECT 1 FROM documents WHERE file_id=? AND odoo_id IS NOT NULL", (doc["file_id"],)):
                # other receipts from the same file are already in Odoo: re-reading the whole file would add them again
                raise ValueError("Other entries from the same file are already in Odoo, so the whole file was not read again. "
                                 "Tick this one on Bills & invoices and use “Read ticked again” instead.")
            store.ex("DELETE FROM documents WHERE file_id=?", (doc["file_id"],))
            store.ex("UPDATE files SET status='queued' WHERE id=?", (doc["file_id"],))
            jobs.put(doc["file_id"])
            flash(request, "Reading the file again. It will show up in the list shortly.")
            return RedirectResponse("/documents", 303)
    except Exception as e:
        store.ex("UPDATE documents SET error=? WHERE id=?", (str(e), doc_id))
        flash(request, str(e), "error")
    return RedirectResponse(f"/documents/{doc_id}", 303)


@app.post("/documents/{doc_id}/pay")
async def document_pay(request: Request, doc_id: int):
    form = await request.form(max_fields=50000, max_files=300)
    line_id = form.get("line_id") or ""
    try:
        if form.get("record_journal"):
            r = bank.record_payment(doc_id, int(form.get("record_journal")), (form.get("record_date") or "").strip() or None,
                                    force=form.get("force") == "1")
            flash(request, f"Payment {r['payment']['name']} recorded in {r['payment']['journal_id'][1]} on {r['payment']['date']}. "
                  "It is matched when that bank statement or cash book line comes in (the Match page offers it).")
            return RedirectResponse(f"/documents/{doc_id}", 303)
        else:
            if not line_id.isdigit():
                raise ValueError("Pick a bank or cash line.")
            r = bank.pay_document(doc_id, int(line_id))
        c = r["line"]
        if r.get("created"):
            flash(request, f"Step 1 done: payment {r['created']['name']} created in {c['journal_id'][1]} on {c['date']}. "
                  f"Nothing is matched yet: press “Match with this line” to match it with “{c['payment_ref'] or ''}”.")
            return RedirectResponse(f"/documents/{doc_id}", 303)
        flash(request, f"Paid from {c['journal_id'][1]}: matched with “{c['payment_ref'] or ''}” of {c['date']}."
              + (f" Difference {yen(abs(r['difference']))} booked to the bank fee account." if abs(r["difference"]) >= 0.5 else ""))
    except Exception as e:
        flash(request, str(e), "error")
    return RedirectResponse(f"/documents/{doc_id}", 303)


@app.post("/documents-bulk")
async def documents_bulk(request: Request):
    form = await request.form(max_fields=50000, max_files=300)
    ids = [int(i) for i in form.getlist("ids") if i.isdigit()]
    act = form.get("action")
    done, failed, paid_n = 0, [], 0
    if act == "reread":
        n = reread.start(ids)
        flash(request, f"Reading {n} document(s) again. Nothing is changed until you look at the changes and apply them.")
        return RedirectResponse("/rereads", 303)
    if (act or "").startswith("add_vendor_"):
        ids, act = [int(act[11:])], "add_vendor"
    if act == "finish":
        if not ids:
            flash(request, "Tick the documents to finish first.", "warn")
            return RedirectResponse(form.get("back") or "/documents", 303)
        return RedirectResponse("/finish?ids=" + ",".join(map(str, ids)), 303)
    acc_id = int(form.get("bulk_account")) if (form.get("bulk_account") or "").isdigit() else None
    if act == "set_account" and not acc_id:
        flash(request, "Pick the account first.", "warn")
        return RedirectResponse(form.get("back") or "/documents", 303)
    added, named = 0, set()
    dup_left: list[str] = []
    for i in ids:
        try:
            doc = store.q1("SELECT * FROM documents WHERE id=?", (i,))
            if act == "draft" and not doc["odoo_id"]:
                bills.create_draft(i)
            elif act == "post":
                if not doc["odoo_id"]:
                    bills.create_draft(i)
                bills.post(i)
                try:
                    if bank.auto_pay_receipt(i).startswith(" Paid"):
                        paid_n += 1
                except Exception as e:
                    failed.append(f"#{i} posted but not paid: {e}")
            elif act in ("as_receipt", "as_bill"):
                bills.set_type(i, "in_receipt" if act == "as_receipt" else "in_invoice")
            elif act == "recheck":
                bills.recheck(i)
            elif act == "ack":
                if bills.ack_warnings(i):
                    dup_left.append(f"#{i}")
            elif act == "set_account":
                if doc["odoo_id"] and doc["status"] == "posted":
                    raise ValueError("already posted; change it in Odoo")
                d = store.jload(doc["data"], {})
                for l in d.get("lines") or []:
                    l["account_id"] = acc_id
                store.ex("UPDATE documents SET data=? WHERE id=?", (store.jdump(d), i))
                if doc["odoo_id"]:
                    bills.update_draft(i)
                else:
                    bills.recheck(i)
            elif act == "skip":
                if doc["odoo_id"]:
                    raise ValueError("already in Odoo")
                store.ex("UPDATE documents SET status='skipped' WHERE id=?", (i,))
            elif act == "unskip":
                if doc["status"] == "skipped":
                    store.ex("UPDATE documents SET status='needs_review' WHERE id=?", (i,))
                    bills.recheck(i)
            elif act == "add_vendor":
                if not bills.no_vendor(doc, store.jload(doc["data"])):
                    continue        # already got its vendor (e.g. same name added just before)
                name, n = bills.add_vendor(i, (form.get(f"vn_{i}") or "").strip())
                named.add(name)
                added += n
                continue
            done += 1
        except Exception as e:
            failed.append(f"#{i}: {e}")
    if act == "add_vendor":
        flash(request, (f"{len(named)} vendor(s) added to Odoo and picked on {added} bill(s): {', '.join(sorted(named))}" if named else "No bill needed a new vendor.")
              + (" Not done: " + " | ".join(failed) if failed else ""), "warn" if failed else "ok")
        return RedirectResponse(form.get("back") or "/documents", 303)
    if dup_left:
        failed.append(f"{len(dup_left)} may be duplicates ({', '.join(dup_left[:10])}): open each one and tick its warnings box there")
    flash(request, f"{done} done." + (f" {paid_n} receipt(s) paid from their bank/cash line." if paid_n else "")
          + (" Not done: " + " | ".join(failed) if failed else ""), "warn" if failed else "ok")
    return RedirectResponse(form.get("back") or "/documents", 303)


# -- bank statements -----------------------------------------------------------
# -- Odoo statement chain -----------------------------------------------------------
@app.get("/statements/chain", response_class=HTMLResponse)
def chain_page(request: Request):
    journals, error = [], None
    try:
        for j in ref_data()["bank_journals"]:
            journals.append({"id": j["id"], "name": j["name"], "gaps": bank.chain_gaps(j["id"])})
    except Exception as e:
        error = str(e)
    return render(request, "chain.html", journals=journals, error=error)


@app.post("/statements/chain")
async def chain_fill(request: Request):
    form = await request.form()
    try:
        jid = int(form.get("journal_id"))
        name = next((j["name"] for j in ref_data()["bank_journals"] if j["id"] == jid), "Statement")
        keys = [form.get("key")] if form.get("key") else [str(g["key"]) for g in bank.chain_gaps(jid) if g["joins"]]
        total = {"made": 0, "lines": 0}
        for k in keys:
            r = bank.fill_gap(jid, k, name)
            total["made"] += r["made"]
            total["lines"] += r["lines"]
        msg = f"{name}: {total['lines']} older line(s) grouped into {total['made']} daily statement(s). Nothing else was changed."
        sid = form.get("sid")
        if sid and sid.isdigit():  # came from a statement page: refresh its daily statements and go back there
            r = bank.regroup_daily(int(sid))
            msg += " All statements are valid now." if not r.get("invalid") else bank.daily_text(r)
            flash(request, msg, "ok" if not r.get("invalid") else "warn")
            return RedirectResponse(f"/statements/{sid}", 303)
        flash(request, msg)
    except Exception as e:
        flash(request, str(e), "error")
        if (form.get("sid") or "").isdigit():
            return RedirectResponse(f"/statements/{form.get('sid')}", 303)
    return RedirectResponse("/statements/chain", 303)


@app.get("/statements", response_class=HTMLResponse)
def statements(request: Request):
    rows = store.q("SELECT s.*, f.filename FROM statements s JOIN files f ON f.id=s.file_id ORDER BY s.id DESC")
    for r in rows:
        r["d"] = store.jload(r["data"], {})
        r["errors"] = sum(1 for c in store.jload(r["checks"], []) if c["level"] == "error")
    return render(request, "statements.html", rows=rows)


@app.get("/statements/{sid}", response_class=HTMLResponse)
def statement(request: Request, sid: int):
    st = store.q1("SELECT * FROM statements WHERE id=?", (sid,))
    if not st:
        return RedirectResponse("/statements", 303)
    f = store.q1("SELECT * FROM files WHERE id=?", (st["file_id"],))
    try:
        rd = ref_data()
    except Exception as e:
        flash(request, f"Cannot load journals from Odoo: {e}", "error")
        return RedirectResponse("/settings", 303)
    d = store.jload(st["data"], {})
    if st["journal_id"] and st["status"] != "imported" and d.get("auto_done") != st["journal_id"]:
        try:  # first time this statement meets this journal: leave out what Odoo already has
            bank.auto_leave_out(d, st["journal_id"])
            store.ex("UPDATE statements SET data=? WHERE id=?", (store.jdump(d), sid))
            bank.recheck(sid)
            st = store.q1("SELECT * FROM statements WHERE id=?", (sid,))
            d = store.jload(st["data"], {})
        except Exception as e:
            flash(request, f"Could not compare with Odoo: {e}", "warn")
    end = d.get("odoo_end")
    stats = {"odoo": 0, "new": 0, "check": 0, "nodate": 0, "head": 0, "covered": 0, "send": 0}
    for l in d.get("lines", []):
        l["status"] = bank.line_status(l, end)
        stats[l["status"]] += 1
        if l.get("include", True) and l.get("amount"):
            stats["send"] += 1
    run = d.get("opening_balance")
    for l in d.get("lines", []):
        if run is not None:
            run = round(run + (l.get("amount") or 0), 2)
        l["running"] = run
        l["bad"] = l.get("balance") is not None and run is not None and abs(run - l["balance"]) >= 0.5
    chain_gap = None
    dy = d.get("daily") or {}
    g = dy.get("gap") or ({"statement": dy["invalid"][0]} if dy.get("invalid") else None)
    if g and st["journal_id"]:
        try:  # the older lines Odoo has with no statement just before this file's first day
            gaps = bank.chain_gaps(st["journal_id"])
            chain_gap = next((x for x in gaps if g.get("statement_id") and str(x["key"]) == str(g["statement_id"])), None) \
                or next((x for x in gaps if x["next"] and x["next"] == g.get("statement")), None)  # results saved before ids were kept
        except Exception:
            chain_gap = None
    return render(request, "statement.html", st=st, d=d, f=f, rd=rd, checks=store.jload(st["checks"], []), sheets=bank.sheets(d),
                  stats=stats, chain_gap=chain_gap)


@app.post("/statements/{sid}")
async def statement_action(request: Request, sid: int):
    form = await request.form(max_fields=50000, max_files=300)
    act = form.get("action", "save")
    st = store.q1("SELECT * FROM statements WHERE id=?", (sid,))
    if not st:
        return RedirectResponse("/statements", 303)
    try:
        if st["status"] != "imported" and act in ("save", "import", "cutoff"):
            d = store.jload(st["data"], {})
            d["opening_balance"] = _num(form.get("opening_balance"), None) if form.get("opening_balance") else None
            d["closing_balance"] = _num(form.get("closing_balance"), None) if form.get("closing_balance") else None
            dates, descs, amts, bals, seqs, shts, engs = (form.getlist(k) for k in ("l_date", "l_description", "l_amount", "l_balance", "l_seq", "l_sheet", "l_english"))
            inc = set(form.getlist("l_include"))
            prev = {l.get("seq", i): l for i, l in enumerate(d.get("lines", []))}
            new_lines = []
            for i in range(len(dates)):
                seq = int(seqs[i]) if i < len(seqs) and seqs[i].isdigit() else i
                old_l = prev.get(seq, {})
                inc_now = str(i) in inc
                nl = {"date": dates[i].strip(), "description": descs[i].strip(), "amount": _num(amts[i]),
                      "balance": _num(bals[i], None) if bals[i].strip() else None, "include": inc_now,
                      "seq": seq, "sheet": shts[i] if i < len(shts) else "",
                      "english": engs[i].strip() if i < len(engs) else old_l.get("english", "")}
                if nl["english"] and nl["english"] != (old_l.get("english") or ""):
                    jpbank.remember(nl["description"], nl["english"])  # your wording is used next time
                for k in ("in_odoo", "odoo_date", "date_from_odoo", "user_set", "covered"):
                    if k in old_l:
                        nl[k] = old_l[k]
                if inc_now != old_l.get("include", True):
                    nl["user_set"] = True
                if nl["amount"] != old_l.get("amount") or nl["date"] != old_l.get("date"):
                    nl["in_odoo"] = False  # edited: no longer the line that was found in Odoo
                new_lines.append(nl)
            d["lines"] = new_lines
            if form.get("sheets_shown"):
                if bank.set_sheets(d, set(form.getlist("sheet_on"))):
                    flash(request, "Tabs changed. The opening and closing balances now follow the tabs you chose; check them.")
            d["checked_warnings"] = form.get("checked_warnings") == "1"
            jid = form.get("journal_id")
            if (int(jid) if jid and jid.isdigit() else None) != st["journal_id"]:
                d.pop("auto_done", None)  # new journal: compare with Odoo again
            store.ex("UPDATE statements SET data=?, journal_id=? WHERE id=?",
                     (store.jdump(d), int(jid) if jid and jid.isdigit() else None, sid))
            bank.recheck(sid)
        if act == "cutoff":
            n = bank.leave_out_covered(sid)
            flash(request, f"Checked again: {n} line(s) are already in Odoo and are left out." if n else "Checked again: none of these lines are in Odoo yet.")
            return RedirectResponse(f"/statements/{sid}", 303)
        if act == "import":
            r = bank.import_to_odoo(sid)
            flash(request, f"{r['imported']} line(s) added to Odoo; {r['skipped']} already there were skipped." + bank.daily_text(r.get("daily"))
                  + " Now match them.", "warn" if (r.get("daily") or {}).get("gap") or (r.get("daily") or {}).get("error") else "ok")
            return RedirectResponse(f"/match?journal_id={store.q1('SELECT journal_id FROM statements WHERE id=?', (sid,))['journal_id']}", 303)
        if act == "regroup":
            r = bank.regroup_daily(sid)
            flash(request, "Odoo statements regrouped by day." + bank.daily_text(r), "warn" if r.get("gap") else "ok")
            return RedirectResponse(f"/statements/{sid}", 303)
        if act == "save" and "flash" not in request.session:
            flash(request, "Saved and checked again.")
        if act == "reread":
            store.ex("DELETE FROM statements WHERE id=?", (sid,))
            store.ex("UPDATE files SET status='queued' WHERE id=?", (st["file_id"],))
            jobs.put(st["file_id"])
            flash(request, "Reading the statement again.")
            return RedirectResponse("/statements", 303)
    except Exception as e:
        flash(request, str(e), "error")
    return RedirectResponse(f"/statements/{sid}", 303)


# -- matching --------------------------------------------------------------------
@app.get("/match", response_class=HTMLResponse)
def match(request: Request, journal_id: int = 0):
    try:
        rd = ref_data()
    except Exception as e:
        flash(request, f"Cannot reach Odoo: {e}", "error")
        return RedirectResponse("/settings", 303)
    journals = rd["bank_journals"]
    if not journal_id and journals:
        journal_id = journals[0]["id"]
    results, error = [], None
    if request.query_params.get("refresh"):
        bank.clear_short()          # entries made in Odoo itself in the last 90 seconds
    if journal_id:
        try:
            results = bank.suggest(journal_id)
        except Exception as e:
            error = str(e)
    xacc = None
    try:
        xacc = bank.transfer_account()
    except Exception:
        pass
    jtype = next((j.get("type") for j in journals if j["id"] == journal_id), "")
    for r in results:
        if not r["suggestion"] and not r.get("transfer") and xacc and bank.looks_like_transfer(r["line"]["payment_ref"] or ""):
            r["xfer_hint"] = True  # looks like a transfer, other side not in Odoo yet
        if not r["suggestion"]:
            lr = r.get("learned") or {}
            if lr.get("account_id") and not bank.bookable(lr["account_id"], r["line"]["payment_ref"] or "", rd):
                lr = r["learned"] = {k: v for k, v in lr.items() if k not in ("account_id", "account")}
            text = r["line"]["payment_ref"] or ""
            mine = bank.account_guess(text, rd)
            r["acc_guess"] = mine or lr.get("account_id")
            # tick it for you only for your own earlier choice or 3+ consistent earlier lines in Odoo, and never on
            # the cash book, on trip/container lines, or for a bank-fee guess that is not small
            fee_acc_ = rd["acc_by_code"].get(store.get_setting("fee_account_code", "620000"))
            trip = bool(bank.containers(text)) or bool(bank.TRIP_WORDS.search(bank.norm(text)))
            r["acc_tick"] = (bool(mine) or (bool(lr.get("account_id")) and lr.get("examples", 0) >= 3)) \
                and jtype != "cash" and not trip \
                and not (fee_acc_ and r["acc_guess"] == fee_acc_["id"] and abs(r["line"]["amount"]) > bank.BANK_FEE_TICK_MAX)
            if r.get("xfer_hint") and not r["acc_guess"]:
                r["acc_guess"] = xacc["id"]
    try:
        docsug = reconcile.doc_suggestions([r["line"] for r in results if not r["suggestion"] and not r.get("transfer")])
    except Exception:
        docsug = {}
    for r in results:
        r["doc_sug"] = docsug.get(r["line"]["id"])
    # filters: text/amount, dates, what is shown
    qp = request.query_params
    filt = {k: (qp.get(k) or "").strip() for k in ("q", "date_from", "date_to", "show")}
    total_n = len(results)
    if filt["q"]:
        words = filt["q"].lower().replace(",", "").split()
        results = [r for r in results if all(w.replace("¥", "") in (f"{r['line']['payment_ref'] or ''} {r.get('partner_hint') or ''} "
                                                                    f"{abs(r['line']['amount']):.0f}").lower() for w in words)]
    if filt["date_from"]:
        results = [r for r in results if r["line"]["date"] >= filt["date_from"]]
    if filt["date_to"]:
        results = [r for r in results if r["line"]["date"] <= filt["date_to"]]
    has = lambda r: bool(r["suggestion"] or r.get("transfer") or r.get("doc_sug"))
    if filt["show"] == "found":
        results = [r for r in results if has(r)]
    elif filt["show"] == "none":
        results = [r for r in results if not has(r)]
    fee_code = store.get_setting("fee_account_code", "620000")
    fee_acc = rd["acc_by_code"].get(fee_code)
    return render(request, "match.html", filt=filt, total_n=total_n, journals=journals, journal_id=journal_id, results=results, error=error,
                  fee_acc=fee_acc, odoo_url=store.get_setting("odoo_url").rstrip("/"),
                  accounts=[a for a in rd["accounts"] if a["account_type"] not in bank.BLOCKED_TYPES and a["id"] not in bank.blocked_ids(rd)
                            and (not a.get("reconcile") or (xacc and a["id"] == xacc["id"]))],
                  n_sug=sum(1 for r in results if r["suggestion"] or r.get("transfer")), n_open=len(results), xacc=xacc)


@app.get("/match/find")
def match_find(line_id: int, q: str = ""):
    try:
        return reconcile.find(line_id, q)
    except Exception as e:
        return {"error": str(e), "candidates": []}


@app.post("/match/ack")
async def match_ack(request: Request):
    """From the Find list: confirm a held-back document's warnings (same as its page's box). Duplicates and red items
    still need its page."""
    form = await request.form()
    did = int(form.get("doc") or 0)
    try:
        dup = bills.ack_warnings(did)
        doc = store.q1("SELECT status FROM documents WHERE id=?", (did,))
        return {"ok": doc["status"] != "needs_review" and not dup, "status": doc["status"]}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@app.post("/match")
async def match_do(request: Request):
    """Two steps, each asked: action=pay creates the payments for the ticked lines (nothing matched);
    action=match matches lines whose payments exist (and books lines to accounts / transfers)."""
    form = await request.form(max_fields=50000, max_files=300)
    journal_id = form.get("journal_id")
    act = form.get("action") or "match"
    rd = ref_data()
    fee_acc = rd["acc_by_code"].get(store.get_setting("fee_account_code", "620000"))
    done, failed, waiting = 0, [], 0
    made: list[str] = []
    one_go = act == "reconcile"      # everything for the ticked line in one press: payment and match, or post+pay+match
    for key in dict.fromkeys(form.getlist("pick")):
        line_id = int(key)
        text = form.get(f"text_{line_id}") or str(line_id)
        items = [int(x) for x in (form.get(f"items_{line_id}") or "").split(",") if x.isdigit()]
        kind = form.get(f"kind_{line_id}") or ""
        acc = form.get(f"acc_{line_id}") or ""
        xfer = form.get(f"xfer_{line_id}") or ""
        try:
            if act == "pay":
                if kind != "pay" or not items:
                    continue            # nothing to pay on this line (already a payment, a transfer or an account)
                parts = {}
                for p in (form.get(f"parts_{line_id}") or "").split(","):
                    k, _, v = p.partition(":")
                    if k.isdigit() and v:
                        parts[int(k)] = float(v)
                rest = form.get(f"rest_{line_id}") or ""
                racc = form.get(f"rest_acc_{line_id}") or ""
                made += bank.create_payments_for_line(line_id, items, parts, float(rest) if rest else 0,
                                                      int(racc) if racc.isdigit() else None)
                done += 1
                continue
            if kind == "mix":
                # picked in 🔍 Find: any mix of Odoo bills/invoices, payments and uploaded documents
                docs = [int(x) for x in (form.get(f"docs_{line_id}") or "").split(",") if x.isdigit()]
                if act == "pay":
                    waiting += 1
                    continue
                reconcile.reconcile_mix(line_id, items, docs, fee_acc["id"] if fee_acc else None)
                done += 1
                continue
            if kind == "doc":
                # uploaded documents not posted yet: create, post, pay from this line and match
                docs = [int(x) for x in (form.get(f"docs_{line_id}") or "").split(",") if x.isdigit()]
                if not docs:
                    continue
                if act == "pay":
                    waiting += 1
                    continue
                res = finish.run({d: line_id for d in docs})
                bad = [r for r in res if "stopped" in r or "not paid" in r]
                if bad:
                    raise ValueError(" | ".join(bad))
                done += 1
                continue
            if kind == "pay" and one_go:
                parts = {}
                for p_ in (form.get(f"parts_{line_id}") or "").split(","):
                    k, _, v = p_.partition(":")
                    if k.isdigit() and v:
                        parts[int(k)] = float(v)
                rest = form.get(f"rest_{line_id}") or ""
                racc = form.get(f"rest_acc_{line_id}") or ""
                made += bank.create_payments_for_line(line_id, items, parts, float(rest) if rest else 0,
                                                      int(racc) if racc.isdigit() else None)
                kind = "pending"
            # step 2 and everything that needs no payment
            if kind == "pay":
                waiting += 1
                continue
            if kind == "pending":
                bank.match_pending(line_id, fee_acc["id"] if fee_acc else None)
            elif xfer and not items and not acc.isdigit():
                bank.reconcile_transfer(line_id, xfer)
            elif not items:
                if not acc.isdigit():
                    continue
                bank.book_to_account(line_id, int(acc))
            else:
                bank.reconcile(line_id, items, fee_acc["id"] if fee_acc else None)   # existing payments in Odoo
                pid, pname = form.get(f"pid_{line_id}"), form.get(f"pname_{line_id}")
                if text and pid and pid.isdigit():
                    bank.remember_alias(text, int(pid), pname or "")
            done += 1
        except Exception as e:
            failed.append(f"{text}: {e}")
    if act == "pay":
        msg = (f"Step 1 done: {len(made)} payment(s) created for {done} line(s) ({', '.join(made[:8])}{'…' if len(made) > 8 else ''}). "
               "Nothing is matched yet: check them, tick the lines again and press “2. Match ticked lines”.") if done else "No ticked line needed a payment."
    elif one_go:
        msg = f"{done} line(s) reconciled in Odoo" + (f" ({len(made)} payment(s) made: {', '.join(made[:8])}{'…' if len(made) > 8 else ''})" if made else "") + "."
    else:
        msg = f"{done} line(s) matched in Odoo." + (f" {waiting} line(s) need their payment first (step 1)." if waiting else "")
    flash(request, msg + (" Not done: " + " | ".join(failed) if failed else ""), "warn" if failed or waiting else "ok")
    return RedirectResponse(f"/match?journal_id={journal_id}", 303)


# -- missing-bill chaser ------------------------------------------------------------
def _chaser_args(request: Request):
    q = request.query_params
    jid = q.get("journal_id")
    return q.get("date_from") or None, q.get("date_to") or None, int(jid) if jid and jid.isdigit() else None, q.get("show") or "open"


@app.get("/chaser", response_class=HTMLResponse)
def chaser_page(request: Request):
    df, dt, jid, show = _chaser_args(request)
    rows, error = [], None
    try:
        rows = chaser.missing(df, dt, jid)
    except Exception as e:
        error = str(e)
    if show == "open":
        rows_shown = [r for r in rows if not r["asked"]]
    elif show == "asked":
        rows_shown = [r for r in rows if r["asked"]]
    else:
        rows_shown = rows
    try:
        journals = ref_data()["bank_journals"]
    except Exception:
        journals = []
    today = time.strftime("%Y-%m-%d")
    return render(request, "chaser.html", rows=rows_shown, n_all=len(rows), n_asked=sum(1 for r in rows if r["asked"]),
                  total=sum(r["amount"] for r in rows_shown), journals=journals, jid=jid, show=show, error=error,
                  date_from=df or "", date_to=dt or "", today=today, odoo_url=store.get_setting("odoo_url", ""))


@app.post("/chaser")
async def chaser_save(request: Request):
    form = await request.form(max_fields=50000, max_files=300)
    ids = [int(x) for x in form.getlist("pick") if x.isdigit()]
    notes = {int(k[5:]): (v or "").strip() for k, v in form.items() if k.startswith("note_") and k[5:].isdigit()}
    act = form.get("action")
    if act in ("asked", "unasked"):
        if not ids:
            flash(request, "Tick at least one payment first.", "warn")
        else:
            chaser.mark(ids, notes, act == "asked")
            flash(request, f"{len(ids)} payment(s) marked as {'asked' if act == 'asked' else 'not asked yet'}.")
    chaser.save_notes({k: v for k, v in notes.items() if k not in ids or act == "save"})
    return RedirectResponse("/chaser?" + (form.get("qs") or ""), 303)


@app.get("/repair", response_class=HTMLResponse)
def repair_page(request: Request):
    rows, error, accounts = [], None, []
    try:
        rd = ref_data()
        rows = repair.wrong_lines()
        accounts = [a for a in rd["accounts"] if a["account_type"] not in bank.BLOCKED_TYPES and not a.get("reconcile")
                    and a["id"] not in bank.blocked_ids(rd)]
    except Exception as e:
        error = str(e)
    return render(request, "repair.html", rows=rows, error=error, accounts=accounts,
                  odoo_url=store.get_setting("odoo_url", "").rstrip("/"))


@app.post("/repair")
async def repair_do(request: Request):
    form = await request.form(max_fields=50000)
    done, failed = 0, []
    for key in form.getlist("pick"):
        if not key.isdigit():
            continue
        lid = int(key)
        acc, aml = form.get(f"acc_{lid}") or "", form.get(f"aml_{lid}") or ""
        try:
            if not acc.isdigit():
                raise ValueError("pick the right account first")
            repair.fix(lid, int(aml), int(acc))
            done += 1
        except Exception as e:
            failed.append(f"{form.get(f'text_{lid}') or lid}: {e}")
    flash(request, f"{done} line(s) corrected in Odoo." + (" Not done: " + " | ".join(failed) if failed else ""),
          "warn" if failed else "ok")
    return RedirectResponse("/repair", 303)


@app.get("/rereads", response_class=HTMLResponse)
def rereads_page(request: Request):
    rows = reread.listing()
    return render(request, "rereads.html", rows=rows, busy=any(r["status"] == "reading" for r in rows))


@app.post("/rereads")
async def rereads_do(request: Request):
    form = await request.form(max_fields=50000)
    ids = [int(x) for x in form.getlist("pick") if x.isdigit()]
    act = form.get("action")
    done, failed = [], []
    for i in ids:
        try:
            if act == "apply":
                done.append(f"#{i} {reread.apply(i)}")
            elif act == "drop":
                reread.drop(i)
                done.append(f"#{i} kept as it was")
        except Exception as e:
            failed.append(f"#{i}: {e}")
    clear_cache()
    flash(request, ("; ".join(done) or ("" if failed else "Nothing ticked.")) + (". Not done: " + " | ".join(failed) if failed else ""),
          "warn" if failed else "ok")
    return RedirectResponse("/rereads", 303)


@app.get("/contacts", response_class=HTMLResponse)
def contacts_page(request: Request):
    from .core import odoo
    rows, error = [], None
    try:
        rows = contacts.japanese_contacts(odoo())
    except Exception as e:
        error = str(e)
    return render(request, "contacts.html", rows=rows, error=error, done=contacts.renamed(),
                  n_missing=sum(1 for r in rows if not r["english"]), has_key=bool(store.get_setting("openai_api_key")),
                  odoo_url=store.get_setting("odoo_url", ""))


@app.post("/contacts")
async def contacts_save(request: Request):
    from .core import odoo
    form = await request.form(max_fields=50000)
    ids = [int(x) for x in form.getlist("pick") if x.isdigit()]
    names = {int(k[3:]): (v or "").strip() for k, v in form.items() if k.startswith("en_") and k[3:].isdigit()}
    olds = {int(k[4:]): v for k, v in form.items() if k.startswith("old_") and k[4:].isdigit()}
    act = form.get("action")
    try:
        if act == "translate":
            rows = contacts.japanese_contacts(odoo())
            got = contacts.translate_names([r["name"] for r in rows if not r["english"]])
            flash(request, f"English suggested for {len(got)} contact(s). Check them before renaming anything in Odoo.")
        elif act == "undo":
            old = contacts.undo(odoo(), int(form.get("rename_id") or 0))
            clear_cache()
            flash(request, f"Name put back to {old}.")
        else:
            for pid, eng in names.items():      # remember every English name typed, renamed or not
                if eng and olds.get(pid) and eng != contacts.english(olds[pid]):
                    contacts.remember(olds[pid], eng, "you")
            if act == "rename":
                if not ids:
                    flash(request, "Tick at least one contact first.", "warn")
                else:
                    n, problems = contacts.rename(odoo(), {i: names.get(i, "") for i in ids})
                    clear_cache()
                    flash(request, f"{n} contact(s) renamed to English in Odoo. The Japanese name is in each contact's notes."
                          + (" " + " ".join(problems) if problems else ""), "warn" if problems else "ok")
            else:
                flash(request, "English names saved. The dashboard shows them now; Odoo is unchanged.")
    except Exception as e:
        flash(request, f"Could not finish: {e}", "error")
    return RedirectResponse("/contacts", 303)


@app.get("/chaser/excel")
def chaser_xlsx(request: Request):
    df, dt, jid, show = _chaser_args(request)
    rows = chaser.missing(df, dt, jid)
    if show == "open":
        rows = [r for r in rows if not r["asked"]]
    elif show == "asked":
        rows = [r for r in rows if r["asked"]]
    d_to = dt or time.strftime("%Y-%m-%d")
    d_from = df or (rows[0]["date"] if rows else d_to)
    data = chaser.to_xlsx(rows, d_from, d_to)
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="Bills_needed_{d_to}.xlsx"'})


# -- manual ledgers ---------------------------------------------------------------
@app.get("/ledgers", response_class=HTMLResponse)
def ledgers_list(request: Request):
    rows = store.q("SELECT l.*, f.filename FROM ledgers l JOIN files f ON f.id=l.file_id ORDER BY l.id DESC")
    try:
        rd = ref_data()
    except Exception:
        rd = None
    for r in rows:
        r["d"] = store.jload(r["data"], {})
        r["partner"] = (rd["partner_by_id"].get(r["d"].get("partner_id"), {}).get("name") if rd else None)
    return render(request, "ledgers.html", rows=rows)


def _ledger(lid):
    row = store.q1("SELECT * FROM ledgers WHERE id=?", (lid,))
    return row, (store.jload(row["data"], {}) if row else None)


@app.get("/ledgers/{lid}", response_class=HTMLResponse)
def ledger_page(request: Request, lid: int):
    row, lg = _ledger(lid)
    if not row:
        return RedirectResponse("/ledgers", 303)
    try:
        rd = ref_data()
    except Exception as e:
        flash(request, f"Cannot reach Odoo: {e}", "error")
        return RedirectResponse("/settings", 303)
    res, error = None, None
    if lg.get("partner_id"):
        try:
            res = ledgers.compare(lg)
        except Exception as e:
            error = str(e)
    f = store.q1("SELECT * FROM files WHERE id=?", (row["file_id"],))
    return render(request, "ledger.html", row=row, lg=lg, rd=rd, res=res, error=error, f=f,
                  own=ledgers.own_checks(lg), fit=ledgers.contact_fit(lg, rd) if rd else None, odoo_url=store.get_setting("odoo_url").rstrip("/"))


@app.post("/ledgers/{lid}")
async def ledger_save(request: Request, lid: int):
    form = await request.form(max_fields=50000, max_files=300)
    row, lg = _ledger(lid)
    if not row:
        return RedirectResponse("/ledgers", 303)
    if form.get("action") == "delete":
        store.ex("DELETE FROM ledgers WHERE id=?", (lid,))
        flash(request, "Ledger removed from the dashboard (the file and Odoo are not touched).")
        return RedirectResponse("/ledgers", 303)
    pid = form.get("partner_id") or ""
    lg["partner_id"] = int(pid) if pid.isdigit() else None
    lg["side"] = form.get("side") or lg.get("side") or "customer"
    for k in ("period_start", "period_end"):
        lg[k] = (form.get(k) or "").strip() or None
    for k in ("opening_balance", "closing_balance"):
        lg[k] = _num(form.get(k), None) if (form.get(k) or "").strip() else None
    store.ex("UPDATE ledgers SET data=?, updated_at=? WHERE id=?", (store.jdump(lg), store.now(), lid))
    flash(request, "Saved. The comparison below uses the latest figures from Odoo.")
    return RedirectResponse(f"/ledgers/{lid}", 303)


@app.get("/ledgers/{lid}/excel")
def ledger_xlsx(lid: int):
    row, lg = _ledger(lid)
    if not row or not lg.get("partner_id"):
        return HTMLResponse("Pick the contact first.", 400)
    rd = ref_data()
    name = rd["partner_by_id"].get(lg["partner_id"], {}).get("name", "ledger")
    data = ledgers.to_xlsx(lg, ledgers.compare(lg), name)
    fn = f"Ledger_check_{bills._safe(name)}_{lg.get('period_end') or ''}.xlsx"
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{fn}"'})


# -- settings ---------------------------------------------------------------------
@app.get("/settings", response_class=HTMLResponse)
def settings(request: Request):
    s = {k: store.get_setting(k) for k in ("odoo_url", "odoo_db", "openai_model", "rules", "auto_draft", "auto_post",
                                           "fee_tolerance", "fee_account_code", "transfer_account_code", "statement_text", "bill_text",
                                           "chaser_skip_codes", "mail_enabled", "mail_host", "mail_port", "mail_user", "mail_folder",
                                           "mail_allow", "mail_minutes", "mail_last", "mail_error")}
    s.setdefault("openai_model", ai.DEFAULT_MODEL)
    s["mail_recent"] = store.q("SELECT * FROM mail_seen ORDER BY at DESC LIMIT 8")
    return render(request, "settings.html", s=s, odoo_key=store.masked("odoo_api_key"), ai_key=store.masked("openai_api_key"),
                  mail_key=store.masked("mail_password"),
                  default_model=ai.DEFAULT_MODEL)


@app.post("/settings")
async def settings_save(request: Request):
    form = await request.form(max_fields=50000, max_files=300)
    act = form.get("action", "save")
    if act in ("save", "mail_check"):
        for k in ("odoo_url", "odoo_db", "openai_model", "fee_tolerance", "fee_account_code", "transfer_account_code", "statement_text", "bill_text",
                  "chaser_skip_codes", "mail_host", "mail_port", "mail_user", "mail_folder", "mail_allow", "mail_minutes"):
            store.set_setting(k, (form.get(k) or "").strip())
        store.set_setting("mail_enabled", "1" if form.get("mail_enabled") else "0")
        if (form.get("mail_password") or "").strip():
            store.set_setting("mail_password", form.get("mail_password").strip())
        store.set_setting("rules", (form.get("rules") or "").strip() or DEFAULT_RULES)
        store.set_setting("auto_draft", "1" if form.get("auto_draft") else "0")
        store.set_setting("auto_post", "1" if form.get("auto_post") else "0")
        for k in ("odoo_api_key", "openai_api_key"):
            v = (form.get(k) or "").strip()
            if v:
                store.set_setting(k, v)
        clear_cache()
        learn.clear()
        store.log("settings saved", "keys changed" if form.get("odoo_api_key") or form.get("openai_api_key") else "no key change")
        flash(request, "Settings saved.")
    elif act == "reset_rules":
        store.set_setting("rules", DEFAULT_RULES)
        flash(request, "Accounting rules reset to the defaults.")
    elif act == "test":
        msgs = []
        try:
            clear_cache()
            me = ref_data(force=True)["me"]
            rd = ref_data()
            msgs.append(f"Odoo OK: signed in as {me['user']} ({me['login']}) at {me['company']}, currency {me['currency']}; "
                        f"{len(rd['accounts'])} accounts, {len(rd['partners'])} contacts, "
                        f"{len(rd['bank_journals'])} bank/cash journals.")
            missing = [t for t in ("10% Purchase", "10% Sales") if t not in rd["tax_by_name"]]
            if missing:
                msgs.append("Note: taxes not found in Odoo: " + ", ".join(missing))
        except Exception as e:
            msgs.append(f"Odoo problem: {e}")
        try:
            import httpx
            key = store.get_setting("openai_api_key")
            if not key:
                raise ValueError("no key saved")
            r = httpx.get("https://api.openai.com/v1/models/" + (store.get_setting("openai_model") or ai.DEFAULT_MODEL),
                          headers={"Authorization": f"Bearer {key}"}, timeout=30)
            msgs.append("OpenAI OK: the model is available." if r.status_code == 200 else f"OpenAI problem ({r.status_code}): {r.text[:200]}")
        except Exception as e:
            msgs.append(f"OpenAI problem: {e}")
        flash(request, " ".join(msgs), "error" if "problem" in " ".join(msgs) else "ok")
    elif act == "mail_check":
        try:
            r = mailbox.check(add_file)
            if r.get("busy"):
                flash(request, "The mailbox is being checked right now. Try again in a minute.", "warn")
            else:
                flash(request, f"Mailbox OK: {r['messages']} new mail, {r['files']} file(s) sent for reading."
                      + (" Skipped: " + "; ".join(r["skipped"][:8]) if r["skipped"] else ""), "ok" if not r["skipped"] else "warn")
        except Exception as e:
            flash(request, f"Mailbox problem: {e}", "error")
    return RedirectResponse("/settings", 303)


@app.get("/log", response_class=HTMLResponse)
def log_page(request: Request):
    return render(request, "log.html", rows=store.q("SELECT * FROM log ORDER BY id DESC LIMIT 500"))
