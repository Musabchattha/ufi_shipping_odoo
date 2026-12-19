"""Reads documents with the OpenAI Responses API and returns strict JSON."""
from __future__ import annotations

import base64
import csv
import io
import json
import os

import time

import httpx

OPENAI_URL = os.environ.get("OPENAI_URL", "https://api.openai.com/v1/responses")
DEFAULT_MODEL = "gpt-6.3-astra"


class AIError(Exception):
    pass


def _s(nullable=False):
    return {"type": ["string", "null"]} if nullable else {"type": "string"}


def _n(nullable=False):
    return {"type": ["number", "null"]} if nullable else {"type": "number"}


def _obj(props: dict) -> dict:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


BILL_SCHEMA = _obj({
    "documents": {"type": "array", "items": _obj({
        "doc_type": {"type": "string", "enum": ["in_invoice", "in_refund", "in_receipt", "out_invoice", "out_refund", "not_accounting"]},
        "partner_printed_name": _s(True),
        "partner_english": _s(True),
        "partner_match": _s(True),
        "spent_by": _s(True),
        "ref": _s(True),
        "invoice_date": _s(True),
        "due_date": _s(True),
        "currency": _s(True),
        "lines": {"type": "array", "items": _obj({
            "description": _s(),
            "english": _s(),
            "quantity": _n(),
            "unit_price": _n(),
            "price_includes_tax": {"type": "boolean"},
            "account_code": _s(True),
            "tax_name": _s(True),
            "why": _s(),
        })},
        "printed_subtotal": _n(True),
        "printed_tax": _n(True),
        "printed_total": _n(True),
        "pages": _s(True),
        "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
        "warnings": {"type": "array", "items": _s()},
    })},
})

STATEMENT_SCHEMA = _obj({
    "bank_name": _s(True),
    "account_number": _s(True),
    "currency": _s(True),
    "period_start": _s(True),
    "period_end": _s(True),
    "opening_balance": _n(True),
    "closing_balance": _n(True),
    "lines": {"type": "array", "items": _obj({
        "sheet": _s(True),
        "date": _s(),
        "description": _s(),
        "english": _s(True),
        "amount_in": _n(True),
        "amount_out": _n(True),
        "balance": _n(True),
    })},
    "warnings": {"type": "array", "items": _s()},
})

LEDGER_SCHEMA = _obj({
    "ledgers": {"type": "array", "items": _obj({
        "sheet": _s(True),
        "party_printed_name": _s(True),
        "party_match": _s(True),
        "side": {"type": "string", "enum": ["customer", "vendor"]},
        "period_start": _s(True),
        "period_end": _s(True),
        "opening_balance": _n(True),
        "closing_balance": _n(True),
        "lines": {"type": "array", "items": _obj({
            "date": _s(True),
            "ref": _s(True),
            "description": _s(),
            "charge": _n(True),
            "payment": _n(True),
            "balance": _n(True),
        })},
        "warnings": {"type": "array", "items": _s()},
    })},
})

REFINE_SCHEMA = _obj({
    "lines": {"type": "array", "items": _obj({
        "line": {"type": "integer"},
        "account_code": _s(),
        "tax_name": _s(True),
        "why": _s(),
    })},
})

ALIAS_SCHEMA = _obj({
    "matches": {"type": "array", "items": _obj({
        "text": _s(),
        "partner": _s(True),
        "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
    })},
})


def file_to_content(data: bytes, filename: str, mime: str) -> list[dict]:
    name = filename.lower()
    if name.endswith(".pdf") or mime == "application/pdf":
        b64 = base64.b64encode(data).decode()
        return [{"type": "input_file", "filename": filename, "file_data": f"data:application/pdf;base64,{b64}"}]
    if mime.startswith("image/") or name.endswith((".png", ".jpg", ".jpeg", ".webp")):
        mt = mime if mime.startswith("image/") else "image/jpeg"
        b64 = base64.b64encode(data).decode()
        return [{"type": "input_image", "image_url": f"data:{mt};base64,{b64}", "detail": "high"}]
    return [{"type": "input_text", "text": "FILE CONTENT (" + filename + "):\n" + table_text(data, filename)}]


