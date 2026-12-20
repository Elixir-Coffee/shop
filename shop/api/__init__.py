import frappe

MANAGER_ROLES = ("Shop Manager", "System Manager")


def only_managers():
	frappe.only_for(MANAGER_ROLES)
