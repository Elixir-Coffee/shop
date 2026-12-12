import frappe


def execute():
	"""Reviews published before moderation existed stay visible: mark them Approved.

	The new column defaults to Pending, so without this the storefront would empty.
	Runs once; reviews posted afterwards are held.
	"""
	frappe.db.sql("update `tabShop Review` set status = 'Approved'")
