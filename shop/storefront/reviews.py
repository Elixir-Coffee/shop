import frappe
from frappe import _
from frappe.utils import add_to_date, cint, format_date, now

REVIEWS_PER_HOUR = 10


@frappe.whitelist(allow_guest=True, methods=["GET", "POST"], rate_limit=None)
def get_reviews(product: str, start: int = 0, limit: int = 10) -> dict:
	if not frappe.db.exists("Shop Product", {"name": product, "published": 1}):
		frappe.throw(_("Product not found"), frappe.DoesNotExistError)
	rows = frappe.get_all(
		"Shop Review",
		filters={"product": product, "status": "Approved"},
		fields=["reviewer_name", "rating", "title", "review", "verified", "creation"],
		order_by="creation desc",
		start=cint(start),
		limit=min(cint(limit) or 10, 50),
	)
	if not cint(start):
		rows = own_pending(product) + rows
	for row in rows:
		if not row.get("awaiting_approval"):
			row.posted_on = format_date(row.creation, "MMM yyyy")
		row.stars = "★" * row.rating + "☆" * (5 - row.rating)
		del row["creation"]
	return {"reviews": rows, **summary(product)}


def own_pending(product: str) -> list:
	"""The signed-in shopper's own review while it waits for approval, shown only to them.

	It is never counted in the summary. Builder pages with page data are rendered per request
	(no_cache), so one shopper's pending review is never served to another.
	"""
	if frappe.session.user in ("Guest", None):
		return []
	rows = frappe.get_all(
		"Shop Review",
		filters={"product": product, "user": frappe.session.user, "status": "Pending"},
		fields=["reviewer_name", "rating", "title", "review", "verified", "creation"],
		limit=1,
	)
	for row in rows:
		row.awaiting_approval = 1
		row.posted_on = _("Awaiting approval")
	return rows


def summary(product: str) -> dict:
	ratings = frappe.get_all(
		"Shop Review", filters={"product": product, "status": "Approved"}, pluck="rating"
	)
	count = len(ratings)
	average = round(sum(ratings) / count, 1) if count else 0
	histogram = []
	for stars in range(5, 0, -1):
		star_count = ratings.count(stars)
		histogram.append(
			{
				"stars": stars,
				"count": star_count,
				"percent": round(star_count * 100 / count) if count else 0,
				"width": f"{round(star_count * 100 / count) if count else 0}%",
			}
		)
	return {"average": average, "count": count, "histogram": histogram}


def summaries(products: list[str]) -> dict:
	if not products:
		return {}
	rows = frappe.get_all(
		"Shop Review",
		filters={"product": ["in", products], "status": "Approved"},
		fields=["product", "rating"],
	)
	grouped = {}
	for row in rows:
		grouped.setdefault(row.product, []).append(row.rating)
	return {
		product: {"average": round(sum(ratings) / len(ratings), 1), "count": len(ratings)}
		for product, ratings in grouped.items()
	}


@frappe.whitelist(methods=["POST"])
def add_review(product: str, rating: int, title: str | None = None, review: str | None = None) -> dict:
	if frappe.session.user in ("Guest", None):
		frappe.throw(_("Please sign in to review"), frappe.PermissionError)
	if not frappe.db.exists("Shop Product", {"name": product, "published": 1}):
		frappe.throw(_("Product not found"), frappe.DoesNotExistError)
	enforce_review_limit()
	existing = frappe.db.exists("Shop Review", {"product": product, "user": frappe.session.user})
	doc = frappe.get_doc("Shop Review", existing) if existing else frappe.new_doc("Shop Review")
	doc.update(
		{
			"product": product,
			"rating": cint(rating),
			"title": title,
			"review": review,
			"reviewer_name": frappe.utils.get_fullname(frappe.session.user),
			"user": frappe.session.user,
			"verified": 1 if has_purchased(product) else 0,
			# Every new or edited review is held until a Shop Manager approves it.
			"status": "Pending",
		}
	)
	doc.save(ignore_permissions=True) if existing else doc.insert(ignore_permissions=True)
	return {**get_reviews(product), "held_for_approval": True}


def enforce_review_limit():
	"""Throttle per shopper, not per IP, so shared networks do not lock each other out."""
	posted = frappe.db.count(
		"Shop Review",
		{"user": frappe.session.user, "creation": [">", add_to_date(now(), hours=-1)]},
	)
	if posted >= REVIEWS_PER_HOUR:
		frappe.throw(
			_("You have posted several reviews recently. Please try again later."),
			frappe.RateLimitExceededError,
		)


def has_purchased(product: str) -> bool:
	from shop.storefront.orders import session_customers

	customers = session_customers()
	if not customers:
		return False
	item = frappe.db.get_value("Shop Product", product, "item")
	items = [item, *frappe.get_all("Item", filters={"variant_of": item}, pluck="name")]
	return bool(
		frappe.db.sql(
			"""select 1 from `tabSales Order Item` soi
			join `tabSales Order` so on so.name = soi.parent
			where so.docstatus = 1 and so.customer in %(customers)s
			and soi.item_code in %(items)s limit 1""",
			{"customers": customers, "items": items},
		)
	)
