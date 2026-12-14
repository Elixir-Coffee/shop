import frappe
from frappe import _
from frappe.utils import cint, flt

from shop.api import only_managers

LOW_STOCK_DEFAULT = 5


@frappe.whitelist()
def get_inventory(search: str | None = None, low_only: bool = False, start: int = 0, limit: int = 50) -> dict:
	only_managers()
	settings = frappe.get_cached_doc("Shop Settings")
	threshold = cint(settings.get("low_stock_threshold")) or LOW_STOCK_DEFAULT
	rows = tracked_items(search)
	relabel_variants(rows)
	quantities = stock_map([row["item_code"] for row in rows], settings.default_warehouse)
	for row in rows:
		row["stock"] = quantities.get(row["item_code"], 0)
		row["low"] = row["stock"] <= threshold
	if low_only:
		rows = [row for row in rows if row["low"]]
	start, limit = cint(start), min(cint(limit) or 50, 200)
	return {
		"items": rows[start : start + limit],
		"total": len(rows),
		"low_count": len([row for row in rows if row["low"]]),
		"threshold": threshold,
		"warehouse": warehouse_label(settings.default_warehouse),
	}


def relabel_variants(rows: list[dict]) -> None:
	from shop.api.products import display_names

	names = display_names([row["item_code"] for row in rows])
	for row in rows:
		row["label"] = names.get(row["item_code"], row["label"])


def warehouse_label(warehouse: str | None) -> str | None:
	if not warehouse:
		return warehouse
	return frappe.db.get_value("Warehouse", warehouse, "warehouse_name") or warehouse


def tracked_items(search: str | None) -> list[dict]:
	products = frappe.get_all(
		"Shop Product", fields=["name", "product_name", "item", "has_variants"], order_by="product_name"
	)
	rows = []
	for product in products:
		if product.has_variants:
			for variant in frappe.get_all(
				"Item", filters={"variant_of": product.item}, fields=["name", "item_name"]
			):
				rows.append(
					{
						"item_code": variant.name,
						"label": variant.item_name,
						"product": product.name,
						"product_name": product.product_name,
					}
				)
		else:
			rows.append(
				{
					"item_code": product.item,
					"label": product.product_name,
					"product": product.name,
					"product_name": product.product_name,
				}
			)
	if search:
		term = search.strip().lower()
		rows = [row for row in rows if term in row["label"].lower() or term in row["item_code"].lower()]
	return rows


def stock_map(item_codes: list[str], warehouse: str) -> dict:
	if not item_codes:
		return {}
	rows = frappe.get_all(
		"Bin",
		filters={"item_code": ["in", item_codes], "warehouse": warehouse},
		fields=["item_code", "actual_qty"],
	)
	return {row.item_code: row.actual_qty for row in rows}


class CostNeededError(frappe.ValidationError):
	"""ERPNext holds no usable cost for the item, so Set stock needs the cost per unit."""


@frappe.whitelist(methods=["POST"])
def set_stock(item_code: str, qty: float, valuation_rate: float | None = None) -> dict:
	"""Reconcile an item to an exact quantity at the cost ERPNext already holds for it.

	No valuation rate is sent while ERPNext holds a usable one, so the item keeps its
	cost (framework#436). An item ERPNext has no usable cost for (never costed, costed
	at 0, a generated variant) raises `CostNeededError` with ERPNext's own words, and
	the caller sends the cost per unit the manager enters, as the opening-stock path
	does (`require_cost`, framework#439). A cost is refused on an item that has one:
	the shop does not revalue stock.
	"""
	from shop.api.products import has_cost, require_cost

	only_managers()
	require_cost(0, valuation_rate)
	settings = frappe.get_cached_doc("Shop Settings")
	reconciliation = frappe.get_doc(
		{
			"doctype": "Stock Reconciliation",
			"company": settings.company,
			"purpose": "Stock Reconciliation",
			"items": [
				{
					"item_code": item_code,
					"warehouse": settings.default_warehouse,
					"qty": flt(qty),
				}
			],
		}
	)
	reconciliation.flags.ignore_permissions = True
	row = reconciliation.items[0]
	if standard_cost_opening(settings.company, row, valuation_rate):
		reconciliation.insert(ignore_permissions=True)
		reconciliation.submit()
		return {"item_code": item_code, "stock": flt(qty)}
	reconciliation.insert(ignore_permissions=True)
	needed = needs_cost(reconciliation, row)
	if needed and not has_cost(valuation_rate):
		frappe.throw(
			_("Valuation Rate required for Item {0}. Enter what one unit cost you.").format(item_code),
			CostNeededError,
			title=_("Cost per unit needed"),
		)
	if has_cost(valuation_rate):
		if not needed:
			frappe.throw(
				_("{0} already has a cost in ERPNext; the shop keeps it. Change it in ERPNext.").format(
					item_code
				)
			)
		row.valuation_rate = flt(valuation_rate)
		row.allow_zero_valuation_rate = 1 if flt(valuation_rate) == 0 else 0
		reconciliation.save(ignore_permissions=True)
	reconciliation.submit()
	return {"item_code": item_code, "stock": flt(qty)}


