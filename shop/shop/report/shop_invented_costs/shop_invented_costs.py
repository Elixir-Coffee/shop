"""Stock costs the shop invented by rule before framework#436, listed for correction (framework#439).

Read-only. The rows come from `shop.api.inventory.invented_costs`, which also refuses anyone
who is not a Shop Manager or System Manager; this report adds no query and changes no data.
Operator decision: list now, correct later in ERPNext with a Stock Reconciliation.
"""

import frappe
from frappe import _
from frappe.utils import flt


def execute(filters: dict | None = None) -> tuple[list[dict], list[dict]]:
	from shop.api.inventory import invented_costs

	rows = invented_costs()
	company = frappe.get_cached_doc("Shop Settings").company
	currency = frappe.get_cached_value("Company", company, "default_currency")
	data = [
		{
			"posting_date": row["posting_date"],
			"item_code": row["item_code"],
			"label": row["label"],
			"warehouse": row["warehouse"],
			"voucher_type": row["doctype"],
			"voucher_no": row["document"],
			"qty": flt(row["qty"]),
			"rate": row["rate"],
			"price": row["price"],
			"current_rate": row["current_rate"],
			"reason": row["reason"],
			"currency": currency,
		}
		for row in rows
	]
	return columns(), data


def columns() -> list[dict]:
	return [
		{"fieldname": "posting_date", "label": _("Posting Date"), "fieldtype": "Date", "width": 110},
		{"fieldname": "item_code", "label": _("Item"), "fieldtype": "Link", "options": "Item", "width": 160},
		{"fieldname": "label", "label": _("Product"), "fieldtype": "Data", "width": 200},
		{
			"fieldname": "warehouse",
			"label": _("Warehouse"),
			"fieldtype": "Link",
			"options": "Warehouse",
			"width": 160,
		},
		{
			"fieldname": "voucher_type",
			"label": _("Voucher Type"),
			"fieldtype": "Link",
			"options": "DocType",
			"width": 150,
		},
		{
			"fieldname": "voucher_no",
			"label": _("Voucher"),
			"fieldtype": "Dynamic Link",
			"options": "voucher_type",
			"width": 170,
		},
		{"fieldname": "qty", "label": _("Qty"), "fieldtype": "Float", "width": 80},
		{
			"fieldname": "rate",
			"label": _("Cost Posted"),
			"fieldtype": "Currency",
			"options": "currency",
			"width": 120,
		},
		{
			"fieldname": "price",
			"label": _("Shop Price Now"),
			"fieldtype": "Currency",
			"options": "currency",
			"width": 120,
		},
		{
			"fieldname": "current_rate",
			"label": _("Valuation Rate Now"),
			"fieldtype": "Currency",
			"options": "currency",
			"width": 140,
		},
		{"fieldname": "reason", "label": _("Why Flagged"), "fieldtype": "Data", "width": 120},
		{
			"fieldname": "currency",
			"label": _("Currency"),
			"fieldtype": "Link",
			"options": "Currency",
			"hidden": 1,
		},
	]
