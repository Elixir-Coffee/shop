import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import flt

from shop import demo
from shop.api import inventory, products, variants
from shop.tests.demo_data import uses_demo_data

OPTIONS = [{"attribute": "Size", "values": ["Small", "Large"]}]


def bin_rate(item_code: str) -> float:
	warehouse = frappe.get_cached_doc("Shop Settings").default_warehouse
	return flt(frappe.db.get_value("Bin", {"item_code": item_code, "warehouse": warehouse}, "valuation_rate"))


def reconciliations(item_code: str) -> list:
	return frappe.get_all(
		"Stock Reconciliation Item",
		filters={"item_code": item_code, "docstatus": 1},
		fields=["parent", "valuation_rate", "qty"],
		order_by="creation desc",
	)


class TestStockValuation(IntegrationTestCase):
	"""The shop never makes up a stock cost: ERPNext decides it (framework#436)."""

	def test_set_stock_keeps_the_items_own_cost(self):
		created = products.create_product(
			product_name="Cost Kept Lamp", price=500, opening_stock=2, valuation_rate=37
		)

		inventory.set_stock(created["item"], 12)

		self.assertEqual(flt(reconciliations(created["item"])[0].valuation_rate), 37)
		self.assertEqual(bin_rate(created["item"]), 37)

	def test_set_stock_on_an_item_with_no_cost_asks_for_one(self):
		"""framework#439 S1: an uncosted item is refused with the named CostNeededError (in
		ERPNext's words), and the same call with a cost per unit posts at that cost."""
		created = products.create_product(product_name="Uncosted Lamp", price=500)

		with self.assertRaisesRegex(inventory.CostNeededError, "Valuation Rate required"):
			inventory.set_stock(created["item"], 5)

		inventory.set_stock(created["item"], 5, valuation_rate=42)

		self.assertEqual(
			[(flt(r.qty), flt(r.valuation_rate)) for r in reconciliations(created["item"])], [(5, 42)]
		)
		self.assertEqual(bin_rate(created["item"]), 42)

	def test_a_zero_cost_item_asks_again_and_takes_a_deliberate_zero(self):
		"""Sequence B: the item's recorded rate is 0, so ERPNext's fallbacks never run."""
		created = products.create_product(
			product_name="Zero Cost Lamp", price=500, opening_stock=1, valuation_rate=0
		)

		with self.assertRaises(inventory.CostNeededError):
			inventory.set_stock(created["item"], 10)

		inventory.set_stock(created["item"], 10, valuation_rate=0)
		self.assertEqual(flt(reconciliations(created["item"])[0].qty), 10)

	def test_a_cost_is_refused_on_an_item_that_has_one(self):
		"""The shop does not revalue stock: a costed item keeps ERPNext's rate."""
		created = products.create_product(
			product_name="Costed Lamp Revalue", price=500, opening_stock=2, valuation_rate=37
		)

		with self.assertRaisesRegex(frappe.ValidationError, "already has a cost"):
			inventory.set_stock(created["item"], 12, valuation_rate=99)
		self.assertEqual(bin_rate(created["item"]), 37)

	def test_a_negative_cost_is_refused(self):
		created = products.create_product(product_name="Negative Cost Lamp", price=500)

		with self.assertRaisesRegex(frappe.ValidationError, "cannot be negative"):
			inventory.set_stock(created["item"], 5, valuation_rate=-1)

	def test_a_generated_variant_asks_for_a_cost_and_takes_it(self):
		"""Sequence C: variants generated without opening stock have no cost."""
		result = variants.create_variant_product(
			product_name="Uncosted Variant Mug", options=OPTIONS, price=700
		)
		code = result["variants"][0]["item_code"]

		with self.assertRaises(inventory.CostNeededError):
			variants.update_variant(code, stock=4)

		variants.update_variant(code, stock=4, valuation_rate=19)
		self.assertEqual(bin_rate(code), 19)

	def test_opening_stock_needs_a_cost(self):
		with self.assertRaisesRegex(frappe.ValidationError, "Valuation Rate is mandatory"):
			products.create_product(product_name="No Cost Opening Lamp", price=500, opening_stock=3)

		self.assertFalse(frappe.db.exists("Item", {"item_name": "No Cost Opening Lamp"}))

	def test_opening_stock_is_posted_at_the_given_cost(self):
		created = products.create_product(
			product_name="Opening Cost Lamp", price=500, opening_stock=3, valuation_rate=41
		)

		rows = reconciliations(created["item"])
		self.assertEqual([(flt(r.qty), flt(r.valuation_rate)) for r in rows], [(3, 41)])
		self.assertEqual(
			frappe.db.get_value("Stock Reconciliation", rows[0].parent, "purpose"), "Opening Stock"
		)
		self.assertEqual(bin_rate(created["item"]), 41)

	def test_a_zero_cost_is_allowed_when_entered(self):
		created = products.create_product(
			product_name="Free Sample Lamp", price=500, opening_stock=1, valuation_rate=0
		)

		self.assertEqual(flt(reconciliations(created["item"])[0].qty), 1)

	def test_variant_opening_stock_is_posted_at_the_given_cost(self):
		result = variants.create_variant_product(
			product_name="Costed Variant Tee", options=OPTIONS, price=700, opening_stock=2, valuation_rate=53
		)

		codes = [row["item_code"] for row in result["variants"]]
		self.assertEqual(len(codes), 2)
		for code in codes:
			self.assertEqual(bin_rate(code), 53)

	def test_variant_opening_stock_needs_a_cost(self):
		with self.assertRaisesRegex(frappe.ValidationError, "Valuation Rate is mandatory"):
			variants.create_variant_product(
				product_name="Uncosted Variant Tee", options=OPTIONS, price=700, opening_stock=2
			)


