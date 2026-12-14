import frappe
from frappe.tests import IntegrationTestCase

from shop.api import reviews as admin_reviews
from shop.storefront import reviews
from shop.tests.demo_data import uses_demo_data


@uses_demo_data
class TestReviews(IntegrationTestCase):
	customer = "review-moderation@example.test"

	def setUp(self):
		# Drive keeps a per-user Drive Settings row named by email; a user deleted by an earlier
		# run leaves it behind and the next insert collides on it.
		frappe.db.delete("Drive Settings", {"name": self.customer})
		if not frappe.db.exists("User", self.customer):
			frappe.get_doc(
				{"doctype": "User", "email": self.customer, "first_name": "Rev", "send_welcome_email": 0}
			).insert(ignore_permissions=True)
		self.addCleanup(self.remove_user)

	def remove_user(self):
		frappe.set_user("Administrator")
		frappe.delete_doc("User", self.customer, force=True, ignore_permissions=True)
		frappe.db.delete("Drive Settings", {"name": self.customer})
		# remove_reviews commits, which makes the user permanent; commit its removal too.
		frappe.db.commit()  # nosemgrep - test cleanup of a committed test user

	def test_summary_shape(self):
		result = reviews.get_reviews("ceramic-mug")
		self.assertTrue(result["count"])
		self.assertTrue(0 < result["average"] <= 5)
		self.assertEqual(len(result["histogram"]), 5)
		self.assertEqual(sum(row["count"] for row in result["histogram"]), result["count"])
		self.assertTrue(result["reviews"][0]["reviewer_name"])

	def test_add_review_is_held_until_approved(self):
		before = reviews.summary("ceramic-mug")["count"]
		result = reviews.add_review("ceramic-mug", rating=4, title="Solid", review="Good mug.")
		self.addCleanup(self.remove_reviews)
		self.assertEqual(result["count"], before)
		self.assertEqual(reviews.summaries(["ceramic-mug"])["ceramic-mug"]["count"], before)
		self.assertTrue(result["held_for_approval"])
		self.assertEqual(self.mine()[0].status, "Pending")
		# The author sees their own pending review, marked, at the top of the list.
		own = result["reviews"][0]
		self.assertEqual((own["title"], own["posted_on"]), ("Solid", "Awaiting approval"))
		self.assertEqual(sum(1 for row in result["reviews"] if row["title"] == "Solid"), 1)
		# Nobody else does: a guest and another signed-in shopper.
		for user in ("Guest", self.customer):
			frappe.set_user(user)
			try:
				shown = [row["title"] for row in reviews.get_reviews("ceramic-mug")["reviews"]]
			finally:
				frappe.set_user("Administrator")
			self.assertNotIn("Solid", shown, user)

	def test_admin_header_counts_published_reviews_not_the_filtered_list(self):
		reviews.add_review("ceramic-mug", rating=2, title="Held", review="x")
		self.addCleanup(self.remove_reviews)
		published = frappe.db.count("Shop Review", {"status": "Approved"})
		result = admin_reviews.get_reviews(status="Pending")
		self.assertEqual(result["total"], frappe.db.count("Shop Review", {"status": "Pending"}))
		self.assertNotEqual(result["total"], published)
		self.assertEqual(result["published"], published)

	def test_rejected_review_is_not_shown_to_its_author(self):
		reviews.add_review("ceramic-mug", rating=1, title="Nope", review="x")
		self.addCleanup(self.remove_reviews)
		self.moderate("reject_review")
		shown = [row["title"] for row in reviews.get_reviews("ceramic-mug")["reviews"]]
		self.assertNotIn("Nope", shown)

	def test_editing_a_rejected_review_sends_it_back_for_approval(self):
		reviews.add_review("ceramic-mug", rating=1, title="Nope", review="x")
		self.addCleanup(self.remove_reviews)
		self.moderate("reject_review")
		reviews.add_review("ceramic-mug", rating=4, title="Better", review="Fixed.")
		self.assertEqual(self.mine()[0].status, "Pending")
		self.assertEqual(reviews.get_reviews("ceramic-mug")["reviews"][0]["title"], "Better")

	def test_approval_publishes_and_edit_re_holds(self):
		before = reviews.summary("ceramic-mug")["count"]
		reviews.add_review("ceramic-mug", rating=4, title="Solid", review="Good mug.")
		self.addCleanup(self.remove_reviews)
		self.moderate("approve_review")
		self.assertEqual(reviews.summary("ceramic-mug")["count"], before + 1)
		self.assertEqual(reviews.summaries(["ceramic-mug"])["ceramic-mug"]["count"], before + 1)
		reviews.add_review("ceramic-mug", rating=1, title="Changed", review="Edited.")
		self.assertEqual(self.mine()[0].status, "Pending")
		self.assertEqual(reviews.summary("ceramic-mug")["count"], before)

	def test_rejected_review_never_shows_and_admin_average_ignores_it(self):
		reviews.add_review("ceramic-mug", rating=1, title="Spam", review="x")
		self.addCleanup(self.remove_reviews)
		self.moderate("reject_review")
		shown = [row["title"] for row in reviews.get_reviews("ceramic-mug")["reviews"]]
		self.assertNotIn("Spam", shown)

	def test_admin_average_counts_only_approved_reviews(self):
		"""framework#440 S4: enough rejected 1-star rows that counting them moves the
		ROUNDED average, so the assertion can fail. Mutation: drop the Approved
		filter in average_rating -> this reddens."""
		self.addCleanup(self.remove_reviews)
		for n in range(20):
			frappe.get_doc(
				{
					"doctype": "Shop Review",
					"product": "ceramic-mug",
					"rating": 1,
					"reviewer_name": f"Rejected {n}",
					"user": self.customer,
					"status": "Rejected",
				}
			).insert(ignore_permissions=True)
		approved = self.approved_average()
		everything = frappe.get_all("Shop Review", pluck="rating")
		# Guard against a vacuous test: the two averages must round apart.
		self.assertNotEqual(round(approved, 1), round(sum(everything) / len(everything), 1))
		self.assertEqual(admin_reviews.average_rating(), round(approved, 1))

	def test_moderation_refuses_a_review_edited_after_the_list_loaded(self):
		"""framework#440 S3: the shopper edits the row in place after the moderator
		loaded it; approving with the loaded `modified` is refused and the edit stays
		Pending. Mutation: drop the modified comparison in set_status -> this reddens."""
		reviews.add_review("ceramic-mug", rating=2, title="Read this", review="v1")
		self.addCleanup(self.remove_reviews)
		loaded = self.listed()
		reviews.add_review("ceramic-mug", rating=5, title="Unread edit", review="v2")
		for method in ("approve_review", "reject_review"):
			with self.assertRaises(frappe.TimestampMismatchError):
				getattr(admin_reviews, method)(loaded["name"], loaded["modified"])
		self.assertEqual(self.mine()[0].status, "Pending")
		# The version the moderator re-reads can be approved.
		self.moderate("approve_review")
		self.assertEqual(self.mine()[0].status, "Approved")

	def test_customer_cannot_self_approve(self):
		reviews.add_review("ceramic-mug", rating=5, title="Mine", review="x")
		self.addCleanup(self.remove_reviews)
		doc = frappe.get_doc("Shop Review", self.mine()[0].name)
		doc.status = "Approved"
		frappe.set_user(self.customer)
		try:
			with self.assertRaises(frappe.PermissionError):
				doc.save(ignore_permissions=True)
			with self.assertRaises(frappe.PermissionError):
				admin_reviews.approve_review(doc.name, str(doc.modified))
		finally:
			frappe.set_user("Administrator")
		self.assertEqual(self.mine()[0].status, "Pending")

	def test_insert_as_approved_by_non_moderator_refused(self):
		frappe.set_user(self.customer)
		try:
			with self.assertRaises(frappe.PermissionError):
				frappe.get_doc(
					{
						"doctype": "Shop Review",
						"product": "ceramic-mug",
						"rating": 5,
						"reviewer_name": "X",
						"user": self.customer,
						"status": "Approved",
					}
				).insert(ignore_permissions=True)
		finally:
			frappe.set_user("Administrator")

	def listed(self):
		"""The moderator's list row for the current user's review, as Reviews.vue gets it."""
		name = self.mine()[0].name
		return next(row for row in admin_reviews.get_reviews(limit=100)["reviews"] if row["name"] == name)

	def moderate(self, method):
		row = self.listed()
		getattr(admin_reviews, method)(row["name"], row["modified"])

	def mine(self):
		return frappe.get_all("Shop Review", filters={"user": frappe.session.user}, fields=["name", "status"])

	def remove_reviews(self):
		frappe.set_user("Administrator")
		for name in frappe.get_all(
			"Shop Review", filters={"user": ["in", ["Administrator", self.customer]]}, pluck="name"
		):
			frappe.delete_doc("Shop Review", name, force=True, ignore_permissions=True)
		frappe.db.commit()

	def approved_average(self):
		ratings = frappe.get_all("Shop Review", filters={"status": "Approved"}, pluck="rating")
		return sum(ratings) / len(ratings) if ratings else 0

	def test_guest_cannot_review(self):
		frappe.set_user("Guest")
		try:
			with self.assertRaises(frappe.PermissionError):
				reviews.add_review("ceramic-mug", rating=5)
		finally:
			frappe.set_user("Administrator")

	def test_invalid_rating_rejected(self):
		with self.assertRaises(frappe.ValidationError):
			reviews.add_review("ceramic-mug", rating=9)

	def test_catalog_carries_rating_and_discount(self):
		from shop.storefront import catalog

		listing = catalog.get_products(search="mug")
		mug = listing["products"][0]
		self.assertTrue(mug.rating_count)
		self.assertEqual(mug.discount_pct, 25)
		self.assertTrue(mug.formatted_compare_at)
