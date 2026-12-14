import frappe
from frappe.tests import IntegrationTestCase

from shop.api import analytics, carts, customers, discounts, inventory, orders, products, reviews, settings
from shop.storefront import cart as storefront_cart
from shop.storefront import checkout
from shop.tests.demo_data import uses_demo_data
from shop.tests.own_delivery import own_delivery

BUYER = {"email": "admin-test-buyer@example.com", "full_name": "Admin Test Buyer"}
ADDRESS = {"address_line1": "11 Admin Way", "city": "Bengaluru", "country": "India"}


@uses_demo_data
class TestAdminApi(IntegrationTestCase):
	def setUp(self):
		# Delivery and Shop Settings are the test's own, not the site's (framework#396).
		own_delivery(self)
		frappe.db.delete("Shop Cart")
		if hasattr(frappe.local, "request"):
			del frappe.local.request

	def place_order(self):
		storefront_cart.add_item("SHOP-DEMO-003")
		return checkout.place_order(customer=BUYER, address=ADDRESS)["sales_order"]

	def test_analytics_overview(self):
		self.place_order()
		overview = analytics.get_overview(days=7)
		self.assertGreater(overview["orders"], 0)
		self.assertEqual(len(overview["series"]), 7)
		self.assertTrue(overview["formatted_revenue"])
		self.assertTrue(overview["top_products"])

	def test_order_listing_and_payment_flow(self):
		name = self.place_order()
		listing = orders.get_orders(search=name)
		self.assertEqual(listing["orders"][0]["name"], name)
		self.assertEqual(listing["orders"][0]["payment_status"], "Unpaid")
		detail = orders.mark_paid(name)
		self.assertEqual(detail["payment_status"], "Paid")
		self.assertIn("Payment recorded", [event["label"] for event in detail["timeline"]])

	def test_fulfillment(self):
		name = self.place_order()
		detail = orders.fulfill(name)
		self.assertEqual(detail["fulfillment_status"], "Fulfilled")

	def test_product_lifecycle(self):
		created = products.create_product(
			product_name="Test Desk Lamp", price=1500, opening_stock=3, valuation_rate=900, published=True
		)
		self.addCleanup(products.delete_product, created["name"])
		self.assertEqual(created["stock"], 3)
		self.assertEqual(created["price"], 1500)
		updated = products.save_product(
			{"name": created["name"], "price": 1200, "compare_at_price": 1800, "published": False}
		)
		self.assertEqual(updated["price"], 1200)
		self.assertFalse(updated["published"])
		listing = products.get_products(search="Test Desk Lamp")
		self.assertEqual(listing["products"][0]["name"], created["name"])

	def test_inventory_and_stock_adjustment(self):
		created = products.create_product(product_name="Test Stock Item", price=500, opening_stock=2, valuation_rate=300)
		self.addCleanup(products.delete_product, created["name"])
		inventory.set_stock(created["item"], 12)
		rows = inventory.get_inventory(search="Test Stock Item")
		self.assertEqual(rows["items"][0]["stock"], 12)
		self.assertFalse(rows["items"][0]["low"])

	def test_customers(self):
		name = self.place_order()
		customer = frappe.db.get_value("Sales Order", name, "customer")
		listing = customers.get_customers(search=customer)
		self.assertTrue(listing["customers"])
		detail = customers.get_customer(customer)
		self.assertIn(name, [order["name"] for order in detail["orders"]])

	def test_reviews_moderation(self):
		listing = reviews.get_reviews(product="ceramic-mug")
		self.assertTrue(listing["reviews"])
		target = listing["reviews"][0]["name"]
		reviews.delete_review(target)
		self.assertFalse(frappe.db.exists("Shop Review", target))

	def test_coupon_management(self):
		discounts.save_coupon(
			{"coupon_code": "ADMINTEST15", "discount_type": "Percentage", "value": 15, "enabled": True}
		)
		coupon = next(c for c in discounts.get_coupons() if c["coupon_code"] == "ADMINTEST15")
		self.assertEqual(coupon["value_label"], "15% off")
		self.assertTrue(coupon["enabled"])
		discounts.set_enabled(coupon["name"], False)
		coupon = next(c for c in discounts.get_coupons() if c["coupon_code"] == "ADMINTEST15")
		self.assertFalse(coupon["enabled"])
		discounts.delete_coupon(coupon["name"])
		self.assertFalse(frappe.db.exists("Coupon Code", {"coupon_code": "ADMINTEST15"}))

	def test_carts_view(self):
		storefront_cart.add_item("SHOP-DEMO-004")
		listing = carts.get_carts()
		self.assertTrue(listing["carts"])
		self.assertTrue(listing["carts"][0]["item_count"])

	def test_settings_round_trip(self):
		original = settings.get_settings()
		settings.save_settings({"low_stock_threshold": 9, "flat_shipping_rate": 49})
		updated = settings.get_settings()
		self.assertEqual(updated["low_stock_threshold"], 9)
		self.assertEqual(updated["flat_shipping_rate"], 49)
		settings.save_settings(
			{
				"low_stock_threshold": original["low_stock_threshold"] or 5,
				"flat_shipping_rate": original["flat_shipping_rate"] or 0,
			}
		)

	def test_fulfillment_settings_persist(self):
		from shop.api import settings as settings_api

		original = settings_api.get_settings()
		self.addCleanup(
			settings_api.save_settings,
			{
				"auto_send_to_fulfillment": bool(original["auto_send_to_fulfillment"]),
				"fulfillment_provider": original["fulfillment_provider"] or "manual",
			},
		)
		updated = settings_api.save_settings(
			{"auto_send_to_fulfillment": True, "fulfillment_provider": "manual"}
		)
		self.assertEqual(updated["auto_send_to_fulfillment"], 1)
		self.assertEqual(updated["fulfillment_provider"], "manual")
		self.assertTrue(updated["fulfillment_providers"])


