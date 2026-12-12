import frappe
from frappe import _
from frappe.model.document import Document

MODERATOR_ROLES = {"Shop Manager", "System Manager"}


class ShopReview(Document):
	def validate(self):
		if not 1 <= self.rating <= 5:
			frappe.throw(_("Rating must be between 1 and 5"))
		self.enforce_moderation()

	def enforce_moderation(self):
		"""Only a moderator may put a review into a published or rejected state.

		Lives in the controller, not the endpoint, so Desk and REST saves obey it too.
		Moving a review back to Pending is always allowed: an edit is re-held.
		"""
		if self.status == "Pending":
			return
		previous = None if self.is_new() else self.get_doc_before_save()
		if previous and previous.status == self.status:
			return
		if not MODERATOR_ROLES.intersection(frappe.get_roles()):
			frappe.throw(_("Only a Shop Manager can approve or reject reviews"), frappe.PermissionError)
