"""Shared helpers: Odoo connection from settings, cached reference data, money maths."""
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from decimal import ROUND_HALF_UP, Decimal

from . import store
from .odoo import Odoo

_cache: dict = {}
CACHE_SECONDS = 600


def odoo() -> Odoo:
    return Odoo(store.get_setting("odoo_url"), store.get_setting("odoo_db"), store.get_setting("odoo_api_key"))


FRESH_SECONDS = 600          # used as is for 10 minutes
STALE_SECONDS = 12 * 3600    # after that, still used (and refreshed in the background) for up to 12 hours
_lock = threading.Lock()


def _load_ref() -> dict:
    o = odoo()
    jobs = {"accounts": o.accounts, "taxes": o.taxes, "partners": o.partners,
            "bank_journals": lambda: o.journals(["bank", "cash", "credit"]), "me": o.whoami}
    with ThreadPoolExecutor(max_workers=5) as ex:
        futs = {k: ex.submit(f) for k, f in jobs.items()}
        data = {k: f.result() for k, f in futs.items()}
    data["acc_by_code"] = {a["code"]: a for a in data["accounts"]}
    data["acc_by_id"] = {a["id"]: a for a in data["accounts"]}
    data["tax_by_name"] = {t["name"]: t for t in data["taxes"]}
    data["tax_by_id"] = {t["id"]: t for t in data["taxes"]}
    data["partner_by_name"] = {p["name"]: p for p in data["partners"]}
    data["partner_by_id"] = {p["id"]: p for p in data["partners"]}
    try:
        comp = o.read("res.company", [data["me"]["company_id"]], ["transfer_account_id"])[0]
        data["company_transfer_account_id"] = comp["transfer_account_id"][0] if comp["transfer_account_id"] else None
    except Exception:
        data["company_transfer_account_id"] = None
    return data


def _refresh_bg():
    with _lock:
        if _cache.get("refreshing"):
            return
        _cache["refreshing"] = True

    def run():
        try:
            data = _load_ref()
            _cache.update(at=time.time(), data=data)
        except Exception:
            pass
        finally:
            _cache["refreshing"] = False
    threading.Thread(target=run, daemon=True).start()


def ref_data(force: bool = False) -> dict:
    """Accounts, taxes, contacts and journals from Odoo. Fresh for 10 minutes; after that the copy is still used
    while a new one loads in the background (so pages do not wait for Odoo)."""
    age = time.time() - _cache.get("at", 0)
    if not force and "data" in _cache:
        if age < FRESH_SECONDS:
            return _cache["data"]
        if age < STALE_SECONDS:
            _refresh_bg()
            return _cache["data"]
    data = _load_ref()
    _cache.update(at=time.time(), data=data)
    try:
        from .contacts import translate_in_background
        translate_in_background([p["name"] for p in data["partners"]])
    except Exception:
        pass
    return data


def clear_cache():
    _cache.clear()


def rnd(x, digits: int = 0) -> float:
    """Round half up, like Odoo does for JPY."""
    q = Decimal(1).scaleb(-digits)
    return float(Decimal(str(x)).quantize(q, rounding=ROUND_HALF_UP))


def yen(x) -> str:
    if x is None or x == "":
        return "–"
    try:
        x = float(x)
    except (TypeError, ValueError):
        return str(x)
    return f"¥{x:,.0f}" if x == int(x) else f"¥{x:,.2f}"