def post_like_the_old_shop(item_code: str, qty: float, rate: float) -> None:
	"""The two ledger rows the pre-#436 shop wrote: a reconciliation and a Material Receipt."""
	settings = frappe.get_cached_doc("Shop Settings")
	frappe.get_doc(
		{
			"doctype": "Stock Entry",
			"stock_entry_type": "Material Receipt",
			"company": settings.company,
			"items": [
				{
					"item_code": item_code,
					"qty": qty,
					"t_warehouse": settings.default_warehouse,
					"basic_rate": rate,
					"allow_zero_valuation_rate": 1,
				}
			],
		}
	).submit()
	frappe.get_doc(
		{
			"doctype": "Stock Reconciliation",
			"company": settings.company,
			"purpose": "Stock Reconciliation",
			"items": [
				{
					"item_code": item_code,
					"warehouse": settings.default_warehouse,
					"qty": qty + 1,
					"valuation_rate": rate,
				}
			],
		}
	).submit()


def make_user(email: str, roles: list[str]) -> str:
	if not frappe.db.exists("User", email):
		frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": "Stock Valuation Test",
				"send_welcome_email": 0,
				"roles": [{"role": role} for role in roles],
			}
		).insert(ignore_permissions=True)
	return email


def delete_user(email: str) -> None:
	frappe.set_user("Administrator")
	for contact in frappe.get_all("Contact", filters={"email_id": email}, pluck="name"):
		frappe.delete_doc("Contact", contact, force=True, ignore_permissions=True)
	if frappe.db.exists("User", email):
		frappe.delete_doc("User", email, force=True, ignore_permissions=True)


def standard_cost_product(name: str) -> str:
	"""A throwaway shop item valued at Standard Cost, with no Item Standard Cost yet."""
	from erpnext.stock.utils import clear_valuation_method_cache

	item_code = products.create_product(product_name=name, price=500)["item"]
	item = frappe.get_doc("Item", item_code)
	item.valuation_method = "Standard Cost"
	item.save()
	clear_valuation_method_cache()
	return item_code


def standard_costs(item_code: str) -> list:
	return frappe.get_all(
		"Item Standard Cost",
		filters={"item_code": item_code, "docstatus": 1},
		pluck="standard_rate",
		order_by="creation",
	)


