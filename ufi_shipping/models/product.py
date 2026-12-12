from odoo import fields, models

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


class ProductTemplate(models.Model):
    _inherit = "product.template"

    ufi_service_type = fields.Selection(SERVICE_TYPES, "UFI service",
                                        help="Shared UFI service product. It holds only the income account, "
                                             "cost account and tax. The price is typed on the booking, trip "
                                             "or job, never on the product.")
    ufi_container_size = fields.Selection(
        [("20", "20ft"), ("40", "40ft"), ("40hc", "40ft HC")], "Container size",
        help="For ocean freight products: which container size this product is used for.")
