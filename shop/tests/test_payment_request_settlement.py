"""Regression tests for PR-Foundry/framework#387: Shop's Payment Request override
settles through ERPNext.

Upstream Shop replaced ``PaymentRequest.on_payment_authorized`` without calling the
parent. On a site with Shop installed that lost ERPNext's settlement fork patch
(framework#107) and its double-charge Error Log (framework#148), settled on
``Verified``, and sent every paid Sales Order, Desk ones included, to fulfilment,
again on a duplicate settlement.

Self-contained: the fixtures are built here in the site's default company and do
not rely on Shop's demo data (``before_tests``). Every test runs inside a savepoint
(``frappe.db.commit`` is not patched: nothing here commits), so the tearDown rollback undoes every row;
the Error Log rows, which live in frappe's autocommitting log database, are
deleted explicitly (STANDARD §5.5).
"""

from unittest.mock import patch

import frappe
from erpnext.accounts.doctype.payment_request.payment_request import PaymentRequest
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, nowdate

from shop.overrides.payment_request import SETTLED_STATUSES, ShopPaymentRequest

DOUBLE_CHARGE_TITLE = "Payment Request already paid: second settlement ignored"
AUTO_SEND = "shop.fulfillment.service.auto_send"
TEST_EMAIL = "shop-387@example.test"
SAVEPOINT = "shop_387_settlement"


class SettlementTestCase(IntegrationTestCase):
	"""Savepoint per test, Error Log rows deleted afterwards."""

	def setUp(self):
		super().setUp()
		# Error Log is in frappe's SQLite log database: it autocommits and the
		# rollback never reaches it, so only rows written after this mark are ours.
		self._log_watermark = frappe.utils.now()
		self._request_names: set[str] = set()
		# Cleanups run last-in first-out: rollback, then
		# delete the Error Log rows this test wrote.
		self.addCleanup(self._delete_error_logs)
		frappe.db.savepoint(SAVEPOINT)
		self.addCleanup(frappe.db.rollback, save_point=SAVEPOINT)

	def _error_logs(self, request_name: str) -> list[str]:
		# get_all, not frappe.db: the primary database no longer holds Error Log.
		return frappe.get_all(
			"Error Log",
			filters={
				"reference_doctype": "Payment Request",
				"reference_name": request_name,
				"method": DOUBLE_CHARGE_TITLE,
				"creation": (">=", self._log_watermark),
			},
			pluck="name",
		)

	def _delete_error_logs(self):
		for request_name in self._request_names:
			for name in self._error_logs(request_name):
				frappe.delete_doc("Error Log", name, force=True, ignore_permissions=True)

	def _shop_cart(self, sales_order: str) -> str:
		cart = frappe.get_doc({"doctype": "Shop Cart", "status": "Converted", "sales_order": sales_order})
		cart.flags.ignore_links = True  # in-memory tests point at an unsaved order name
		cart.insert(ignore_permissions=True)
		return cart.token


