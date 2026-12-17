from odoo import api, fields, models

SERVICE_TYPES = [
    ("freight", "Ocean freight"),
    ("roro_freight", "RoRo freight"),
    ("doc_fee", "Documentation fee"),
    ("seal_fee", "Seal fee"),
    ("inspection", "Inspection"),
    ("transport", "Transport"),
    ("drayage", "Drayage"),
    ("pickup", "Auction pickup"),
    ("repair", "Repair"),
    ("customs", "Customs clearance"),
    ("demurrage", "Demurrage"),
    ("vanning", "Vanning"),
    ("box_cutting", "Box cutting"),
    ("parking", "Parking"),
]


# Where the usual price of a service is used. The others get their price somewhere else.
PRICE_USE = {
    "inspection": "Every new inspection", "transport": "Each car on a truck trip", "pickup": "Each car on an auction pickup",
    "drayage": "Every new drayage trip", "vanning": "Each new customer on a booking, per car",
    "doc_fee": "Each new customer on a booking",
}
PRICE_ELSEWHERE = {
    "freight": "Typed per customer on the booking (see Freight rates)", "roro_freight": "Typed per customer on the booking",
    "parking": "Set in Configuration, or on the customer", "repair": "Typed on the repair job",
    "demurrage": "Daily rate on the booking",
}


class ProductTemplate(models.Model):
    _inherit = "product.template"

    ufi_service_type = fields.Selection(SERVICE_TYPES, "UFI service",
                                        help="Shared UFI service product. It holds only the income account, "
                                             "cost account and tax. The sales price and cost are the usual "
                                             "ones: they fill in new work, where they can be changed.")
    ufi_container_size = fields.Selection(
        [("20", "20ft"), ("40", "40ft"), ("40hc", "40ft HC")], "Container size",
        help="For ocean freight products: which container size this product is used for.")

    ufi_price_use = fields.Char(compute="_compute_ufi_price_use")
    ufi_price_fills = fields.Boolean(compute="_compute_ufi_price_use")

    @api.depends("ufi_service_type")
    def _compute_ufi_price_use(self):
        for rec in self:
            rec.ufi_price_fills = rec.ufi_service_type in PRICE_USE
            rec.ufi_price_use = PRICE_USE.get(rec.ufi_service_type) or PRICE_ELSEWHERE.get(
                rec.ufi_service_type, "Typed on the line to invoice")