class TestItemSearch(IntegrationTestCase):
	def test_the_exact_item_leads_even_among_many_near_matches(self):
		"""small-DEF Minor 7 (framework#444): the Item form's preselect looks its item up by code;
		with more than 20 items containing that code the exact one could miss the page.
		Mutation: drop the exact-match lead in search_items -> this reddens."""
		from shop.api.admin import search_items

		code = f"Pick {frappe.generate_hash(length=6)}"
		# The exact item is the oldest, so a page of the 20 newest near matches leaves it out.
		for suffix in ["", *(f" {n}" for n in range(1, 22))]:
			frappe.get_doc(
				{
					"doctype": "Item",
					"item_code": f"{code}{suffix}",
					"item_group": "All Item Groups",
					"stock_uom": "Nos",
					"is_stock_item": 0,
				}
			).insert(ignore_permissions=True)

		found = [row.name for row in search_items(code)]

		self.assertEqual(found[0], code)
		self.assertEqual(len(found), 20)
		self.assertEqual(len(set(found)), 20)

	def test_a_case_or_trailing_space_variant_lists_the_exact_item_once(self):
		"""re-review F3 (framework#444): MariaDB's _ci collation (and PAD SPACE) matches
		`name = query` for `pick x` or `Pick x `, while the dedupe compared row.name to the query
		in Python, case- and space-sensitively, so the picker listed the exact item twice.
		Mutation: dedupe on `row.name != query` again -> this reddens."""
		from shop.api.admin import search_items

		code = f"Pick {frappe.generate_hash(length=6)}"
		frappe.get_doc(
			{
				"doctype": "Item",
				"item_code": code,
				"item_group": "All Item Groups",
				"stock_uom": "Nos",
				"is_stock_item": 0,
			}
		).insert(ignore_permissions=True)

		for query in (code.lower(), code.upper(), f"{code} "):
			with self.subTest(query=query):
				found = [row.name for row in search_items(query)]
				self.assertEqual(found.count(code), 1, found)
				self.assertEqual(found[0], code)
