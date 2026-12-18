"""Default accounting rules given to the AI. They can be edited on the Settings page."""

DEFAULT_RULES = """\
Company: UFI Co., Ltd. (UFI Shipping), a Japanese freight forwarder (ocean freight, vanning, yard, pre-export
vehicle inspection, inland transport). Currency JPY. Taxes in Odoo: "10% Purchase" (bills) and "10% Sales" (invoices).

Document types
- A supplier invoice / bill addressed to UFI -> in_invoice (Vendor Bill).
- A supplier credit note / refund -> in_refund.
- A shop or cash receipt with no proper supplier invoice -> in_receipt (Purchase Receipt). Leave the partner empty
  and put the purchaser and any notes in the line description.
- An invoice issued BY UFI to a customer -> out_invoice. A credit note issued by UFI -> out_refund.

Dates
- Bill date = accounting date. Use the invoice date printed on the document.

Accounts (codes)
- Income: 400001 Ocean Freight (incl. seal fee, documentation fee, THC), 400002 Vehicle Inspection (incl. handling),
  400003 Inland Transportation (drayage), 400004 Repair & Maintenance, 400005 Customs Clearance, 400006 Demurrage,
  400007 Container Service (vanning, box cutting).
- Direct costs: 500001 Ocean Freight (Maersk, JAAFLOGI), 500002 Vehicle Inspection (EAA, M3LOGI, QISJ, incl.
  management fees 管理費), 500003 Repair of customer vehicles, 500004 Container Service (seals, THC, wire rope,
  loading labour), 500005 Customs Service (documentation and customs fees), 500006 Inland Transportation (fuel for
  auction-to-yard trips, tolls, M3 "other charges"), 500007 Penalty & Surcharge (late fees, fines).
- Expenses: 600001 Fuel, 600002 IT, 600003 Office, 600004 MISC, 600005 Entertainment, 600007 Consumables (gas),
  600008 Employee Pension & Insurance, 600009 Legal & Professional Fees, 600010 Spare & Repair (UFI's own trucks,
  trailers, excavator, shaken), 611000 Purchase of Equipments, 612000 Rent, 620000 Bank Fees, 630000 Salary.
- Furniture or equipment over JPY 100,000 per item -> 151000 Fixed Asset.

Tax
- Export ocean freight is tax-free (no tax).
- Documentation fees, vanning, handling and drayage are taxable at 10%.
- Inspection fees on UFI's own invoices are not taxed; handling is.
- EAA bills: prices are tax-inclusive (base = inclusive / 1.1). The EAA management fee (管理費) has no tax.
- If a line shows 非課税 or 不課税 or 対象外 it has no tax. 10% 対象 lines get the 10% tax.

Lines
- Split the document into separate lines whenever parts of it go to different accounts or different taxes.
- Copy amounts exactly as printed. Never round or guess an amount. If a number cannot be read, say so in warnings.

Vendors that are easy to confuse
- M3LOGI Co., Ltd. and QISJ (Quality Inspection Services Inc.) are different companies. M3LOGI invoice numbers look
  like INV-...; QISJ invoice numbers look like UG/....
"""
