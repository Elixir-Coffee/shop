import frappe
from frappe import _
from frappe.utils import cint, get_datetime

from shop.api import only_managers

STATUSES = ("Pending", "Approved", "Rejected")


@frappe.whitelist()
def get_reviews(
	product: str | None = None,
	rating: int | None = None,
	start: int = 0,
	limit: int = 20,
	status: str | None = None,
) -> dict:
	only_managers()
	filters = {}
	if product:
		filters["product"] = product
	if rating:
		filters["rating"] = cint(rating)
	if status:
		if status not in STATUSES:
			frappe.throw("Invalid status")
		filters["status"] = status
	reviews = frappe.get_all(
		"Shop Review",
		filters=filters,
		fields=[
			"name",
			"product",
			"reviewer_name",
			"rating",
			"title",
			"review",
			"verified",
			"status",
			"creation",
			"modified",
		],
		order_by="creation desc",
		start=cint(start),
		limit=min(cint(limit) or 20, 100),
	)
	titles = product_titles({review.product for review in reviews})
	for review in reviews:
		review["product_name"] = titles.get(review.product, review.product)
		review["posted_on"] = str(review.creation)[:10]
		# Sent back by approve/reject so an edit made after the list loaded is not published unread.
		review["modified"] = str(review.modified)
		del review["creation"]
	return {
		"reviews": reviews,
		"total": frappe.db.count("Shop Review", filters=filters),
		"average": average_rating(),
		# The average is over published reviews, so the header counts those, not the filtered list.
		"published": frappe.db.count("Shop Review", {"status": "Approved"}),
		"pending": frappe.db.count("Shop Review", {"status": "Pending"}),
	}


def product_titles(products: set) -> dict:
	if not products:
		return {}
	rows = frappe.get_all(
		"Shop Product", filters={"name": ["in", list(products)]}, fields=["name", "product_name"]
	)
	return {row.name: row.product_name for row in rows}


def average_rating() -> float:
	ratings = frappe.get_all("Shop Review", filters={"status": "Approved"}, pluck="rating")
	return round(sum(ratings) / len(ratings), 1) if ratings else 0


@frappe.whitelist(methods=["POST"])
def delete_review(name: str) -> None:
	only_managers()
	frappe.delete_doc("Shop Review", name, ignore_permissions=True, force=True)


@frappe.whitelist(methods=["POST"])
def approve_review(name: str, modified: str | None = None) -> None:
	only_managers()
	set_status(name, "Approved", modified)


@frappe.whitelist(methods=["POST"])
def reject_review(name: str, modified: str | None = None) -> None:
	only_managers()
	set_status(name, "Rejected", modified)


def set_status(name: str, status: str, modified: str | None) -> None:
	"""Moderate the version of the review the moderator read, never a later one.

	A shopper's edit updates the same row in place (`add_review`), so approving
	by name alone would publish text the moderator never saw (framework#440).
	`modified` is the timestamp the moderator's list carried for the row. A Reviews
	page loaded before that rule sends none: it is told to reload (framework#444).
	"""
	doc = frappe.get_doc("Shop Review", name)
	if not modified:
		frappe.throw(
			_("This page is out of date. Reload it, then approve or reject the review."),
			frappe.TimestampMismatchError,
			title=_("Reload the page"),
		)
	if get_datetime(modified) != get_datetime(doc.modified):
		frappe.throw(
			_(
				"This review was edited after you opened the list. Read the new version, then approve or reject it."
			),
			frappe.TimestampMismatchError,
			title=_("Review changed"),
		)
	doc.status = status
	# The version check above is what the Shop Review controller asks of an edited review.
	doc.flags.moderated_version = True
	doc.save()
