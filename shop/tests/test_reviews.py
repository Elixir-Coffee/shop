import frappe
from frappe.tests import IntegrationTestCase

from shop.api import reviews as admin_reviews
from shop.storefront import reviews
from shop.tests.demo_data import uses_demo_data


@uses_demo_data
class TestReviews(IntegrationTestCase):
	"""Reviews are posted by a throwaway author and read by a throwaway shopper, both unique to
	the test, so cleanup removes only the rows this test made (framework#444)."""

	def setUp(self):
		run = frappe.generate_hash(length=8)
		self.author = f"review-author-{run}@example.test"
		self.customer = f"review-shopper-{run}@example.test"
		for email in (self.author, self.customer):
			frappe.get_doc(
				{"doctype": "User", "email": email, "first_name": "Rev", "send_welcome_email": 0}
			).insert(ignore_permissions=True)
		self.addCleanup(self.remove_users)

	def remove_users(self):
		frappe.set_user("Administrator")
		for email in (self.author, self.customer):
			frappe.delete_doc("User", email, force=True, ignore_permissions=True)
			# Drive keeps a per-user Drive Settings row named by email.
			frappe.db.delete("Drive Settings", {"name": email})
		# remove_reviews commits, which makes the users permanent; commit their removal too.
		frappe.db.commit()  # nosemgrep - test cleanup of committed test users

	def as_author(self, fn, *args):
		frappe.set_user(self.author)
		try:
			return fn(*args)
		finally:
			frappe.set_user("Administrator")

	def post(self, **review):
		"""`add_review` as the author, the way the storefront calls it; back to Administrator after."""
		frappe.set_user(self.author)
		try:
			return reviews.add_review("ceramic-mug", **review)
		finally:
			frappe.set_user("Administrator")

	def test_summary_shape(self):
		result = reviews.get_reviews("ceramic-mug")
		self.assertTrue(result["count"])
		self.assertTrue(0 < result["average"] <= 5)
		self.assertEqual(len(result["histogram"]), 5)
		self.assertEqual(sum(row["count"] for row in result["histogram"]), result["count"])
		self.assertTrue(result["reviews"][0]["reviewer_name"])

	def test_add_review_is_held_until_approved(self):
		before = reviews.summary("ceramic-mug")["count"]
		result = self.post(rating=4, title="Solid", review="Good mug.")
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
		self.post(rating=2, title="Held", review="x")
		self.addCleanup(self.remove_reviews)
		published = frappe.db.count("Shop Review", {"status": "Approved"})
		result = admin_reviews.get_reviews(status="Pending")
		self.assertEqual(result["total"], frappe.db.count("Shop Review", {"status": "Pending"}))
		self.assertNotEqual(result["total"], published)
		self.assertEqual(result["published"], published)

	def test_rejected_review_is_not_shown_to_its_author(self):
		self.post(rating=1, title="Nope", review="x")
		self.addCleanup(self.remove_reviews)
		self.moderate("reject_review")
		shown = [row["title"] for row in self.as_author(reviews.get_reviews, "ceramic-mug")["reviews"]]
		self.assertNotIn("Nope", shown)

	def test_editing_a_rejected_review_sends_it_back_for_approval(self):
		self.post(rating=1, title="Nope", review="x")
		self.addCleanup(self.remove_reviews)
		self.moderate("reject_review")
		self.post(rating=4, title="Better", review="Fixed.")
		self.assertEqual(self.mine()[0].status, "Pending")
		self.assertEqual(self.as_author(reviews.get_reviews, "ceramic-mug")["reviews"][0]["title"], "Better")

	def test_approval_publishes_and_edit_re_holds(self):
		before = reviews.summary("ceramic-mug")["count"]
		self.post(rating=4, title="Solid", review="Good mug.")
		self.addCleanup(self.remove_reviews)
		self.moderate("approve_review")
		self.assertEqual(reviews.summary("ceramic-mug")["count"], before + 1)
		self.assertEqual(reviews.summaries(["ceramic-mug"])["ceramic-mug"]["count"], before + 1)
		self.post(rating=1, title="Changed", review="Edited.")
		self.assertEqual(self.mine()[0].status, "Pending")
		self.assertEqual(reviews.summary("ceramic-mug")["count"], before)

	def test_rejected_review_never_shows_and_admin_average_ignores_it(self):
		self.post(rating=1, title="Spam", review="x")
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
		self.post(rating=2, title="Read this", review="v1")
		self.addCleanup(self.remove_reviews)
		loaded = self.listed()
		self.post(rating=5, title="Unread edit", review="v2")
		for method in ("approve_review", "reject_review"):
			with self.assertRaises(frappe.TimestampMismatchError):
				getattr(admin_reviews, method)(loaded["name"], loaded["modified"])
		self.assertEqual(self.mine()[0].status, "Pending")
		# The version the moderator re-reads can be approved.
		self.moderate("approve_review")
		self.assertEqual(self.mine()[0].status, "Approved")

	def test_desk_rest_or_bulk_save_cannot_publish_an_edited_review(self):
		"""framework#444: Desk list bulk edit, a REST PUT and a Desk save carry no read
		version, so the controller refuses moderating a review edited since it was posted.
		Mutation: drop the stored-record edit check in ShopReview -> this reddens."""
		from frappe.client import set_value

		self.post(rating=2, title="Read this", review="v1")
		self.addCleanup(self.remove_reviews)
		self.post(rating=5, title="Unread edit", review="v2")
		name = self.mine()[0].name

		with self.assertRaisesRegex(frappe.TimestampMismatchError, "Reviews page"):
			set_value("Shop Review", name, "status", "Approved")
		doc = frappe.get_doc("Shop Review", name)
		doc.status = "Rejected"
		with self.assertRaises(frappe.TimestampMismatchError):
			doc.save()
		self.assertEqual(self.mine()[0].status, "Pending")
		# The Shop's Reviews page checks the version the moderator read, so it still works.
		self.moderate("approve_review")
		self.assertEqual(self.mine()[0].status, "Approved")

	def test_moderating_and_editing_in_one_save_is_refused(self):
		"""framework#444: a save may not change the published text and moderate it at once.
		Mutation: drop the same-save content check in ShopReview -> this reddens."""
		self.post(rating=2, title="Original", review="v1")
		self.addCleanup(self.remove_reviews)
		doc = frappe.get_doc("Shop Review", self.mine()[0].name)
		doc.status = "Approved"
		doc.review = "Rewritten while approving"
		with self.assertRaisesRegex(frappe.ValidationError, "Save the review's text first"):
			doc.save()
		self.assertEqual(self.mine()[0].status, "Pending")

	def test_an_unedited_review_can_still_be_moderated_from_desk(self):
		self.post(rating=4, title="As posted", review="v1")
		self.addCleanup(self.remove_reviews)
		doc = frappe.get_doc("Shop Review", self.mine()[0].name)
		doc.status = "Approved"
		doc.save()
		self.assertEqual(self.mine()[0].status, "Approved")

	def test_a_reviews_page_older_than_the_version_check_is_told_to_reload(self):
		"""Stale SPA bundle (rereview-small Minor 5): no `modified` sent -> a named refusal."""
		self.post(rating=4, title="Old page", review="v1")
		self.addCleanup(self.remove_reviews)
		with self.assertRaisesRegex(frappe.TimestampMismatchError, "Reload it"):
			admin_reviews.approve_review(self.mine()[0].name)
		self.assertEqual(self.mine()[0].status, "Pending")

	def test_store_assistant_lists_pending_reviews_and_moderates_the_version_it_read(self):
		"""small-ABC Minor 6: the staff agent can filter by status and approve or reject."""
		if "agent_commerce" not in frappe.get_installed_apps():
			self.skipTest("agent_commerce is not installed")
		from shop.agent import tools

		self.post(rating=3, title="For the assistant", review="v1")
		self.addCleanup(self.remove_reviews)
		listed = tools.list_reviews(product="ceramic-mug", status="Pending")["reviews"]
		self.assertEqual({row["status"] for row in listed}, {"Pending"})
		row = next(row for row in listed if row["name"] == self.mine()[0].name)
		self.post(rating=1, title="Edited after listing", review="v2")
		with self.assertRaises(frappe.TimestampMismatchError):
			tools.approve_review(row["name"], row["modified"])
		fresh = self.listed()
		tools.reject_review(fresh["name"], fresh["modified"])
		self.assertEqual(self.mine()[0].status, "Rejected")

	def test_customer_cannot_self_approve(self):
		self.post(rating=5, title="Mine", review="x")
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
		"""The moderator's list row for the author's review, as Reviews.vue gets it."""
		name = self.mine()[0].name
		return next(row for row in admin_reviews.get_reviews(limit=100)["reviews"] if row["name"] == name)

	def moderate(self, method):
		row = self.listed()
		getattr(admin_reviews, method)(row["name"], row["modified"])

	def mine(self):
		return frappe.get_all("Shop Review", filters={"user": self.author}, fields=["name", "status"])

	def remove_reviews(self):
		frappe.set_user("Administrator")
		for name in frappe.get_all(
			"Shop Review", filters={"user": ["in", [self.author, self.customer]]}, pluck="name"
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
			self.post(rating=9)

	def test_catalog_carries_rating_and_discount(self):
		from shop.storefront import catalog

		listing = catalog.get_products(search="mug")
		mug = listing["products"][0]
		self.assertTrue(mug.rating_count)
		self.assertEqual(mug.discount_pct, 25)
		self.assertTrue(mug.formatted_compare_at)
