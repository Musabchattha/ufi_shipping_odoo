"""Learn from the entries already in Odoo, so new entries are booked the same way."""
from __future__ import annotations

import re
import threading
import time
import unicodedata
from collections import Counter, defaultdict
from difflib import SequenceMatcher


from .core import odoo

_cache: dict = {}
TTL = 900


_refreshing: set = set()


def _cached(key, fn, ttl: float = TTL, stale: float = 0):
    """Cached for ttl seconds; with stale > 0 an older copy is still returned (up to stale seconds) while a new one
    is loaded in the background."""
    hit = _cache.get(key)
    now = time.time()
    if hit and hit[0] > now - ttl:
        return hit[1]
    if hit and stale and hit[0] > now - stale:
        if key not in _refreshing:
            _refreshing.add(key)

            def run():
                try:
                    _cache[key] = (time.time(), fn())
                except Exception:
                    pass
                finally:
                    _refreshing.discard(key)
            threading.Thread(target=run, daemon=True).start()
        return hit[1]
    val = fn()
    _cache[key] = (time.time(), val)
    return val


def clear():
    _cache.clear()


from functools import lru_cache


@lru_cache(maxsize=20000)
def simplify(text: str) -> str:
    """Text without numbers, dates and punctuation, so 'ﾃｽｳﾘﾖｳ 11/24' and 'ﾃｽｳﾘﾖｳ 12/02' look the same."""
    t = unicodedata.normalize("NFKC", text or "").upper()
    t = re.sub(r"[0-9０-９]+", " ", t)
    t = re.sub(r"[^\w\s]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def similar(a: str, b: str, floor: float = 0.0) -> float:
    a, b = simplify(a), simplify(b)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if floor and 2 * min(len(a), len(b)) / (len(a) + len(b)) < floor:
        return 0.0          # lengths alone rule it out: no need for the slow comparison
    m = SequenceMatcher(None, a, b)
    if floor and m.quick_ratio() < floor:
        return 0.0
    return m.ratio()


# -- bills and invoices ------------------------------------------------------
def partner_history(partner_id: int, move_type: str, limit: int = 80) -> list[dict]:
    """The latest posted lines on this partner's bills (or invoices) of the same type."""
    def load():
        return odoo().search_read("account.move.line", [
            ["partner_id", "child_of", partner_id], ["move_id.move_type", "=", move_type],
            ["parent_state", "=", "posted"], ["display_type", "=", "product"],
        ], ["date", "name", "account_id", "tax_ids", "analytic_distribution", "price_unit", "quantity", "move_name"],
            limit=limit, order="date desc, id desc")
    return _cached(("ph", partner_id, move_type), load)


def label_history(move_type: str, limit: int = 600) -> list[dict]:
    """Recent lines of all documents of this type (used when there is no contact, e.g. cash receipts)."""
    def load():
        return odoo().search_read("account.move.line", [
            ["move_id.move_type", "=", move_type], ["parent_state", "=", "posted"], ["display_type", "=", "product"],
        ], ["date", "name", "account_id", "tax_ids", "analytic_distribution", "partner_id"], limit=limit, order="date desc, id desc")
    return _cached(("lh", move_type), load)


def history_text(rows: list[dict], rd: dict, limit: int = 40) -> str:
    out = []
    for r in rows[:limit]:
        acc = rd["acc_by_id"].get(r["account_id"][0] if r["account_id"] else None, {})
        taxes = ", ".join(rd["tax_by_id"].get(t, {}).get("name", "?") for t in r.get("tax_ids") or []) or "no tax"
        out.append(f"{r['date']} | {r['name'] or ''} | {acc.get('code', '?')} {acc.get('name', '')} | {taxes} | "
                   f"{r.get('price_unit', '')}")
    return "\n".join(out)


def usual_analytic(rows: list[dict], account_id: int | None):
    """The analytic distribution this partner nearly always uses on this account (70% or more), else None."""
    dists = [r.get("analytic_distribution") for r in rows
             if (r["account_id"] and r["account_id"][0] == account_id)]
    dists = [d for d in dists if d]
    if not dists:
        return None
    key = Counter(tuple(sorted(d.items())) for d in dists).most_common(1)[0]
    same_acc = sum(1 for r in rows if r["account_id"] and r["account_id"][0] == account_id)
    if key[1] >= 0.7 * same_acc:
        return dict(key[0])
    return None


def analytic_names(dist: dict) -> str:
    if not dist:
        return ""
    ids = [int(k) for part in dist for k in str(part).split(",") if k.isdigit()]
    try:
        names = {a["id"]: a["name"] for a in odoo().read("account.analytic.account", ids, ["name"])}
    except Exception:
        names = {}
    return ", ".join(f"{names.get(int(k), k)} {v:g}%" for part, v in dist.items() for k in str(part).split(",") if k.isdigit())


def best_label_match(label: str, rows: list[dict], threshold: float = 0.75):
    """Past line whose label looks most like this one."""
    best, score = None, 0.0
    for r in rows:
        s = similar(label, r["name"] or "")
        if s > score:
            best, score = r, s
    return (best, score) if best and score >= threshold else (None, score)


# -- bank and cash lines ---------------------------------------------------------
def bank_history(journal_id: int, limit: int = 800) -> list[dict]:
    """Bank/cash lines already matched in Odoo: their text, contact, and the accounts they were booked to."""
    def load():
        o = odoo()
        lines = o.search_read("account.bank.statement.line", [["journal_id", "=", journal_id], ["is_reconciled", "=", True]],
                              ["date", "payment_ref", "partner_id", "move_id", "amount"], limit=limit, order="date desc, id desc")
        if not lines:
            return []
        j = o.read("account.journal", [journal_id], ["default_account_id"])[0]
        liq = j["default_account_id"][0] if j["default_account_id"] else None
        amls = o.search_read("account.move.line", [["move_id", "in", [l["move_id"][0] for l in lines]]],
                             ["move_id", "account_id", "account_type", "partner_id", "full_reconcile_id"])
        by_move = defaultdict(list)
        for a in amls:
            if a["account_id"] and a["account_id"][0] != liq:
                by_move[a["move_id"][0]].append(a)
        # lines matched with a payment (outstanding payments/receipts account): follow the payment to the bill or
        # invoice it paid and learn that bill's cost/income account instead
        open_acc = {a["id"] for a in o.search_read("account.account", [["reconcile", "=", True],
                    ["account_type", "not in", ["asset_receivable", "liability_payable"]]], ["id"])}
        via_pay = {}
        try:
            pay_lines = [c for cs in by_move.values() for c in cs if c["account_id"][0] in open_acc and c.get("full_reconcile_id")]
            fr = {c["full_reconcile_id"][0]: c["move_id"][0] for c in pay_lines}
            if fr:
                others = o.search_read("account.move.line", [["full_reconcile_id", "in", list(fr)], ["move_id.origin_payment_id", "!=", False]],
                                       ["full_reconcile_id", "move_id"])
                pmoves = {x["move_id"][0]: fr[x["full_reconcile_id"][0]] for x in others if x["move_id"][0] != fr[x["full_reconcile_id"][0]]}
                if pmoves:
                    pms = o.read("account.move", list(pmoves), ["origin_payment_id"])
                    pay_of = {m["origin_payment_id"][0]: pmoves[m["id"]] for m in pms if m["origin_payment_id"]}
                    pays = o.read("account.payment", list(pay_of), ["reconciled_bill_ids", "reconciled_invoice_ids"])
                    bill_of = {}
                    for p in pays:
                        docs = (p.get("reconciled_bill_ids") or []) + (p.get("reconciled_invoice_ids") or [])
                        if len(docs) == 1:
                            bill_of[docs[0]] = pay_of[p["id"]]
                    if bill_of:
                        prods = o.search_read("account.move.line", [["move_id", "in", list(bill_of)], ["display_type", "=", "product"]],
                                              ["move_id", "account_id"])
                        accs = defaultdict(Counter)
                        for x in prods:
                            if x["account_id"]:
                                accs[x["move_id"][0]][tuple(x["account_id"])] += 1
                        for bill, st_move in bill_of.items():
                            if accs[bill]:
                                via_pay[st_move] = accs[bill].most_common(1)[0][0]
        except Exception:
            pass
        out = []
        for l in lines:
            counter = by_move.get(l["move_id"][0], [])
            direct = [c for c in counter if c["account_type"] not in ("asset_receivable", "liability_payable")
                      and c["account_id"][0] not in open_acc]
            acc = (direct[0]["account_id"][0], direct[0]["account_id"][1]) if len(direct) == 1 and len(counter) == 1 else None
            if not acc and l["move_id"][0] in via_pay:
                acc = via_pay[l["move_id"][0]]
            out.append({
                "text": l["payment_ref"] or "", "date": l["date"], "amount": l["amount"], "move_id": l["move_id"][0],
                "partner": l["partner_id"],
                "account_id": acc[0] if acc else None,
                "account": acc[1] if acc else None,
                "via_payment": bool(acc) and l["move_id"][0] in via_pay,
                "paid_invoice": any(c["account_type"] in ("asset_receivable", "liability_payable") or c["account_id"][0] in open_acc
                                    for c in counter),
            })
        return out
    # past lines change slowly: fresh for an hour, then refreshed in the background (used for up to a day)
    return _cached(("bh", journal_id), load, ttl=3600, stale=86400)


_IDX: dict = {}


def _grams(s: str) -> set[str]:
    s = s.replace(" ", "")
    return {s[i:i + 3] for i in range(max(1, len(s) - 2))}


def _index(history: list[dict]):
    """Trigram index of the past texts, so a new text is only compared with ones that look alike."""
    hit = _IDX.get(id(history))
    if hit and hit[0] is history:
        return hit[1]
    by_gram = defaultdict(list)
    simple = []
    for n, h in enumerate(history):
        s = simplify(h["text"])
        simple.append(s)
        for g in _grams(s):
            by_gram[g].append(n)
    if len(_IDX) > 20:
        _IDX.clear()
    _IDX[id(history)] = (history, (by_gram, simple, {}))
    return by_gram, simple, _IDX[id(history)][1][2]


def _candidates(text: str, history: list[dict]) -> list[int]:
    by_gram, simple, _ = _index(history)
    g = _grams(simplify(text))
    if not g:
        return []
    count = Counter()
    for x in g:
        for n in by_gram.get(x, ()):
            count[n] += 1
    need = max(1, int(0.5 * len(g)))       # a 0.8 match shares far more than half of its trigrams
    return sorted(n for n, c in count.items() if c >= need)


def bank_guess(text: str, amount: float, history: list[dict]) -> dict | None:
    """How lines like this one were booked before: account (for direct bookings) and contact."""
    memo = _index(history)[2]
    key = (text, amount > 0)
    if key not in memo:
        memo[key] = _bank_guess(text, amount, history)
    return memo[key]


def _bank_guess(text: str, amount: float, history: list[dict]) -> dict | None:
    scored = [(similar(text, history[n]["text"], 0.8), history[n]) for n in _candidates(text, history)]
    scored = [(s, h) for s, h in scored if s >= 0.8 and (h["amount"] > 0) == (amount > 0)]
    if not scored:
        return None
    scored.sort(key=lambda x: -x[0])
    top = [h for s, h in scored[:10]]
    accs = Counter(h["account_id"] for h in top if h["account_id"])
    parts = Counter(h["partner"][0] for h in top if h["partner"])
    res = {"examples": len(top), "sample": top[0]["text"], "date": top[0]["date"]}
    # "examples" below counts only the lines that agree on the account
    if accs:
        acc, n = accs.most_common(1)[0]
        res["agree"] = n
        if n >= max(1, 0.6 * len(top)):
            res["account_id"] = acc
            res["account"] = next(h["account"] for h in top if h["account_id"] == acc)
            res["examples"] = n
    if parts:
        pid, n = parts.most_common(1)[0]
        if n >= max(1, 0.6 * len(top)):
            res["partner_id"] = pid
            res["partner"] = next(h["partner"][1] for h in top if h["partner"] and h["partner"][0] == pid)
    return res if ("account_id" in res or "partner_id" in res) else None

