"""Stop a shopper from linking their own Contact to someone else's Customer.

PR-Foundry/framework#468: role All may create and write its own Contact through the
REST API, and frappe only checks that a Dynamic Link target exists. The storefront
identifies a shopper by the Contact whose email matches their User, so a Contact
linked to a foreign Customer exposed that customer's orders and addresses.

Address carries the same ``links`` table and the same role-All write, and checkout pre-fills
and lists the Addresses linked to the shopper's Customer, so the one rule guards both.
"""

import frappe
from frappe import _

PARTY_DOCTYPES = ("Customer", "Supplier")


def _party_links(doc) -> set[tuple[str, str]]:
	return {
		(row.link_doctype, row.link_name)
		for row in (doc.get("links") or [])
		if row.link_doctype in PARTY_DOCTYPES
	}


def refuse_party_link(doc, method=None):
	"""Contact and Address ``validate``: a non-System user may not add or change a party link."""
	if doc.flags.ignore_permissions:
		return
	user = frappe.session.user
	if user == "Administrator" or frappe.get_cached_value("User", user, "user_type") == "System User":
		return
	before = doc.get_doc_before_save()
	previous = _party_links(before) if before else set()
	if _party_links(doc) - previous:
		frappe.throw(_("You cannot link a contact to a customer or supplier."), frappe.PermissionError)