class TestStandardCostStock(IntegrationTestCase):
	"""Re-review finding 2 (framework#439): a Standard Cost item is stocked the way ERPNext's
	Stock Reconciliation form stocks it, not refused with a plain error before the cost dialog."""

	def test_a_new_standard_cost_item_asks_for_its_opening_cost_and_takes_it(self):
		item_code = standard_cost_product("Standard Cost Opening Lamp")

		with self.assertRaisesRegex(inventory.CostNeededError, "opening Standard Cost"):
			inventory.set_stock(item_code, 5)
		with self.assertRaises(inventory.CostNeededError):
			inventory.set_stock(item_code, 5, valuation_rate=0)
		self.assertFalse(frappe.db.exists("Stock Reconciliation Item", {"item_code": item_code}))

		inventory.set_stock(item_code, 5, valuation_rate=42)

		self.assertEqual(bin_rate(item_code), 42)
		self.assertEqual([flt(r) for r in standard_costs(item_code)], [42])

	def test_a_standard_cost_set_in_erpnext_is_used_for_the_first_stock(self):
		"""The standard was set in ERPNext (Item Standard Cost) and the item has never been
		stocked: no balance rate, no ledger row. ERPNext supplies the standard rate itself, so
		the shop neither asks for a cost nor takes one that would set a new standard."""
		item_code = standard_cost_product("Standard Cost Set In ERP Lamp")
		isc = frappe.new_doc("Item Standard Cost")
		isc.item_code = item_code
		isc.company = frappe.get_cached_doc("Shop Settings").company
		isc.effective_date = frappe.utils.add_days(frappe.utils.nowdate(), -1)
		isc.standard_rate = 42
		isc.insert()
		isc.submit()

		inventory.set_stock(item_code, 7)

		self.assertEqual(bin_rate(item_code), 42)
		self.assertEqual(flt(reconciliations(item_code)[0].qty), 7)
		with self.assertRaisesRegex(frappe.ValidationError, "already has a cost"):
			inventory.set_stock(item_code, 9, valuation_rate=99)
		self.assertEqual([flt(r) for r in standard_costs(item_code)], [42])

	def test_a_shop_manager_who_cannot_set_a_standard_cost_is_told_before_any_entry(self):
		item_code = standard_cost_product("Standard Cost No Rights Lamp")
		user = make_user("standard-cost-shop-manager@example.test", ["Shop Manager"])
		self.addCleanup(delete_user, user)
		frappe.set_user(user)
		try:
			with self.assertRaisesRegex(frappe.PermissionError, "Item Standard Cost"):
				inventory.set_stock(item_code, 5, valuation_rate=42)
		finally:
			frappe.set_user("Administrator")
		self.assertFalse(frappe.db.exists("Stock Reconciliation Item", {"item_code": item_code}))

	def test_a_user_who_may_create_but_not_submit_a_standard_cost_is_told_before_any_entry(self):
		"""rereview2 Minor 1 (framework#444): ERPNext submits the Item Standard Cost too, so a
		role with create but not submit must be told up front, not refused mid-posting.
		Mutation: check only `create` -> this reddens."""
		from unittest.mock import patch

		item_code = standard_cost_product("Standard Cost No Submit Lamp")
		real = frappe.has_permission

		def no_standard_cost_submit(doctype=None, ptype="read", *args, **kwargs):
			if doctype == "Item Standard Cost" and ptype == "submit":
				return False
			return real(doctype, ptype, *args, **kwargs)

		with patch("frappe.has_permission", no_standard_cost_submit):
			with self.assertRaisesRegex(frappe.PermissionError, "create and submit an Item Standard Cost"):
				inventory.set_stock(item_code, 5, valuation_rate=42)
		self.assertFalse(frappe.db.exists("Stock Reconciliation Item", {"item_code": item_code}))


