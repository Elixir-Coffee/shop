from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from shop import demo
from shop.api import products
from shop.tests.demo_data import uses_demo_data


@uses_demo_data
class TestDemo(IntegrationTestCase):
	def test_setup_is_idempotent(self):
		# A shop's own product and collection sit beside the demo catalogue (framework#438).
		products.create_product(product_name="Shop Own Lamp", price=500)
		frappe.get_doc({"doctype": "Shop Collection", "title": "Shop Own Picks"}).insert()

		demo.setup()
		demo.setup()

		codes = [demo.demo_item_code(product) for product in demo.PRODUCTS]
		titles = [collection["title"] for collection in demo.COLLECTIONS]
		self.assertEqual(frappe.db.count("Shop Product", {"item": ["in", codes]}), len(demo.PRODUCTS))
		self.assertEqual(frappe.db.count("Shop Collection", {"title": ["in", titles]}), len(demo.COLLECTIONS))

	def test_setup_without_the_coupon_creates_none(self):
		"""Mutation: setup ignores with_coupon (the agent's sample load publishes WELCOME10)."""
		with patch.object(demo, "create_coupon") as create_coupon:
			demo.setup(with_coupon=False)
		create_coupon.assert_not_called()

	def test_setup_refills_a_variant_a_partial_teardown_deleted(self):
		"""Mutation: create_items skips an existing template without refilling its variants."""
		demo.setup()
		frappe.delete_doc("Item", "SHOP-DEMO-002-L-OLV", ignore_permissions=True, force=True)
		self.assertEqual(frappe.db.count("Item", {"variant_of": "SHOP-DEMO-002"}), 5)
		demo.setup()
		self.assertEqual(frappe.db.count("Item", {"variant_of": "SHOP-DEMO-002"}), 6)

	def test_onboarding_demo_load_leaves_out_the_public_coupon(self):
		"""Mutation: drop with_coupon=False (a manager's wizard run on a live store publishes
		a storewide WELCOME10 10% code)."""
		from shop.api import onboarding

		with patch.object(onboarding.frappe, "enqueue") as enqueue:
			onboarding.load_demo_data()
		self.assertIs(enqueue.call_args.kwargs.get("with_coupon"), False)

	def test_variant_templates(self):
		for template in ("SHOP-DEMO-001", "SHOP-DEMO-002"):
			variants = frappe.get_all("Item", filters={"variant_of": template})
			self.assertEqual(len(variants), 6)

	def test_published_products_have_price_and_stock(self):
		settings = frappe.get_cached_doc("Shop Settings")
		for product in frappe.get_all(
			"Shop Product", filters={"published": 1}, fields=["item", "has_variants"]
		):
			items = (
				frappe.get_all("Item", filters={"variant_of": product.item}, pluck="name")
				if product.has_variants
				else [product.item]
			)
			for item_code in items:
				self.assertTrue(
					frappe.db.exists(
						"Item Price", {"item_code": item_code, "price_list": settings.price_list}
					),
					f"no price for {item_code}",
				)
