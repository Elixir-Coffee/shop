import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cstr, get_datetime

MODERATOR_ROLES = {"Shop Manager", "System Manager"}
# What the storefront publishes: a moderation decision is about exactly these.
CONTENT_FIELDS = ("product", "rating", "title", "review", "reviewer_name")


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
		if previous:
			self.refuse_unread_edit(previous)

	def refuse_unread_edit(self, previous):
		"""Never approve or reject text the moderator may not have read (framework#444).

		Checked against the stored record, so Desk forms, list bulk edits and REST writes
		obey it, not only the Shop's Reviews page:
		- the same save may not change what is published and moderate it;
		- a Pending review saved again after it was posted holds an edit made since the
		  last moderation (`add_review` re-holds an edited review in place). Only a caller
		  that has checked the version the moderator read may moderate it: the Shop's
		  Reviews page, via `set_status` and `flags.moderated_version`.
		"""
		if any(cstr(self.get(field)) != cstr(previous.get(field)) for field in CONTENT_FIELDS):
			frappe.throw(
				_("Save the review's text first, then approve or reject it."),
				title=_("Review changed"),
			)
		if self.flags.moderated_version:
			return
		if previous.status == "Pending" and get_datetime(previous.modified) > get_datetime(previous.creation):
			frappe.throw(
				_(
					"This review was edited after it was posted. Approve or reject it on the Shop's "
					"Reviews page, which shows its current text."
				),
				frappe.TimestampMismatchError,
				title=_("Review changed"),
			)