def table_text(data: bytes, filename: str) -> str:
    """Turn CSV / Excel into plain text rows (Japanese bank CSVs are often Shift-JIS)."""
    if filename.lower().endswith((".xlsx", ".xlsm")):
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
        out = []
        for ws in wb.worksheets:
            out.append(f"# sheet {ws.title}")
            for row in ws.iter_rows(values_only=True):
                if any(c is not None for c in row):
                    out.append("\t".join("" if c is None else str(c) for c in row))
        return "\n".join(out)
    for enc in ("utf-8-sig", "cp932", "euc-jp", "latin-1"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    rows = csv.reader(io.StringIO(text))
    return "\n".join("\t".join(r) for r in rows)


RETRY_WAIT = 3


def _out_of_credit(r) -> bool:
    """A 429 that waiting will not fix (no credit left on the OpenAI account)."""
    try:
        return (r.json().get("error") or {}).get("code") == "insufficient_quota"
    except ValueError:
        return False


def _call(api_key: str, model: str, system: str, content: list[dict], schema: dict, name: str) -> dict:
    if not api_key:
        raise AIError("The OpenAI API key is not set. Open Settings and add it.")
    body = {
        "model": model or DEFAULT_MODEL,
        "input": [
            {"role": "system", "content": [{"type": "input_text", "text": system}]},
            {"role": "user", "content": content},
        ],
        "text": {"format": {"type": "json_schema", "name": name, "schema": schema, "strict": True}},
    }
    # busy (429) or hiccup (5xx, network): wait and try again instead of failing the upload; many files at once hit this
    r = None
    for attempt in range(5):
        try:
            r = httpx.post(OPENAI_URL, json=body, timeout=300,
                           headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"})
        except httpx.HTTPError as e:
            if attempt == 4:
                raise AIError(f"Cannot reach OpenAI: {e}") from e
            time.sleep(RETRY_WAIT * 2 ** attempt)
            continue
        if r.status_code in (429, 500, 502, 503, 504) and attempt < 4 and not _out_of_credit(r):
            try:
                wait = float(r.headers.get("retry-after") or 0)
            except ValueError:
                wait = 0
            time.sleep(min(max(wait, RETRY_WAIT * 2 ** attempt), 60))
            continue
        break
    if r.status_code == 429 and _out_of_credit(r):
        raise AIError("Your OpenAI account has no credit left. Add credit on the OpenAI billing page, then press Retry on the file.")
    if r.status_code == 401:
        raise AIError("OpenAI did not accept the API key. Check it in Settings, then press Retry on the file.")
    if r.status_code != 200:
        try:
            msg = r.json().get("error", {}).get("message") or r.text
        except ValueError:
            msg = r.text
        raise AIError(f"OpenAI said ({r.status_code}): {msg[:500]}")
    data = r.json()
    texts = []
    for item in data.get("output", []):
        if item.get("type") == "message":
            for c in item.get("content", []):
                if c.get("type") == "output_text":
                    texts.append(c.get("text", ""))
                elif c.get("type") == "refusal":
                    raise AIError("OpenAI refused to read this file: " + c.get("refusal", ""))
    if not texts:
        raise AIError("OpenAI returned no answer (status: %s)." % data.get("status"))
    try:
        return json.loads("".join(texts))
    except ValueError as e:
        raise AIError("OpenAI's answer was cut off or not valid. Try again, or split the file into smaller parts.") from e


def read_bills(api_key, model, rules, accounts, taxes, partners, data, filename, mime) -> dict:
    acc_txt = "\n".join(f"{a['code']} {a['name']}" for a in accounts)
    tax_txt = "\n".join(f"{t['name']} ({t['type_tax_use']}, {t['amount']}%{', price includes tax' if t['price_include'] else ''})" for t in taxes)
    partner_txt = "\n".join(p["name"] for p in partners)
    system = (
        "You are a careful Japanese bookkeeper entering documents into Odoo for UFI Shipping. "
        "Read every page (and every tab of an Excel file, marked '# sheet NAME'). One file may hold several separate "
        "invoices or receipts, often several receipts scanned on one page: return EACH receipt as its own entry in "
        "'documents' (never add two receipts together) and say which pages or tab it is on. "
        "spent_by = the name of the UFI person who spent the money, when it is written or handwritten on or next to "
        "the receipt (a driver or staff name, e.g. 'Nasir', 'Abdullah', ナシル); romanise it in Latin letters as written; "
        "null if no such name. It is not the shop's name. Copy every amount exactly as printed; never invent numbers. "
        "Dates must be YYYY-MM-DD (convert Japanese era dates, e.g. 令和8年 = 2026). "
        "partner_match must be copied exactly from the CONTACTS list, or null if no contact clearly matches. "
        "account_code must come from the ACCOUNTS list. tax_name must be copied exactly from the TAXES list, or null "
        "for no tax. Set price_includes_tax true when the line amount printed already includes consumption tax. "
        "quantity * unit_price must equal the printed line amount. Put anything unclear in warnings, and lower "
        "the confidence. "
        "doc_type: a VENDOR BILL (請求書 / invoice addressed to UFI, from a company UFI buys services from, usually "
        "with a bill number and often a due date or bank details) = in_invoice. A PURCHASE RECEIPT (レシート or 領収書 from "
        "a shop, convenience store, petrol station, parking, highway toll, restaurant, taxi, hardware store or "
        "Amazon-style order receipt, already paid on the spot) = in_receipt; for receipts partner_match must be null "
        "(UFI keeps no vendor for them) but still fill partner_printed_name / partner_english with the shop name. "
        "description = the line text exactly as printed (Japanese stays Japanese). english = the same line in short, "
        "plain English for Odoo (e.g. 輸出前検査 = Pre-export inspection, 陸送費 = Inland transport, 保管料 = Storage fee, "
        "消費税 = Consumption tax); keep car names, chassis/frame numbers, plate numbers and container numbers exactly. "
        "partner_printed_name = the issuer's name as printed; partner_english = that name in English or Hepburn romaji "
        "with 株式会社 = Co., Ltd. and 有限会社 = Ltd. after the name (e.g. 株式会社オートネットワーク = Auto Network Co., Ltd.)."
        "\n\nACCOUNTING RULES:\n" + rules +
        "\n\nACCOUNTS:\n" + acc_txt + "\n\nTAXES:\n" + tax_txt + "\n\nCONTACTS:\n" + partner_txt
    )
    content = file_to_content(data, filename, mime) + [{"type": "input_text", "text": "Read this document and return the entries."}]
    return _call(api_key, model, system, content, BILL_SCHEMA, "bills")


def read_statement(api_key, model, data, filename, mime, cash=False) -> dict:
    what = ("You read a petty-cash book (現金出納帳) kept by UFI Shipping's staff, for bookkeeping. bank_name = 'Cash'. "
            if cash else "You read Japanese bank statements (e.g. Musashino Bank 武蔵野銀行) for bookkeeping. ")
    system = (
        what + "Return EVERY transaction "
        "line in order, from every page, with nothing skipped or merged. Dates YYYY-MM-DD (convert Japanese era dates; "
        "令和8年 = 2026). amount_in = money received (お預り/入金), amount_out = money paid (お支払/出金); fill one and "
        "set the other to null. Copy description text exactly as printed (keep katakana), including who bought or received it. "
        "english = the same description in plain English (see the translation rules below). balance = the running balance "
        "printed on that line (残高), or null. opening_balance = balance before the first line; closing_balance = "
        "balance after the last line. Never invent numbers; list anything unreadable in warnings."
        " An Excel file may have several tabs, each starting with a line '# sheet NAME'. Read EVERY tab, in order, and put "
        "the tab name in 'sheet' on each line (null for PDFs). opening_balance is the balance before the first line of "
        "the first tab; closing_balance the balance after the last line of the last tab. If a tab looks like a summary "
        "or a copy of other tabs, still list its rows but say so in warnings, naming the tab."
    )
    system += "\n\nTranslation rules for 'english':\n" + TRANSLATE_RULES
    content = file_to_content(data, filename, mime) + [{"type": "input_text", "text": "Extract the statement."}]
    return _call(api_key, model, system, content, STATEMENT_SCHEMA, "statement")


TRANSLATE_RULES = (
    "Japanese bank texts are short and cut off at a fixed width. Write plain, short English an accountant would "
    "type into Odoo. Names of people and companies: romanise in Hepburn with normal capitals (the bank writes small "
    "kana as big ones: シヤ = シャ, チヤ = チャ, ヨウ = yō -> 'yo'), e.g. ﾀｸﾐｵｵﾂｶ = Takumi Otsuka, "
    "ユニトウキヨウインタ－ナシヨナ = Uni Tokyo International, チヤツタモ－タ－ス = Chatta Motors. "
    "カ） or （カ = Co., Ltd. (株式会社), ユ） or （ユ = Ltd. (有限会社); write it after the name. "
    "Prefixes: ＰＢ = online bank transfer sent ('Transfer to NAME'); ＰＥ = Pay-easy payment ('Pay-easy: WHAT'); "
    "支払機 = ATM cash withdrawal; 手数料 alone = bank transfer fee; 手数料 ２２０ after 支払機 = the amount includes "
    "a ¥220 ATM fee ('ATM cash withdrawal (incl. ATM fee ¥220)'). A line with money received and a name = "
    "'Received from NAME'. Known words: シヤカイホケンリヨウトウ = social insurance premiums, ビジネスダイレクト = "
    "online banking monthly fee, ムサシノビザ = Musashino VISA card payment, 利息 = interest, 振替 = transfer between "
    "accounts. Never guess a different name; if a name is cut off, romanise what is there."
)

TRANSLATE_SCHEMA = _obj({"items": {"type": "array", "items": _obj({"text": _s(), "english": _s()})}})


def translate(api_key, model, texts: list[str]) -> dict:
    """English for bank/cash texts, copied back with the exact input text."""
    system = "You translate Japanese bank statement descriptions to English for bookkeeping.\n" + TRANSLATE_RULES + (
        "\nReturn one item per input line, with 'text' copied exactly as given.")
    content = [{"type": "input_text", "text": "\n".join(texts)}]
    out = _call(api_key, model, system, content, TRANSLATE_SCHEMA, "translations")
    return {i["text"]: i["english"] for i in out.get("items", [])}


def translate_names(api_key, model, names: list[str]) -> dict:
    """English names for Japanese company and person names (Odoo contacts), copied back with the exact input."""
    system = (
        "You give the English name of Japanese companies and people, as it would appear on an English invoice or "
        "business card. If the company has a well-known English name, use it (トヨタ自動車株式会社 = Toyota Motor "
        "Corporation). Otherwise romanise in Hepburn with normal capitals and translate the legal form: 株式会社 / "
        "（株） / カ） = Co., Ltd.; 有限会社 / （有） = Ltd.; 合同会社 = LLC; 一般社団法人 = General Incorporated "
        "Association; written after the name. Translate plain words that describe the business (運輸 = Transport, "
        "自動車 = Motors, 商事 = Trading, 工業 = Industries, 整備 = Service) and branch words (支店 = branch, 営業所 = "
        "office). People: family name last in English (大塚 拓海 = Takumi Otsuka). Keep any Latin letters or numbers "
        "already in the name. Never invent a different name. Return one item per input line, with 'text' copied "
        "exactly as given."
    )
    content = [{"type": "input_text", "text": "\n".join(names)}]
    out = _call(api_key, model, system, content, TRANSLATE_SCHEMA, "names")
    return {i["text"]: i["english"] for i in out.get("items", [])}


def guess_partners(api_key, model, texts: list[str], partners: list[str]) -> dict:
    system = (
        "Japanese bank statement descriptions show the payer or payee name, often in half-width katakana "
        "(e.g. ﾕﾆ ﾄｳｷﾖｳ ｲﾝﾀ-ﾅｼﾖﾅﾙ = UNI TOKYO INTERNATIONAL, ｶ) = 株式会社). For each description, pick the contact "
        "from CONTACTS it refers to, copied exactly, or null if none fits or it is not a person/company (ATM, fees, "
        "tax, interest). Only say high when the name clearly matches.\n\nCONTACTS:\n" + "\n".join(partners)
    )
    content = [{"type": "input_text", "text": "DESCRIPTIONS:\n" + "\n".join(texts)}]
    out = _call(api_key, model, system, content, ALIAS_SCHEMA, "aliases")
    return {m["text"]: m for m in out.get("matches", [])}


def read_ledgers(api_key, model, partners, data, filename, mime) -> dict:
    system = (
        "You read manual customer or supplier ledgers (account statements) kept by UFI Shipping's Japan team, in "
        "Excel, CSV or PDF. A file may hold several ledgers (one per sheet or per company): return each one separately. "
        "For each ledger say whose it is (party_match copied exactly from CONTACTS, or null) and whether that party is a "
        "customer (owes UFI money) or a vendor (UFI owes them). Return EVERY line in order, nothing skipped or merged. "
        "charge = amount that increases what is owed (an invoice or bill, 請求/売上/仕入); payment = amount that reduces "
        "it (money received or paid, 入金/支払, or a credit note). Fill one, the other null. ref = the invoice or "
        "document number if shown. balance = running balance printed on the line, or null. opening_balance = balance "
        "brought forward before the first line (0 if none shown); closing_balance = last balance shown. Dates "
        "YYYY-MM-DD. Copy amounts exactly; never invent numbers; note anything unreadable in warnings. An Excel file "
        "may have several tabs, each starting with '# sheet NAME': read EVERY tab and put the tab name in 'sheet'. A tab "
        "that is a summary of the others is its own ledger entry; say so in its warnings.\n\nCONTACTS:\n"
        + "\n".join(p["name"] for p in partners)
    )
    content = file_to_content(data, filename, mime) + [{"type": "input_text", "text": "Extract the ledgers."}]
    return _call(api_key, model, system, content, LEDGER_SCHEMA, "ledgers")


def refine_lines(api_key, model, rules, accounts, taxes, partner_name, doc_type, lines, history) -> dict:
    """Second pass: book each line the way this contact's earlier documents were booked in Odoo."""
    system = (
        "You are UFI Shipping's bookkeeper. Below are the lines of a new document and the lines of earlier documents "
        "from the same contact that are already posted in Odoo (date | label | account | tax | unit price). For each new "
        "line choose the account and tax, following how the same kind of line was booked before. Only depart from the "
        "past practice when the ACCOUNTING RULES clearly say otherwise or the line is clearly something new; say why. "
        "account_code from ACCOUNTS, tax_name copied exactly from TAXES or null for no tax.\n\nACCOUNTING RULES:\n"
        + rules + "\n\nACCOUNTS:\n" + "\n".join(f"{a['code']} {a['name']}" for a in accounts)
        + "\n\nTAXES:\n" + "\n".join(t["name"] for t in taxes)
    )
    new = "\n".join(f"{i}. {l['description']} | qty {l['quantity']} | price {l['unit_price']}" for i, l in enumerate(lines, 1))
    content = [{"type": "input_text", "text": f"CONTACT: {partner_name}\nTYPE: {doc_type}\n\nNEW LINES:\n{new}\n\n"
                                                f"EARLIER LINES IN ODOO (newest first):\n{history}"}]
    return _call(api_key, model, system, content, REFINE_SCHEMA, "refine")
