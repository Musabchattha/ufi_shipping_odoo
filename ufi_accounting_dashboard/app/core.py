"""Shared helpers: Odoo connection from settings, cached reference data, money maths."""
from __future__ import annotations

import time
from decimal import ROUND_HALF_UP, Decimal

from . import store
from .odoo import Odoo

_cache: dict = {}
CACHE_SECONDS = 600


def odoo() -> Odoo:
    return Odoo(store.get_setting("odoo_url"), store.get_setting("odoo_db"), store.get_setting("odoo_api_key"))


def ref_data(force: bool = False) -> dict:
    """Accounts, taxes, contacts and journals from Odoo, cached for 10 minutes."""
    if not force and _cache.get("at", 0) > time.time() - CACHE_SECONDS:
        return _cache["data"]
    o = odoo()
    data = {
        "accounts": o.accounts(),
        "taxes": o.taxes(),
        "partners": o.partners(),
        "bank_journals": o.journals(["bank", "cash", "credit"]),
        "me": o.whoami(),
    }
    data["acc_by_code"] = {a["code"]: a for a in data["accounts"]}
    data["acc_by_id"] = {a["id"]: a for a in data["accounts"]}
    data["tax_by_name"] = {t["name"]: t for t in data["taxes"]}
    data["tax_by_id"] = {t["id"]: t for t in data["taxes"]}
    data["partner_by_name"] = {p["name"]: p for p in data["partners"]}
    data["partner_by_id"] = {p["id"]: p for p in data["partners"]}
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