class TestSettlementDelegation(SettlementTestCase):
	"""The override's own branches, on an in-memory request with ERPNext's
	``set_as_paid`` patched, so each test isolates one decision."""

	REQUEST_NAME = "ACC-PRQ-SHOP-387-TEST"
	ORDER_NAME = "SAL-ORD-SHOP-387-TEST"

	def _request(self, status: str, reference_doctype: str = "Sales Order") -> PaymentRequest:
		self._request_names.add(self.REQUEST_NAME)
		pr = frappe.new_doc("Payment Request")
		pr.name = self.REQUEST_NAME
		pr.status = status
		pr.payment_request_type = "Inward"
		pr.reference_doctype = reference_doctype
		pr.reference_name = self.ORDER_NAME
		pr.grand_total = 387
		return pr

	def test_resolved_class_is_shop_over_erpnext(self):
		resolved = type(frappe.new_doc("Payment Request"))
		self.assertIs(resolved, ShopPaymentRequest)
		self.assertIn(PaymentRequest, resolved.__mro__)

	def test_verified_is_not_a_settled_status(self):
		self.assertNotIn("Verified", SETTLED_STATUSES)
		token = self._shop_cart(self.ORDER_NAME)
		self.assertTrue(token)
		pr = self._request("Requested")

		with patch.object(PaymentRequest, "set_as_paid") as set_as_paid, patch(AUTO_SEND) as auto_send:
			redirect = pr.on_payment_authorized("Verified")

		set_as_paid.assert_not_called()
		auto_send.assert_not_called()
		self.assertIsNone(redirect)

	def test_failed_and_none_are_silent(self):
		self._shop_cart(self.ORDER_NAME)
		for status in ("Failed", None):
			pr = self._request("Requested")
			with patch.object(PaymentRequest, "set_as_paid") as set_as_paid, patch(AUTO_SEND) as auto_send:
				redirect = pr.on_payment_authorized(status)
			set_as_paid.assert_not_called()
			auto_send.assert_not_called()
			self.assertIsNone(redirect)
		self.assertFalse(self._error_logs(self.REQUEST_NAME))

	def test_first_settlement_of_shop_order_delegates_sends_and_redirects(self):
		token = self._shop_cart(self.ORDER_NAME)
		pr = self._request("Requested")

		with patch.object(PaymentRequest, "set_as_paid") as set_as_paid, patch(AUTO_SEND) as auto_send:
			redirect = pr.on_payment_authorized("Completed")

		set_as_paid.assert_called_once_with()
		auto_send.assert_called_once_with(self.ORDER_NAME)
		self.assertEqual(redirect, f"/order-confirmation/{self.ORDER_NAME}?token={token}")
		self.assertFalse(self._error_logs(self.REQUEST_NAME))

	def test_second_settlement_logs_double_charge_and_does_not_send(self):
		token = self._shop_cart(self.ORDER_NAME)
		pr = self._request("Paid")

		with patch.object(PaymentRequest, "set_as_paid") as set_as_paid, patch(AUTO_SEND) as auto_send:
			redirect = pr.on_payment_authorized("Authorized")

		set_as_paid.assert_not_called()
		auto_send.assert_not_called()
		self.assertTrue(self._error_logs(self.REQUEST_NAME), "the double charge must leave a trace")
		# The payer still lands on their order.
		self.assertEqual(redirect, f"/order-confirmation/{self.ORDER_NAME}?token={token}")

	def test_sales_order_without_shop_cart_settles_but_is_not_sent(self):
		pr = self._request("Requested")

		with patch.object(PaymentRequest, "set_as_paid") as set_as_paid, patch(AUTO_SEND) as auto_send:
			redirect = pr.on_payment_authorized("Completed")

		set_as_paid.assert_called_once_with()
		auto_send.assert_not_called()
		self.assertIsNone(redirect, "a Desk or portal order returns ERPNext's redirect, not a Shop route")


