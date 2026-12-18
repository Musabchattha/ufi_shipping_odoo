"""Exact readers for Japanese bank statement PDFs that carry real text (no AI needed for the numbers),
plus English descriptions for bank texts.

Musashino Bank (武蔵野銀行) 入出金明細 layout, one line per transaction:
    2026/11/02 1,300,000 -ＰＢタクミオオツカ（ 1,747,020      (paid out: amount, then "-" for the deposit column)
    2026/11/06 - 254,960トウキヨウインベストメンツ（ 286,935  (received: "-" for the withdrawal column, then amount)
The running balance (差引残高) is checked on every line; if anything does not add up, the AI reader is used instead.
"""
import io
import re
import unicodedata

from . import store

_ROW = re.compile(r"^(\d{4})/(\d{2})/(\d{2}) +(-|[\d,]+) +(-|[\d,]+)(.*?) +(-?[\d,]+)\s*$")


def _int(s: str) -> int:
    return int(s.replace(",", ""))


def pdf_text(data: bytes) -> list[str] | None:
    try:
        from pypdf import PdfReader
        return [p.extract_text() or "" for p in PdfReader(io.BytesIO(data)).pages]
    except Exception:
        return None


def clean(text: str) -> str:
    """Printed text with the bank's padding removed (full-width spaces runs), otherwise as printed."""
    return re.sub(r"[ \u3000]{2,}", " ", (text or "").strip(" \u3000-")).strip()


def read_musashino(data: bytes) -> dict | None:
    pages = pdf_text(data)
    if not pages or not any("入出金明細" in p for p in pages) or not any("武蔵野銀行" in p for p in pages):
        return None
    lines, bal, breaks = [], None, 0
    account = None
    for p in pages:
        m = re.search(r"口座番号\s*(\S+)\s+(\d+)", p)
        if m and not account:
            account = f"{m.group(1)} {m.group(2)}"
        for raw in p.splitlines():
            m = _ROW.match(raw.strip())
            if not m:
                continue
            y, mo, d, out_s, in_s, text, bal_s = m.groups()
            out_amt = 0 if out_s == "-" else _int(out_s)
            in_amt = 0 if in_s == "-" else _int(in_s)
            if out_s != "-" and in_s != "-":
                return None  # both columns filled: not the layout we know
            text = clean(text)
            b = _int(bal_s)
            if bal is not None and bal - out_amt + in_amt != b:
                breaks += 1
            bal = b
            lines.append({"date": f"{y}-{mo}-{d}", "description": text, "amount_in": in_amt or None,
                          "amount_out": out_amt or None, "balance": b, "sheet": None})
    if not lines or breaks:
        return None
    first = lines[0]
    opening = first["balance"] + (first["amount_out"] or 0) - (first["amount_in"] or 0)
    return {"bank_name": "Musashino Bank 武蔵野銀行", "account_number": account, "currency": "JPY",
            "period_start": lines[0]["date"], "period_end": lines[-1]["date"],
            "opening_balance": opening, "closing_balance": lines[-1]["balance"], "lines": lines,
            "warnings": [], "reader": "exact"}


def read_exact(data: bytes, filename: str) -> dict | None:
    """A statement read straight from the PDF text when the bank's layout is known, else None."""
    if not filename.lower().endswith(".pdf"):
        return None
    return read_musashino(data)


# -- English descriptions ---------------------------------------------------------
def _n(s: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", s or "")).strip()


ATM_FEE = re.compile(r"(?:支払機|ATM).*?(?:手数料|FEE)\s*¥?\s*([\d,]+)", re.I)


def fee_in_text(text: str) -> int | None:
    """The ATM fee printed inside an ATM withdrawal line (支払機 手数料２２０ -> 220), or None."""
    m = ATM_FEE.search(_n(text))
    return _int(m.group(1)) if m else None


def fixed_english(text: str) -> str | None:
    """Plain texts that need no AI."""
    t = _n(text)
    if t in ("手数料", "振込手数料"):
        return "Bank transfer fee"
    if t.startswith("支払機"):
        fee = fee_in_text(t)
        return f"ATM cash withdrawal (incl. ATM fee ¥{fee:,})" if fee else "ATM cash withdrawal"
    if t.startswith("利息"):
        return "Interest"
    return None


def english_for(texts: list[str], translate) -> dict[str, str]:
    """English for each bank text: remembered ones first, then fixed rules, then one AI call for the rest.

    translate(list_of_texts) -> {text: english}; may be None when no OpenAI key is set."""
    out, todo = {}, []
    for t in dict.fromkeys(texts):
        if not t:
            continue
        row = store.q1("SELECT english FROM translations WHERE text=?", (_n(t),))
        if row:
            out[t] = row["english"]
            continue
        fx = fixed_english(t)
        if fx:
            out[t] = fx
            continue
        todo.append(t)
    if todo and translate:
        got = translate(todo)
        for t in todo:
            e = (got.get(t) or "").strip()
            if e:
                out[t] = e
                store.ex("INSERT OR REPLACE INTO translations(text, english, source) VALUES(?,?,?)", (_n(t), e, "ai"))
    return out


def remembered(text: str) -> str | None:
    if not text:
        return None
    row = store.q1("SELECT english FROM translations WHERE text=?", (_n(text),))
    return row["english"] if row else None


def remember(text: str, english: str) -> None:
    """Your own wording wins next time the same bank text appears."""
    if text and english:
        store.ex("INSERT OR REPLACE INTO translations(text, english, source) VALUES(?,?,?)", (_n(text), english.strip(), "you"))


def odoo_text(english: str, original: str, setting: str = "statement_text") -> str:
    """What goes into Odoo's label, by the Settings choice."""
    mode = store.get_setting(setting, "both")
    if not original:
        return english
    if not english or _n(english) == _n(original):
        return original
    if mode == "english":
        return english
    if mode == "original":
        return original
    return f"{english} | {original}"