def standard_cost_opening(company: str, row, valuation_rate: float | None) -> bool:
	"""Prepare a Standard Cost row before insert, the way ERPNext requires it.

	ERPNext refuses a Standard Cost row in `validate_standard_cost_items`, before any fallback
	runs, unless the item already has an Item Standard Cost or the row carries a rate above 0;
	that rate then becomes the item's opening standard cost at submit (framework#439).
	- With an Item Standard Cost, ERPNext supplies the rate itself: `remove_items_with_no_change`
	  fills a blank row from `_get_stock_balance_for` with the company (the balance rate, else
	  the standard rate). The row is left blank so the shop never sets a new standard. Returns False.
	- Without one, the entered cost is the opening standard cost: refused with `CostNeededError`
	  when absent or not above 0, and refused up front when the user may not create and
	  submit the Item Standard Cost that ERPNext's submit makes. Returns True.
	"""
	from erpnext.stock.doctype.item_standard_cost.item_standard_cost import has_item_standard_cost
	from erpnext.stock.doctype.stock_reconciliation.stock_reconciliation import is_standard_cost_item

	if not is_standard_cost_item(row.item_code, company):
		return False
	if has_item_standard_cost(row.item_code, company):
		return False
	# ERPNext's submit inserts AND submits the Item Standard Cost as this user (framework#444).
	if not all(frappe.has_permission("Item Standard Cost", ptype) for ptype in ("create", "submit")):
		frappe.throw(
			_(
				"{0} is valued at Standard Cost and has none yet. Ask someone who can create and "
				"submit an Item Standard Cost in ERPNext to set it first."
			).format(row.item_code),
			frappe.PermissionError,
			title=_("Standard Cost needed"),
		)
	if flt(valuation_rate) <= 0:
		frappe.throw(
			_(
				"Enter a Valuation Rate for Item {0} to set up its opening Standard Cost. "
				"Enter what one unit cost you, above 0."
			).format(row.item_code),
			CostNeededError,
			title=_("Cost per unit needed"),
		)
	row.valuation_rate = flt(valuation_rate)
	return True


def needs_cost(reconciliation, row) -> bool:
	"""Whether ERPNext would refuse this row for want of a valuation rate.

	`validate` has already run ERPNext's own fallbacks (stock balance, a buying price,
	Item.valuation_rate). This finishes the chain the way `update_stock_ledger` does at
	submit: the previous ledger entry's rate when the row still has none, then its
	"Valuation Rate required" rule.
	"""
	from erpnext.stock.stock_ledger import get_previous_sle

	rate = row.valuation_rate
	if rate in ("", None):
		previous = get_previous_sle(
			{
				"item_code": row.item_code,
				"warehouse": row.warehouse,
				"posting_date": reconciliation.posting_date,
				"posting_time": reconciliation.posting_time,
			}
		)
		rate = (previous or {}).get("valuation_rate", 0)
	return bool(flt(row.qty)) and not flt(rate) and not row.allow_zero_valuation_rate


# The share of the selling price the shop used to post as a stock cost, until framework#436.
OLD_COST_SHARE = 0.6
# Half a cent: the old code stored price x 0.6 unrounded, ERPNext rounds it to the field.
MATCH_TOLERANCE = 0.005


