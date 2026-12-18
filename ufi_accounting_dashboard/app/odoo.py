"""Small client for the Odoo 19 external JSON-2 API.

Every call is: POST {url}/json/2/{model}/{method}
with headers  Authorization: bearer <api key>  and  X-Odoo-Database: <db>.
"""
from __future__ import annotations

import httpx


class OdooError(Exception):
    pass


READ_METHODS = {"search_read", "read", "search", "search_count", "fields_get", "name_search", "read_group", "web_read"}
WRITE_HOOKS: list = []      # called after any call that may change data (so short caches are dropped)


_clients: dict = {}


def _client(timeout: float) -> httpx.Client:
    """One keep-alive connection pool for the whole app: no new TLS handshake for every Odoo call."""
    c = _clients.get(timeout)
    if c is None:
        c = _clients[timeout] = httpx.Client(timeout=timeout, limits=httpx.Limits(max_connections=20, max_keepalive_connections=10))
    return c


class Odoo:
    def __init__(self, url: str, db: str, api_key: str, timeout: float = 60):
        if not (url and api_key):
            raise OdooError("Odoo is not set up yet. Open Settings and fill in the Odoo address and API key.")
        self.url = url.rstrip("/")
        self.db = db
        self.headers = {
            "Authorization": f"bearer {api_key}",
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": "ufi-accounting-dashboard",
        }
        if db:
            self.headers["X-Odoo-Database"] = db
        self.client = _client(timeout)

    # -- low level -------------------------------------------------------
    def call(self, model: str, method: str, **kwargs):
        try:
            r = self.client.post(f"{self.url}/json/2/{model}/{method}", json=kwargs, headers=self.headers)
        except httpx.HTTPError as e:
            raise OdooError(f"Cannot reach Odoo at {self.url}: {e}") from e
        if method not in READ_METHODS:
            for h in WRITE_HOOKS:
                try:
                    h()
                except Exception:
                    pass
        if r.status_code == 200:
            return r.json()
        try:
            data = r.json()
            msg = data.get("message") or r.text
        except ValueError:
            msg = r.text[:500]
        if r.status_code == 401:
            msg = "Odoo refused the API key (wrong key, expired key, or wrong database name)."
        raise OdooError(f"Odoo said: {msg}")

    def search_read(self, model, domain, fields, limit=None, order=None, context=None):
        kw = {"domain": domain, "fields": fields}
        if limit:
            kw["limit"] = limit
        if order:
            kw["order"] = order
        if context:
            kw["context"] = context
        return self.call(model, "search_read", **kw)

    def read(self, model, ids, fields):
        return self.call(model, "read", ids=list(ids), fields=fields)

    def create(self, model, vals_list, context=None):
        kw = {"vals_list": vals_list}
        if context:
            kw["context"] = context
        return self.call(model, "create", **kw)

    def write(self, model, ids, vals, context=None):
        kw = {"ids": list(ids), "vals": vals}
        if context:
            kw["context"] = context
        return self.call(model, "write", **kw)

    # -- helpers ---------------------------------------------------------
    def whoami(self):
        ctx = self.call("res.users", "context_get")
        user = self.read("res.users", [ctx["uid"]], ["name", "login", "company_id"])[0]
        comp = self.read("res.company", [user["company_id"][0]], ["name", "currency_id"])[0]
        return {"user": user["name"], "login": user["login"], "company": comp["name"],
                "currency": comp["currency_id"][1], "company_id": comp["id"]}

    def accounts(self):
        return self.search_read("account.account", [["active", "=", True]],
                                ["code", "name", "account_type", "reconcile"], order="code")

    def taxes(self):
        return self.search_read("account.tax", [["active", "=", True], ["type_tax_use", "in", ["sale", "purchase"]]],
                                ["name", "type_tax_use", "amount", "amount_type", "price_include"], order="type_tax_use,name")

    def journals(self, types):
        return self.search_read("account.journal", [["type", "in", types]],
                                ["name", "code", "type", "suspense_account_id", "default_account_id", "currency_id"], order="sequence,name")

    def partners(self):
        return self.search_read("res.partner", [["active", "=", True], ["parent_id", "=", False]],
                                ["name", "ref", "vat", "supplier_rank", "customer_rank"], order="name")


def odoo_link(url: str, model: str, rec_id: int) -> str:
    return f"{url.rstrip('/')}/odoo/action-account.action_move_in_invoice_type/{rec_id}" if model == "account.move.in" \
        else f"{url.rstrip('/')}/web#model={model}&id={rec_id}&view_type=form"
