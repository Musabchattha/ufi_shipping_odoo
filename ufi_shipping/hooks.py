"""After install: link the shared UFI service products to UFI's chart of accounts when the
account codes from the developer plan exist (P1.2). Nothing is changed when a code is missing."""
import logging

_logger = logging.getLogger(__name__)

# service type: (income code, cost code, sales tax: "export0" | "10" | None)
ACCOUNT_MAP = {
    "freight": ("400001", "500001", "export0"),
    "roro_freight": ("400001", "500001", "export0"),
    "doc_fee": ("400001", "500005", "10"),
    "seal_fee": ("400001", "500004", "10"),
    "inspection": ("400002", "500002", "export0"),
    "transport": ("400003", "500006", "10"),
    "drayage": ("400003", "500006", "10"),
    "pickup": ("400003", "500006", "10"),
    "repair": ("400004", "500003", "10"),
    "customs": ("400005", "500005", None),
    "demurrage": ("400006", "500007", None),
    "vanning": ("400007", "500004", "10"),
    "box_cutting": ("400007", "500004", "10"),
    "parking": (None, None, "10"),
}


def _account(env, company, code):
    if not code:
        return env["account.account"]
    return env["account.account"].with_company(company).search(
        [("code", "=", code), *env["account.account"]._check_company_domain(company)], limit=1)


def _tax(env, company, type_tax_use, amount):
    return env["account.tax"].search([
        ("type_tax_use", "=", type_tax_use), ("amount", "=", amount), ("amount_type", "=", "percent"),
        ("price_include", "=", False), *env["account.tax"]._check_company_domain(company)], limit=1)


def post_init_hook(env):
    env["account.move"]._ufi_portal_by_invitation()
    env["res.users"]._ufi_default_operator()
    env["res.users"].with_context(active_test=False).search([])._ufi_set_home()
    templates = env["product.template"].search([("ufi_service_type", "!=", False)])
    for company in env["res.company"].search([]):
        sale10 = _tax(env, company, "sale", 10)
        purchase10 = _tax(env, company, "purchase", 10)
        for tmpl in templates:
            income_code, cost_code, tax_rule = ACCOUNT_MAP.get(tmpl.ufi_service_type, (None, None, None))
            tmpl_c = tmpl.with_company(company)
            vals = {}
            income = _account(env, company, income_code)
            cost = _account(env, company, cost_code)
            if income:
                vals["property_account_income_id"] = income.id
            if cost:
                vals["property_account_expense_id"] = cost.id
            if vals:
                tmpl_c.write(vals)
            other_taxes = tmpl.taxes_id.filtered(lambda t: t.company_id != company)
            other_supplier = tmpl.supplier_taxes_id.filtered(lambda t: t.company_id != company)
            if tax_rule == "export0":
                tmpl.taxes_id = other_taxes
            elif tax_rule == "10" and sale10:
                tmpl.taxes_id = other_taxes | sale10
            if tax_rule != "export0" and purchase10:
                tmpl.supplier_taxes_id = other_supplier | purchase10
            _logger.info("UFI: product %s set for %s (income %s, cost %s)", tmpl.name, company.name,
                         income.code if income else "-", cost.code if cost else "-")