@frappe.whitelist()
def invented_costs() -> list[dict]:
	"""Ledger rows the shop costed by rule, not by a real cost, before framework#436. Read-only.

	Two old paths, found from `git show 8530db8^`:
	- `set_stock` posted a Stock Reconciliation at `price x 0.6` (`price` falling back to 1).
	  Listed when the rate matches 60% of the item's CURRENT shop price, so a row whose price
	  has changed since is missed, and a hand-entered cost that equals 60% of it is listed.
	- opening stock posted a Material Receipt at `basic_rate = price x 0.6` but with
	  `allow_zero_valuation_rate=1`, and ERPNext zeroes the rate of such a row
	  (`StockEntry._set_incoming_item_rate`), so it was costed at 0. Listed when a
	  shop item's Material Receipt row allows a zero rate and carries 0.

	ERPNext carries the last rate forward, so these stay until someone revalues them in ERPNext
	with a Stock Reconciliation (framework#439, operator decision: list now, correct later).
	"""
	only_managers()
	items = {row["item_code"]: row for row in tracked_items(None)}
	relabel_variants(list(items.values()))
	if not items:
		return []
	from shop.storefront.pricing import get_prices

	prices = {code: flt(price["rate"]) for code, price in get_prices(list(items)).items()}
	bins = {
		(row.item_code, row.warehouse): row.valuation_rate
		for row in frappe.get_all(
			"Bin",
			filters={"item_code": ["in", list(items)]},
			fields=["item_code", "warehouse", "valuation_rate"],
		)
	}
	found = []
	for row in _old_cost_candidates(list(items)):
		price = prices.get(row.item_code) or 0
		if row.doctype == "Stock Entry":
			if not row.allow_zero_valuation_rate or flt(row.rate):
				continue
			reason = "zero cost"
		else:
			invented = [OLD_COST_SHARE * (price or 1)]
			if not any(abs(flt(row.rate) - rate) < MATCH_TOLERANCE for rate in invented):
				continue
			reason = "60% of price"
		found.append(
			{
				"item_code": row.item_code,
				"label": items[row.item_code]["label"],
				"warehouse": row.warehouse,
				"doctype": row.doctype,
				"document": row.document,
				"posting_date": str(row.posting_date),
				"qty": flt(row.qty),
				"rate": flt(row.rate),
				"reason": reason,
				"price": price,
				"current_rate": flt(bins.get((row.item_code, row.warehouse))),
			}
		)
	return sorted(found, key=lambda r: (r["item_code"], r["posting_date"], r["document"]))


def _old_cost_candidates(item_codes: list[str]) -> list:
	"""Every submitted row the old code could have written: Stock Reconciliations with the
	"Stock Reconciliation" purpose, and Material Receipts, for the shop's items."""
	sr = frappe.qb.DocType("Stock Reconciliation")
	sri = frappe.qb.DocType("Stock Reconciliation Item")
	reconciliations = (
		frappe.qb.from_(sri)
		.join(sr)
		.on(sri.parent == sr.name)
		.select(
			sri.item_code,
			sri.warehouse,
			sr.name.as_("document"),
			sr.posting_date,
			sri.qty,
			sri.valuation_rate.as_("rate"),
		)
		.where((sr.docstatus == 1) & (sr.purpose == "Stock Reconciliation") & sri.item_code.isin(item_codes))
		.run(as_dict=True)
	)
	se = frappe.qb.DocType("Stock Entry")
	sed = frappe.qb.DocType("Stock Entry Detail")
	receipts = (
		frappe.qb.from_(sed)
		.join(se)
		.on(sed.parent == se.name)
		.select(
			sed.item_code,
			sed.t_warehouse.as_("warehouse"),
			se.name.as_("document"),
			se.posting_date,
			sed.qty,
			sed.basic_rate.as_("rate"),
			sed.allow_zero_valuation_rate,
		)
		.where((se.docstatus == 1) & (se.purpose == "Material Receipt") & sed.item_code.isin(item_codes))
		.run(as_dict=True)
	)
	for row in reconciliations:
		row["doctype"] = "Stock Reconciliation"
	for row in receipts:
		row["doctype"] = "Stock Entry"
	return reconciliations + receipts
