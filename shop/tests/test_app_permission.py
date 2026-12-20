import frappe
from frappe.tests import IntegrationTestCase

from shop.api.admin import check_app_permission
from shop.tests.test_agent import _purge_user


class TestShopTile(IntegrationTestCase):
	"""The desk tile is shown to exactly the users the admin API serves (PR-Foundry/framework#467)."""

	def tile_shown_to(self, roles):
		email = f"shop-tile-{frappe.generate_hash(length=8)}@example.com"
		frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": "Shop Tile",
				"send_welcome_email": 0,
				"roles": [{"role": role} for role in roles],
			}
		).insert(ignore_permissions=True)
		try:
			frappe.set_user(email)
			return check_app_permission()
		finally:
			frappe.set_user("Administrator")
			_purge_user(email)

	def test_system_manager_sees_the_tile(self):
		self.assertTrue(self.tile_shown_to(["System Manager"]))

	def test_shop_manager_sees_the_tile(self):
		self.assertTrue(self.tile_shown_to(["Shop Manager"]))

	def test_other_desk_user_does_not(self):
		self.assertFalse(self.tile_shown_to(["Sales User"]))
