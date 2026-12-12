from odoo import fields, models, tools


class UfiProfitReport(models.Model):
    """Revenue, cost of sales and gross profit per booking, container and car (P1.6),
    read from posted invoice and bill lines that carry a booking or a car."""
    _name = "ufi.profit.report"
    _description = "Profit per booking and car"
    _auto = False
    _order = "date desc"

    date = fields.Date(readonly=True)
    move_id = fields.Many2one("account.move", "Entry", readonly=True)
    account_id = fields.Many2one("account.account", "Account", readonly=True)
    booking_id = fields.Many2one("ufi.booking", "Booking", readonly=True)
    vehicle_id = fields.Many2one("ufi.vehicle", "Car", readonly=True)
    trip_id = fields.Many2one("ufi.trip", "Trip", readonly=True)
    customer_id = fields.Many2one("res.partner", "Customer", readonly=True)
    company_id = fields.Many2one("res.company", readonly=True)
    currency_id = fields.Many2one("res.currency", readonly=True)
    revenue = fields.Monetary(readonly=True, currency_field="currency_id")
    cost = fields.Monetary("Cost of sales", readonly=True, currency_field="currency_id")
    profit = fields.Monetary("Gross profit", readonly=True, currency_field="currency_id")

    def init(self):
        tools.drop_view_if_exists(self.env.cr, self._table)
        self.env.cr.execute(f"""
            CREATE OR REPLACE VIEW {self._table} AS (
                SELECT aml.id AS id,
                       aml.date AS date,
                       aml.move_id AS move_id,
                       aml.account_id AS account_id,
                       aml.ufi_booking_id AS booking_id,
                       aml.ufi_vehicle_id AS vehicle_id,
                       aml.ufi_trip_id AS trip_id,
                       COALESCE(v.partner_id, CASE WHEN am.move_type IN ('out_invoice', 'out_refund')
                                                   THEN am.partner_id END) AS customer_id,
                       aml.company_id AS company_id,
                       aml.company_currency_id AS currency_id,
                       CASE WHEN aa.account_type IN ('income', 'income_other') THEN -aml.balance ELSE 0 END AS revenue,
                       CASE WHEN aa.account_type IN ('expense_direct_cost', 'expense') THEN aml.balance ELSE 0 END AS cost,
                       CASE WHEN aa.account_type IN ('income', 'income_other') THEN -aml.balance
                            WHEN aa.account_type IN ('expense_direct_cost', 'expense') THEN -aml.balance
                            ELSE 0 END AS profit
                  FROM account_move_line aml
                  JOIN account_move am ON am.id = aml.move_id
                  JOIN account_account aa ON aa.id = aml.account_id
             LEFT JOIN ufi_vehicle v ON v.id = aml.ufi_vehicle_id
                 WHERE am.state = 'posted'
                   AND (aml.ufi_booking_id IS NOT NULL OR aml.ufi_vehicle_id IS NOT NULL OR aml.ufi_trip_id IS NOT NULL)
                   AND aa.account_type IN ('income', 'income_other', 'expense_direct_cost', 'expense')
            )
        """)
