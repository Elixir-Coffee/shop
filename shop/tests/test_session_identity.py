"""Regression tests for PR-Foundry/framework#461: a signed-in shopper is found by who
they are, not by their User name being their email.

Upstream names new users with a random hash; the address lives only in ``User.email``.
``session_customers()`` matched ``Contact Email.email_id`` against ``session.user``, so a
hash-named shopper saw no orders, no saved addresses and no verified-purchase status.

Users are created with ``flags.random_id`` (other apps' test hooks otherwise name them
by email and hide the bug). Nothing here commits, so the rollback after each test
removes every row.
"""

import frappe
from frappe.tests import IntegrationTestCase

from shop.storefront import checkout, orders


class SessionIdentityTestCase(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		run = frappe.generate_hash(length=8)
		self.email = f"shop-461-{run}@example.test"
		user = frappe.get_doc(
			{"doctype": "User", "email": self.email, "first_name": "Hash", "send_welcome_email": 0}
		)
		user.flags.random_id = True
		user.insert(ignore_permissions=True)
		self.user = user.name
		self.assertNotEqual(self.user, self.email, "fixture must be a hash-named user")
		self.customer = frappe.get_doc(
			{"doctype": "Customer", "customer_name": f"Shop 461 {run}", "customer_type": "Individual"}
		).insert(ignore_permissions=True)
		for contact in frappe.get_all("Contact", filters={"user": self.user}, pluck="name"):
			frappe.delete_doc("Contact", contact, force=True, ignore_permissions=True)
		self.addCleanup(frappe.set_user, "Administrator")

	def make_contact(self, **fields):
		contact = frappe.get_doc(
			{
				"doctype": "Contact",
				"first_name": "Hash",
				# frappe derives mobile_no from the primary phone_nos row on save
				"phone_nos": [{"phone": "0211234567", "is_primary_mobile_no": 1}],
				"links": [{"link_doctype": "Customer", "link_name": self.customer.name}],
				**fields,
			}
		).insert(ignore_permissions=True)
		return contact

	def test_customer_found_by_user_email_for_a_hash_named_user(self):
		"""Fails when session_customers() matches Contact Email against session.user.
		Contact has no ``user`` link here, as for a Contact made before sign-up."""
		self.make_contact(email_ids=[{"email_id": self.email, "is_primary": 1}])
		frappe.set_user(self.user)
		self.assertEqual(orders.session_customers(), [self.customer.name])

	def test_customer_found_by_contact_user_link(self):
		"""Fails when the Contact.user link is not consulted: the Contact's address
		differs from the account's, so only the user link ties them together."""
		self.make_contact(user=self.user, email_ids=[{"email_id": f"other-{self.email}", "is_primary": 1}])
		frappe.set_user(self.user)
		self.assertEqual(orders.session_customers(), [self.customer.name])

	def test_email_named_user_still_found(self):
		"""No behaviour change for an existing email-named user."""
		email = f"legacy-{self.email}"
		frappe.get_doc(
			{"doctype": "User", "email": email, "first_name": "Old", "send_welcome_email": 0}
		).insert(ignore_permissions=True)
		self.make_contact(email_ids=[{"email_id": email, "is_primary": 1}])
		frappe.set_user(email)
		self.assertEqual(orders.session_customers(), [self.customer.name])

	def make_shopper(self, label):
		"""A second signed-in, hash-named shopper with a Customer and Contact of their own."""
		run = frappe.generate_hash(length=8)
		email = f"shop-468-{label}-{run}@example.test"
		user = frappe.get_doc(
			{"doctype": "User", "email": email, "first_name": label, "send_welcome_email": 0}
		)
		user.flags.random_id = True
		user.insert(ignore_permissions=True)
		customer = frappe.get_doc(
			{"doctype": "Customer", "customer_name": f"Shop 468 {label} {run}", "customer_type": "Individual"}
		).insert(ignore_permissions=True)
		for contact in frappe.get_all("Contact", filters={"user": user.name}, pluck="name"):
			frappe.delete_doc("Contact", contact, force=True, ignore_permissions=True)
		contact = frappe.get_doc(
			{
				"doctype": "Contact",
				"first_name": label,
				"email_ids": [{"email_id": email, "is_primary": 1}],
				"links": [{"link_doctype": "Customer", "link_name": customer.name}],
			}
		).insert(ignore_permissions=True)
		# frappe fills Contact.user from the email on save; clear it so only the email arm links them
		frappe.db.set_value("Contact", contact.name, "user", None)
		return user.name, customer.name

	def test_another_shopper_does_not_see_the_customer(self):
		"""Each signed-in shopper sees only their own customer."""
		own = self.make_contact(email_ids=[{"email_id": self.email, "is_primary": 1}])
		frappe.db.set_value("Contact", own.name, "user", None)
		other_user, other_customer = self.make_shopper("other")
		frappe.set_user(self.user)
		self.assertEqual(orders.session_customers(), [self.customer.name])
		frappe.set_user(other_user)
		self.assertEqual(orders.session_customers(), [other_customer])

	def test_shopper_cannot_link_own_contact_to_a_foreign_customer(self):
		"""framework#468: fails when the Contact validate hook does nothing."""
		_, victim = self.make_shopper("victim")
		frappe.set_user(self.user)
		contact = frappe.get_doc(
			{
				"doctype": "Contact",
				"first_name": "Hash",
				"email_ids": [{"email_id": self.email, "is_primary": 1}],
				"links": [{"link_doctype": "Customer", "link_name": victim}],
			}
		)
		with self.assertRaises(frappe.PermissionError):
			contact.insert()
		self.assertNotIn(victim, orders.session_customers())

	def test_shopper_contact_without_a_party_link_still_saves(self):
		frappe.set_user(self.user)
		contact = frappe.get_doc(
			{
				"doctype": "Contact",
				"first_name": "Hash",
				"email_ids": [{"email_id": self.email, "is_primary": 1}],
			}
		).insert()
		self.assertTrue(frappe.db.exists("Contact", contact.name))

	def test_shopper_cannot_add_a_party_link_to_an_existing_contact(self):
		_, victim = self.make_shopper("victim")
		frappe.set_user(self.user)
		contact = frappe.get_doc(
			{
				"doctype": "Contact",
				"first_name": "Hash",
				"email_ids": [{"email_id": self.email, "is_primary": 1}],
			}
		).insert()
		contact.append("links", {"link_doctype": "Customer", "link_name": victim})
		with self.assertRaises(frappe.PermissionError):
			contact.save()
		self.assertNotIn(victim, orders.session_customers())

	def test_system_save_with_ignore_permissions_still_links(self):
		"""Checkout and frappe's own user-to-contact creation save with ignore_permissions."""
		frappe.set_user(self.user)
		contact = frappe.get_doc(
			{
				"doctype": "Contact",
				"first_name": "Hash",
				"email_ids": [{"email_id": self.email, "is_primary": 1}],
				"links": [{"link_doctype": "Customer", "link_name": self.customer.name}],
			}
		).insert(ignore_permissions=True)
		self.assertEqual(orders.session_customers(), [self.customer.name])
		self.assertTrue(contact.name)

	def test_checkout_prefill_uses_the_address_not_the_hash(self):
		"""Fails when prefill["email"] is session.user (a hash) or the phone lookup
		matches Contact Email against it."""
		self.make_contact(email_ids=[{"email_id": self.email, "is_primary": 1}])
		frappe.set_user(self.user)
		prefill = checkout.checkout_prefill()
		self.assertEqual(prefill["email"], self.email)
		self.assertEqual(prefill["phone"], "0211234567")

	def test_contact_owned_by_another_user_is_not_matched_by_email(self):
		"""framework#468: fails when the email arm ignores ``Contact.user``.

		The Contact belongs to the first user and lists an address the second user holds; the
		second user must not inherit its Customer. ``Contact.user`` is set with db_set because
		frappe fills it from the email on save."""
		other_user, _ = self.make_shopper("owner")
		owned = self.make_contact(email_ids=[{"email_id": self.email, "is_primary": 1}])
		frappe.db.set_value("Contact", owned.name, "user", other_user)
		frappe.set_user(self.user)
		self.assertEqual(orders.session_customers(), [])

	def test_ownerless_contact_is_still_matched_by_email(self):
		"""The email arm keeps working for a Contact nobody owns."""
		owned = self.make_contact(email_ids=[{"email_id": self.email, "is_primary": 1}])
		frappe.db.set_value("Contact", owned.name, "user", None)
		frappe.set_user(self.user)
		self.assertEqual(orders.session_customers(), [self.customer.name])

	def test_shopper_cannot_link_an_address_to_a_foreign_customer(self):
		"""framework#468: fails when the Address validate hook is not registered."""
		# client_app ships the identical rule; without removing it this passes whether or not shop's hook works.
		hooks = frappe.get_doc_hooks()
		prior = hooks.get("Address", {}).get("validate")
		if prior:
			hooks["Address"]["validate"] = [m for m in prior if not m.startswith("client_app.")]
			self.addCleanup(hooks["Address"].__setitem__, "validate", prior)
		self.assertIn("shop.contact_guard.refuse_party_link", frappe.get_doc_hooks()["Address"]["validate"])
		_, victim = self.make_shopper("addr-victim")
		frappe.set_user(self.user)
		address = frappe.get_doc(
			{
				"doctype": "Address",
				"address_title": "Planted",
				"address_type": "Shipping",
				"address_line1": "1 Attacker Road",
				"city": "Nowhere",
				"country": frappe.db.get_default("country") or "South Africa",
				"links": [{"link_doctype": "Customer", "link_name": victim}],
			}
		)
		with self.assertRaises(frappe.PermissionError):
			address.insert()

	def test_checkout_still_creates_the_shoppers_own_address(self):
		"""The trusted checkout path saves with ignore_permissions and is unaffected."""
		frappe.set_user(self.user)
		doc = checkout.create_address(
			self.customer.name,
			{"full_name": "Hash", "email": self.email},
			{"address_line1": "2 Home Street", "city": "Town", "pincode": "0001", "country": "South Africa"},
		)
		self.assertTrue(frappe.db.exists("Address", doc.name))

	def test_find_customer_by_email_skips_a_contact_with_no_customer_link(self):
		"""framework#468: a link-less Contact holding the address, older than the real one,
		used to be the first row found, so guest checkout made a duplicate Customer."""
		email = f"linkless-{self.email}"
		planted = frappe.get_doc(
			{
				"doctype": "Contact",
				"first_name": "Planted",
				"email_ids": [{"email_id": email, "is_primary": 1}],
			}
		).insert(ignore_permissions=True)
		frappe.db.set_value("Contact Email", {"parent": planted.name}, "creation", "2000-01-01 00:00:00")
		self.make_contact(email_ids=[{"email_id": email, "is_primary": 1}])
		self.assertEqual(checkout.find_customer_by_email(email), self.customer.name)
