import frappe
from frappe.desk.notifications import get_open_count
from frappe.tests import IntegrationTestCase

from shop.api import products


class TestItemLink(IntegrationTestCase):
	"""The Item form's Connections tab lists the item's shop product (framework#437)."""

	def test_item_connections_list_its_shop_product(self):
		created = products.create_product(product_name="Connected Lamp", price=500)

		counts = get_open_count("Item", created["item"])

		shop = [row for row in counts["count"]["external_links_found"] if row["doctype"] == "Shop Product"]
		self.assertEqual([(row["fieldname"], row["count"]) for row in shop], [("item", 1)])

	def test_item_dashboard_links_shop_product_through_its_item_field(self):
		data = frappe.get_meta("Item").get_dashboard_data()

		self.assertEqual(data.non_standard_fieldnames["Shop Product"], "item")
		self.assertIn("Shop Product", [d for group in data.transactions for d in group["items"]])
