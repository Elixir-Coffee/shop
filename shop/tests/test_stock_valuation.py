import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import flt

from shop.api import inventory, products, variants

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

	def test_set_stock_on_an_item_with_no_cost_is_refused_by_erpnext(self):
		created = products.create_product(product_name="Uncosted Lamp", price=500)

		# ERPNext refuses at submit; a real request rolls the whole call back.
		with self.assertRaisesRegex(frappe.ValidationError, "Valuation Rate required"):
			inventory.set_stock(created["item"], 5)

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