class TestSettlementEndToEnd(SettlementTestCase):
	"""Real Sales Order / Sales Invoice, real Payment Request, real Payment Entry:
	the money is booked by ERPNext's code and booked once."""

	def setUp(self):
		super().setUp()
		self.company = frappe.defaults.get_global_default("company") or frappe.db.get_value(
			"Company", {}, "name"
		)
		self.assertTrue(self.company, "the test site needs a Company")
		self.currency = frappe.db.get_value("Company", self.company, "default_currency")
		self.payment_account = self._payment_account()
		self.customer = self._customer()
		self.item = self._item()

	# -- fixtures -------------------------------------------------------------

	def _payment_account(self) -> str:
		account = frappe.db.get_value("Company", self.company, "default_cash_account")
		if not account:
			account = frappe.db.get_value(
				"Account",
				{
					"company": self.company,
					"account_type": ["in", ["Cash", "Bank"]],
					"is_group": 0,
					"disabled": 0,
					"account_currency": self.currency,
				},
				"name",
			)
		self.assertTrue(account, f"company {self.company} needs a Cash or Bank account")
		return account

	def _customer(self) -> str:
		doc = frappe.get_doc(
			{
				"doctype": "Customer",
				"customer_name": "Shop 387 Settlement Customer",
				"customer_group": frappe.db.get_value("Customer Group", {"is_group": 0}, "name"),
				"territory": frappe.db.get_value("Territory", {"is_group": 0}, "name"),
				"email_id": TEST_EMAIL,
			}
		)
		doc.flags.ignore_mandatory = True
		doc.insert(ignore_permissions=True)
		return doc.name

	def _item(self) -> str:
		code = "SHOP-387-SETTLEMENT-ITEM"
		if not frappe.db.exists("Item", code):
			doc = frappe.get_doc(
				{
					"doctype": "Item",
					"item_code": code,
					"item_name": code,
					"item_group": frappe.db.get_value("Item Group", {"is_group": 0}, "name"),
					"stock_uom": frappe.db.get_value("UOM", {"name": "Nos"}) or "Unit",
					"is_stock_item": 0,
					"is_sales_item": 1,
				}
			)
			doc.flags.ignore_mandatory = True
			doc.insert(ignore_permissions=True)
		return code

	def _sales_order(self) -> str:
		so = frappe.get_doc(
			{
				"doctype": "Sales Order",
				"customer": self.customer,
				"company": self.company,
				"currency": self.currency,
				"transaction_date": nowdate(),
				"delivery_date": add_days(nowdate(), 1),
				"items": [{"item_code": self.item, "qty": 1, "rate": 387}],
			}
		)
		so.insert(ignore_permissions=True)
		so.submit()
		return so.name

	def _sales_invoice(self) -> str:
		si = frappe.get_doc(
			{
				"doctype": "Sales Invoice",
				"customer": self.customer,
				"company": self.company,
				"currency": self.currency,
				"posting_date": nowdate(),
				"due_date": nowdate(),
				"items": [{"item_code": self.item, "qty": 1, "rate": 387}],
			}
		)
		si.insert(ignore_permissions=True)
		si.submit()
		return si.name

	def _company_bank_account(self) -> tuple[str, str]:
		"""A company Bank Account and its ledger account. erpnext refuses to submit an Inward
		request naming neither a company Bank Account nor a Payment Gateway (framework#460), and a
		Bank Account needs a non-group ledger account of type Bank that no other Bank Account uses.
		Nothing here commits; the tearDown rollback removes it."""
		parent = frappe.db.get_value(
			"Account", {"company": self.company, "account_type": "Bank", "is_group": 1}, "name"
		) or frappe.db.get_value(
			"Account", {"company": self.company, "account_name": "Bank Accounts"}, "name"
		)
		ledger = frappe.get_doc(
			{
				"doctype": "Account",
				"account_name": f"Shop 387 Transfer {frappe.generate_hash(length=6)}",
				"company": self.company,
				"parent_account": parent,
				"account_type": "Bank",
				"account_currency": self.currency,
				"is_group": 0,
			}
		).insert(ignore_permissions=True)
		bank = frappe.get_doc(
			{"doctype": "Bank", "bank_name": f"Shop 387 Bank {frappe.generate_hash(length=6)}"}
		).insert(ignore_permissions=True)
		bank_account = frappe.get_doc(
			{
				"doctype": "Bank Account",
				"account_name": "Transfers",
				"bank": bank.name,
				"is_company_account": 1,
				"company": self.company,
				"account": ledger.name,
			}
		).insert(ignore_permissions=True)
		return bank_account.name, ledger.name

	def _payment_request(self, reference_doctype: str, reference_name: str) -> str:
		"""A submitted Inward request with the company bank account set and no gateway, so
		submit does not call out to a gateway; settlement is the code under test."""
		ref = frappe.get_doc(reference_doctype, reference_name)
		bank_account, ledger = self._company_bank_account()
		pr = frappe.new_doc("Payment Request")
		pr.update(
			{
				"payment_request_type": "Inward",
				"reference_doctype": reference_doctype,
				"reference_name": reference_name,
				"company": self.company,
				"currency": ref.currency,
				"party_account_currency": self.currency,
				"grand_total": ref.rounded_total or ref.grand_total,
				"party_type": "Customer",
				"party": self.customer,
				"bank_account": bank_account,
				"payment_account": ledger,
				"email_to": TEST_EMAIL,
				"subject": f"Payment Request for {reference_name}",
				"mute_email": 1,
			}
		)
		pr.insert(ignore_permissions=True)
		pr.submit()
		self._request_names.add(pr.name)
		return pr.name

	def _settle(self, request_name: str, status: str):
		# The gateway shape: a fresh load, then run_method (payfast/api/gateway.py).
		return frappe.get_doc("Payment Request", request_name).run_method("on_payment_authorized", status)

	def _payment_entries(self, reference_name: str) -> list[str]:
		return frappe.get_all(
			"Payment Entry Reference",
			filters={"reference_name": reference_name, "docstatus": 1},
			pluck="parent",
		)

	# -- tests ------------------------------------------------------------------

	def test_first_settlement_books_one_payment_entry_and_sends_shop_order(self):
		sales_order = self._sales_order()
		token = self._shop_cart(sales_order)
		request = self._payment_request("Sales Order", sales_order)

		with patch(AUTO_SEND) as auto_send:
			redirect = self._settle(request, "Completed")

		self.assertEqual(len(self._payment_entries(sales_order)), 1)
		self.assertEqual(frappe.db.get_value("Payment Request", request, "status"), "Paid")
		auto_send.assert_called_once_with(sales_order)
		self.assertEqual(redirect, f"/order-confirmation/{sales_order}?token={token}")
		self.assertFalse(self._error_logs(request))

	def test_second_settlement_logs_double_charge_and_books_nothing(self):
		sales_order = self._sales_order()
		self._shop_cart(sales_order)
		request = self._payment_request("Sales Order", sales_order)
		with patch(AUTO_SEND):
			self._settle(request, "Completed")

		with patch(AUTO_SEND) as auto_send:
			self._settle(request, "Completed")

		self.assertEqual(len(self._payment_entries(sales_order)), 1, "the Payment Entry is booked once")
		auto_send.assert_not_called()
		self.assertTrue(self._error_logs(request), "a double charge must leave an Error Log")

	def test_verified_books_nothing_and_leaves_status(self):
		sales_order = self._sales_order()
		self._shop_cart(sales_order)
		request = self._payment_request("Sales Order", sales_order)
		status_before = frappe.db.get_value("Payment Request", request, "status")

		with patch(AUTO_SEND) as auto_send:
			self._settle(request, "Verified")

		self.assertFalse(self._payment_entries(sales_order))
		self.assertEqual(frappe.db.get_value("Payment Request", request, "status"), status_before)
		auto_send.assert_not_called()

	def test_desk_sales_order_settles_but_is_not_sent(self):
		sales_order = self._sales_order()  # no Shop Cart: a Desk or portal-Pay order
		request = self._payment_request("Sales Order", sales_order)

		with patch(AUTO_SEND) as auto_send:
			redirect = self._settle(request, "Completed")

		self.assertEqual(len(self._payment_entries(sales_order)), 1)
		auto_send.assert_not_called()
		self.assertIsNone(redirect)

	def test_payfast_completed_on_sales_invoice_settles_like_erpnext(self):
		"""PayFast portal Pay and pr-reporter fee invoices: a Sales Invoice request
		settled with ``Completed``, the only status PayFast's ITN sends."""
		sales_invoice = self._sales_invoice()
		request = self._payment_request("Sales Invoice", sales_invoice)

		with patch(AUTO_SEND) as auto_send:
			redirect = self._settle(request, "Completed")

		self.assertEqual(len(self._payment_entries(sales_invoice)), 1)
		self.assertEqual(frappe.db.get_value("Payment Request", request, "status"), "Paid")
		self.assertEqual(frappe.db.get_value("Sales Invoice", sales_invoice, "outstanding_amount"), 0)
		auto_send.assert_not_called()
		self.assertIsNone(redirect)
		self.assertFalse(frappe.db.exists("Shop Fulfillment", {"sales_order": sales_invoice}))