class TestInventedCosts(IntegrationTestCase):
	"""framework#439 S2: a read-only list of the costs the old 60% rule invented."""

	def test_lists_rows_costed_at_sixty_percent_of_the_price(self):
		old = products.create_product(product_name="Old Rule Lamp", price=500)
		post_like_the_old_shop(old["item"], 3, 500 * 0.6)
		costed = products.create_product(
			product_name="Honest Cost Lamp", price=500, opening_stock=2, valuation_rate=37
		)
		inventory.set_stock(costed["item"], 6)

		rows = inventory.invented_costs()

		mine = [(r["doctype"], r["rate"], r["reason"]) for r in rows if r["item_code"] == old["item"]]
		# ERPNext zeroed the old Material Receipt's rate (allow_zero_valuation_rate).
		self.assertEqual(
			sorted(mine),
			[("Stock Entry", 0, "zero cost"), ("Stock Reconciliation", 300, "60% of price")],
		)
		self.assertEqual({r["current_rate"] for r in rows if r["item_code"] == old["item"]}, {300})
		self.assertNotIn(costed["item"], {r["item_code"] for r in rows})

	def test_the_desk_report_lists_the_flagged_rows(self):
		"""Finding 1 of the re-review: the list has a Desk screen, Shop Invented Costs."""
		from shop.shop.report.shop_invented_costs.shop_invented_costs import execute

		old = products.create_product(product_name="Old Rule Report Lamp", price=500)
		post_like_the_old_shop(old["item"], 3, 500 * 0.6)
		warehouse = frappe.get_cached_doc("Shop Settings").default_warehouse

		columns, data = execute({})

		self.assertIn("voucher_no", {c["fieldname"] for c in columns})
		mine = sorted(
			(r["voucher_type"], r["warehouse"], r["rate"], r["reason"], r["current_rate"])
			for r in data
			if r["item_code"] == old["item"]
		)
		self.assertEqual(
			mine,
			[
				("Stock Entry", warehouse, 0, "zero cost", 300),
				("Stock Reconciliation", warehouse, 300, "60% of price", 300),
			],
		)
		self.assertTrue(all(r["voucher_no"] for r in data))

	def test_the_desk_report_refuses_a_role_without_shop_manager(self):
		from shop.shop.report.shop_invented_costs.shop_invented_costs import execute

		user = make_user("invented-costs-stock-user@example.test", ["Stock User"])
		self.addCleanup(delete_user, user)
		frappe.set_user(user)
		try:
			with self.assertRaises(frappe.PermissionError):
				execute({})
		finally:
			frappe.set_user("Administrator")

	def test_the_desk_report_is_for_shop_and_system_managers(self):
		"""The Report record's roles, and the ref doctype grants them report access (Desk opens it)."""
		report = frappe.get_file_json(
			frappe.get_app_path("shop", "shop", "report", "shop_invented_costs", "shop_invented_costs.json")
		)
		roles = {row["role"] for row in report["roles"]}
		self.assertEqual(roles, {"Shop Manager", "System Manager"})
		meta = frappe.get_meta(report["ref_doctype"])
		for role in roles:
			self.assertTrue(
				any(p.role == role and p.report for p in meta.permissions), f"{role} lacks report access"
			)

	def test_is_for_shop_managers_only(self):
		frappe.set_user("Guest")
		try:
			with self.assertRaises(frappe.PermissionError):
				inventory.invented_costs()
		finally:
			frappe.set_user("Administrator")


@uses_demo_data
class TestDemoStockReset(IntegrationTestCase):
	def test_reset_restores_zero_cost_demo_stock(self):
		"""The demo's stock is received at zero cost, so a reset after a sale must keep
		working now that set_stock asks for a cost on such an item (framework#439)."""
		item_code = next(
			code for code in demo.stockable_item_codes(demo.PRODUCTS[0]) if code not in demo.OUT_OF_STOCK
		)
		inventory.set_stock(item_code, demo.STOCK_QTY - 1, valuation_rate=0)

		demo.reset_stock()

		self.assertEqual(frappe.db.get_value("Bin", {"item_code": item_code}, "actual_qty"), demo.STOCK_QTY)
