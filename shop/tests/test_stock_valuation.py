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
		with self.assertRaises(frappe.ValidationError):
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
