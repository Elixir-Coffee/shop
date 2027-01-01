import inspect
from contextlib import contextmanager

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils import add_days, cint, flt, nowdate, validate_email_address

from shop.storefront import cart as cart_module
from shop.storefront import pricing, stock


@frappe.whitelist(allow_guest=True, methods=["GET", "POST"], rate_limit=None)
def get_checkout_summary() -> dict:
	cart = cart_module.resolve_cart()
	settings = frappe.get_cached_doc("Shop Settings")
	methods = []
	if settings.enable_cod:
		methods.append({"method": "cod", "label": _("Cash on Delivery")})
	if settings.payment_gateway_account:
		methods.append({"method": "gateway", "label": _("Pay Online")})
	return {
		"cart": cart_module.cart_payload(cart),
		"payment_methods": methods,
		"currency": settings.currency,
		"prefill": checkout_prefill(),
		"addresses": saved_addresses(),
		"has_addresses": "true" if saved_addresses_exist() else None,
	}


PREFILL_FIELDS = (
	"email",
	"full_name",
	"phone",
	"address_line1",
	"address_line2",
	"city",
	"state",
	"country",
	"pincode",
)


def checkout_prefill() -> dict:
	"""Signed-in customers get their details back instead of an empty form."""
	prefill = dict.fromkeys(PREFILL_FIELDS, "")
	user = frappe.session.user
	if user in ("Guest", None, "Administrator"):
		return prefill
	from shop.storefront.orders import session_email

	prefill["email"] = session_email() or ""
	prefill["full_name"] = frappe.db.get_value("User", user, "full_name") or ""
	from shop.storefront.orders import session_customers

	customers = session_customers()
	if not customers:
		return prefill
	prefill["phone"] = contact_phone() or ""
	address = last_shipping_address(customers)
	for field, value in (address or {}).items():
		prefill[field] = value or ""
	return prefill


def contact_phone() -> str | None:
	from shop.storefront.orders import session_contacts

	for contact in session_contacts():
		phone = frappe.db.get_value("Contact", contact, "mobile_no") or frappe.db.get_value(
			"Contact", contact, "phone"
		)
		if phone:
			return phone
	return None


ADDRESS_FIELDS = ("address_line1", "address_line2", "city", "state", "country", "pincode")


def saved_addresses_exist() -> bool:
	return len(saved_addresses()) > 1


def saved_addresses() -> list[dict]:
	"""Every address this customer has shipped to, newest first, plus a blank entry."""
	from shop.storefront.orders import session_customers

	if frappe.session.user in ("Guest", None, "Administrator"):
		return []
	customers = session_customers()
	if not customers:
		return []
	links = frappe.get_all(
		"Dynamic Link",
		filters={"parenttype": "Address", "link_doctype": "Customer", "link_name": ["in", customers]},
		pluck="parent",
	)
	if not links:
		return []
	rows = frappe.get_all(
		"Address",
		filters={"name": ["in", links]},
		fields=["name", *ADDRESS_FIELDS],
		order_by="modified desc",
		limit=6,
	)
	for row in rows:
		row.line = ", ".join(str(row[field]) for field in ("address_line1", "city", "pincode") if row.get(field))
	rows.append(frappe._dict({"name": "", "line": _("Enter a new address")}))
	return rows


def last_shipping_address(customers: list[str]) -> dict | None:
	links = frappe.get_all(
		"Dynamic Link",
		filters={"parenttype": "Address", "link_doctype": "Customer", "link_name": ["in", customers]},
		pluck="parent",
	)
	if not links:
		return None
	rows = frappe.get_all(
		"Address",
		filters={"name": ["in", links]},
		fields=["address_line1", "address_line2", "city", "state", "country", "pincode"],
		order_by="modified desc",
		limit=1,
	)
	return rows[0] if rows else None


ADDRESS_INPUT_FIELDS = ("address_line1", "address_line2", "city", "state", "country", "pincode")


def _address_input(address) -> dict:
	"""The address fields a quote may read, as plain strings (never a filter list)."""
	if not isinstance(address, dict):
		return {}
	return {
		field: address[field].strip()[:140]
		for field in ADDRESS_INPUT_FIELDS
		if isinstance(address.get(field), str) and address[field].strip()
	}


def _plain(value, limit: int = 140) -> str | None:
	return value.strip()[:limit] or None if isinstance(value, str) else None


def _order_value(cart) -> float:
	"""Products less the coupon: the basis the cart and the order decide delivery on."""
	cart_module.refresh_rates(cart)
	subtotal = sum(flt(row.rate) * flt(row.qty) for row in cart.items)
	return subtotal - cart_module.applied_discount(cart, subtotal)[1]


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=60, seconds=60)
def get_shipping_options(address: dict | None = None, phone: str | None = None, pickup_point: str | None = None) -> dict:
	"""The delivery options for the shopper's cart and the address typed at checkout.

	PR-Foundry fork patch (PR-Foundry/framework#396). Read-only: nothing is saved,
	and ``place_order`` quotes again before it charges. ``providers`` is false on a
	site with no ``shop_shipping_quotes`` hook, so the page shows no picker there.
	"""
	cart = cart_module.resolve_cart()
	if not cart or not cart.items:
		return {"providers": cart_module.has_shipping_providers(), "options": [], "unavailable": ""}
	order_value = _order_value(cart)
	payload = cart_module.cart_payload(cart)
	base_total = flt(payload["subtotal"]) + flt(payload["extra_total"]) - flt(payload["discount"])
	options = []
	for option in cart_module.shipping_options(
		cart_module.cart_products(cart), order_value, _address_input(address), _plain(phone, 40), _plain(pickup_point)
	):
		public = cart_module.public_option(option)
		if option["amount"] is not None:
			public["formatted_amount"] = (
				pricing.format_amount(option["amount"]) if option["amount"] else _("Free")
			)
			public["formatted_total"] = pricing.format_amount(base_total + option["amount"])
		options.append(public)
	unavailable = ""
	if not options and cart_module.shipping_decided_at_checkout():
		cart_module.report_no_delivery()
		unavailable = _(NO_DELIVERY)
	return {"providers": cart_module.has_shipping_providers(), "options": options, "unavailable": unavailable}


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=120, seconds=60)
def search_pickup_points(option: str, query: str | None = None, lat: float | None = None, lng: float | None = None) -> list:
	"""Pickup points (lockers) for an option that needs one, from its provider.

	PR-Foundry fork patch (PR-Foundry/framework#396). The provider is found by the
	option key in the ``shop_pickup_point_search`` dict hook, so the browser never
	names a Python path. Each result is ``{"code", "name", "address"}``.
	"""
	if not isinstance(option, str):
		frappe.throw(_("Choose a delivery option first."))
	paths = frappe.get_hooks(cart_module.PICKUP_SEARCH_HOOK) or {}
	path = paths.get(option)
	if not path:
		return []
	path = path[-1] if isinstance(path, list) else path
	search = frappe.get_attr(path)
	kwargs = {"query": _plain(query, 80), "lat": lat, "lng": lng}
	# The company lets the provider return nothing where it does not serve (round 4). It is
	# passed only to a search that takes it, so a provider written before it keeps working.
	if "company" in inspect.signature(search).parameters:
		kwargs["company"] = frappe.get_cached_doc("Shop Settings").company
	results = search(**kwargs) or []
	return [
		{"code": str(row.get("code")), "name": str(row.get("name") or ""), "address": str(row.get("address") or "")}
		for row in results[:50]
		if isinstance(row, dict) and row.get("code")
	]


SHIPPING_CHOICE_REQUIRED = "Choose a delivery option."
NO_DELIVERY = "We can't deliver to this address online right now. Please contact the shop."
SHIPPING_PRICE_CHANGED = (
	"The delivery price changed from {0} to {1}. The new price is shown now; please check it and place your order again."
)


class ShippingPriceChanged(frappe.ValidationError):
	"""The quote no longer matches the price the page showed; storefront.js re-quotes on it."""


def resolve_shipping(cart, customer: dict, address: dict, shipping_option, pickup_point, shipping_amount) -> dict | None:
	"""The chosen delivery, quoted again now; ``None`` means Shop's flat rate, as upstream.

	PR-Foundry fork patch (PR-Foundry/framework#396). A provider option must have
	been seen by the shopper at the price it now costs: ``shipping_amount`` is what
	the page showed, and a different quote is refused rather than charged.
	"""
	option = _plain(shipping_option)
	if not cart_module.has_shipping_providers():
		# Upstream: no providers, the flat rate whatever the page sent.
		return None
	products, order_value = cart_module.cart_products(cart), _order_value(cart)
	phone, typed = _plain(customer.get("phone"), 40), _address_input(address)
	if not option:
		if cart_module.shipping_decided_at_checkout():
			if not cart_module.shipping_options(products, order_value, typed, phone, _plain(pickup_point)):
				# Nothing to choose: say so plainly; the operator is told (review I3).
				cart_module.report_no_delivery()
				frappe.throw(_(NO_DELIVERY), title=_("Delivery unavailable"))
			frappe.throw(_(SHIPPING_CHOICE_REQUIRED), title=_("Delivery not chosen"))
		return None
	chosen = cart_module.chosen_shipping(products, order_value, option, typed, phone, _plain(pickup_point))
	shown = flt(shipping_amount) if shipping_amount not in (None, "") and not isinstance(shipping_amount, bool) else None
	if option == cart_module.FLAT_OPTION:
		# The flat rate is Shop's own row; it is checked against what the page showed when
		# the page sent a figure (review M9), and booked by apply_shipping as upstream.
		if shown is not None and not _same_money(shown, chosen["amount"]):
			_refuse_changed_price(shown, chosen["amount"])
		return None
	if shown is None or not _same_money(shown, chosen["amount"]):
		_refuse_changed_price(shown, chosen["amount"])
	return chosen


def _same_money(a: float, b: float) -> bool:
	precision = frappe.get_precision("Sales Taxes and Charges", "tax_amount") or 2
	return flt(a, precision) == flt(b, precision)


def _refuse_changed_price(shown, amount) -> None:
	frappe.throw(
		_(SHIPPING_PRICE_CHANGED).format(pricing.format_amount(shown or 0), pricing.format_amount(amount)),
		title=_("Delivery price changed"),
		exc=ShippingPriceChanged,
	)


@frappe.whitelist(allow_guest=True, methods=["POST"])
# generous enough for shoppers sharing an office or campus network
@rate_limit(limit=30, seconds=60)
def place_order(
	customer: dict,
	address: dict,
	payment_method: str = "cod",
	shipping_option: str | None = None,
	pickup_point: str | None = None,
	shipping_amount: float | None = None,
) -> dict:
	cart = cart_module.resolve_cart()
	validate_order(cart, customer, payment_method)
	# Quoted before anything is written: a refused delivery leaves no Customer behind.
	shipping = resolve_shipping(cart, customer, address, shipping_option, pickup_point, shipping_amount)
	# Runs as the shopper (PR-Foundry/framework#388). Only the two ERPNext writes
	# that check permissions no shopper holds elevate, each inside its own helper.
	party = get_or_create_customer(customer)
	shipping_address = create_address(party, customer, address)
	sales_order = create_sales_order(cart, party, shipping_address, shipping=shipping)
	if shipping:
		cart.shipping_option = shipping["key"]
		cart.shipping_pickup_point = _plain(pickup_point)
	convert_cart(cart, sales_order)
	confirmation_url = f"/order-confirmation/{sales_order.name}?token={cart.token}"
	queue_confirmation_email(sales_order, customer["email"], confirmation_url)
	response = {
		"sales_order": sales_order.name,
		"confirmation_url": confirmation_url,
	}
	if payment_method == "gateway":
		response["payment_url"] = create_payment_request(sales_order, customer)
	return response


def queue_confirmation_email(sales_order, email: str, confirmation_url: str):
	try:
		frappe.sendmail(
			recipients=[email],
			subject=_("Your order {0} is confirmed").format(sales_order.name),
			message=confirmation_email_html(sales_order, confirmation_url),
			reference_doctype="Sales Order",
			reference_name=sales_order.name,
		)
	except Exception:
		frappe.log_error(title="Order confirmation email failed")


def confirmation_email_html(sales_order, confirmation_url: str) -> str:
	from shop.storefront import pricing

	settings = frappe.get_cached_doc("Shop Settings")
	rows = "".join(
		f"<tr><td style='padding:6px 0'>{frappe.utils.escape_html(row.item_name)} × {frappe.utils.cint(row.qty)}</td>"  # noqa: RUF001 (a real multiplication sign in the email)
		f"<td style='padding:6px 0;text-align:right'>{pricing.format_amount(row.amount)}</td></tr>"
		for row in sales_order.items
	)
	discount = (
		f"<tr><td style='padding:6px 0'>Discount</td>"
		f"<td style='padding:6px 0;text-align:right'>-{pricing.format_amount(sales_order.discount_amount)}</td></tr>"
		if sales_order.discount_amount
		else ""
	)
	return f"""
	<p>Thank you for your order at {frappe.utils.escape_html(settings.store_name or "our store")}.</p>
	<table style="width:100%;max-width:480px;border-collapse:collapse">
		{rows}{discount}
		<tr><td style="padding:10px 0;font-weight:bold;border-top:1px solid #ddd">Total</td>
		<td style="padding:10px 0;font-weight:bold;text-align:right;border-top:1px solid #ddd">
		{pricing.format_amount(sales_order.grand_total)}</td></tr>
	</table>
	<p><a href="{frappe.utils.get_url(confirmation_url)}">View your order</a></p>
	"""


SHOPPER_FLAG = "shop_shopper"
"""``frappe.flags`` key naming the real person while Shop runs a write elevated.

Public contract (PR-Foundry/framework#388, documented in ``docs/hooks.md``): inside
``elevated()`` the session user is Administrator, so an app that must know who is
really checking out (returnables shows staff-only warnings) reads this flag first.
It holds the shopper's user id, or "Guest". It is unset outside an elevation.
"""


def shopper() -> str | None:
	"""The real person behind the current Shop elevation, or None outside one."""
	return frappe.flags.get(SHOPPER_FLAG)


@contextmanager
def elevated():
	"""Run one ERPNext write as Administrator, keeping the shopper's identity visible.

	PR-Foundry fork patch (PR-Foundry/framework#388). Upstream wrapped the whole
	checkout in this, so every permission check and every other app's rule on the
	path saw Administrator, and ``set_user`` emptied ``session.data.user_type``.
	Now only the Sales Order insert/submit and the Payment Request (ERPNext checks
	Account, Item and Payment Request permissions no shopper role holds) run inside
	it, after every input has been validated as the shopper.

	Inside the block ``frappe.flags.shop_shopper`` names the real person and
	``session.data`` keeps the shopper's ``user_type``. On the way out the caller's
	whole identity comes back: ``set_user`` first (it drops every user-derived
	cache, ``user_perms`` included), then the three request facts it destroys
	(``sid``, ``data``, ``form_dict``), or the response reissues a broken sid
	cookie and logs the shopper out (framework#255, pos#609).
	"""
	session = frappe.local.session
	original_user = session.user
	original_sid = session.sid
	original_data = session.data
	original_form_dict = frappe.local.form_dict
	outer_shopper = frappe.flags.get(SHOPPER_FLAG)

	try:
		# Inside the try, so a failure part-way through the switch still restores.
		# A nested elevation keeps the outermost real person, never "Administrator".
		frappe.flags[SHOPPER_FLAG] = outer_shopper or original_user or "Guest"
		frappe.set_user("Administrator")  # nosemgrep: frappe-setuser
		frappe.local.session.data = frappe._dict(original_data or {})
		yield
	finally:
		frappe.set_user(original_user)  # nosemgrep: frappe-setuser
		frappe.local.session.sid = original_sid
		frappe.local.session.data = original_data
		frappe.local.form_dict = original_form_dict
		if outer_shopper:
			frappe.flags[SHOPPER_FLAG] = outer_shopper
		else:
			frappe.flags.pop(SHOPPER_FLAG, None)


def validate_order(cart, customer: dict, payment_method: str):
	if not cart or not cart.items:
		frappe.throw(_("Your cart is empty"))
	settings = frappe.get_cached_doc("Shop Settings")
	if payment_method == "cod" and not settings.enable_cod:
		frappe.throw(_("Cash on Delivery is not available"))
	if payment_method == "gateway" and not settings.payment_gateway_account:
		frappe.throw(_("Online payment is not available"))
	validate_email_address(customer.get("email"), throw=True)
	if not customer.get("full_name"):
		frappe.throw(_("Name is required"))
	validate_stock(cart)


def validate_stock(cart):
	settings = frappe.get_cached_doc("Shop Settings")
	for row in cart.items:
		cart_module.validate_purchasable(row.item_code)
		if settings.allow_out_of_stock:
			continue
		if not frappe.get_cached_value("Item", row.item_code, "is_stock_item"):
			continue
		available = stock.get_stock([row.item_code]).get(row.item_code, 0)
		if available < flt(row.qty):
			frappe.throw(_("Only {0} of {1} left in stock").format(int(available), row.item_code))


def get_or_create_customer(customer: dict) -> str:
	email = customer["email"].strip().lower()
	existing = find_customer_by_email(email)
	if existing:
		return existing
	party = frappe.get_doc(
		{
			"doctype": "Customer",
			"customer_name": customer["full_name"],
			"customer_type": "Individual",
		}
	).insert(ignore_permissions=True)
	create_contact(party.name, customer, email)
	return party.name


def find_customer_by_email(email: str) -> str | None:
	"""The Customer a Contact holding ``email`` belongs to.

	Only a Contact with a Customer Dynamic Link counts: a link-less Contact that holds
	someone's address would otherwise hide their real Contact and make guest checkout
	create a duplicate Customer (framework#468). Ordered so the pick is repeatable.
	"""
	rows = frappe.db.sql(
		"""
		SELECT dl.link_name
		FROM `tabContact Email` ce
		JOIN `tabDynamic Link` dl
			ON dl.parent = ce.parent AND dl.parenttype = 'Contact' AND dl.link_doctype = 'Customer'
		WHERE ce.email_id = %s AND ce.parenttype = 'Contact'
		ORDER BY ce.creation, ce.name, dl.idx
		LIMIT 1
		""",
		(email,),
	)
	return rows[0][0] if rows else None


def create_contact(party: str, customer: dict, email: str):
	contact = frappe.get_doc(
		{
			"doctype": "Contact",
			"first_name": customer["full_name"],
			"links": [{"link_doctype": "Customer", "link_name": party}],
		}
	)
	contact.add_email(email, is_primary=True)
	if customer.get("phone"):
		contact.add_phone(customer["phone"], is_primary_mobile_no=True)
	contact.insert(ignore_permissions=True)


def create_address(party: str, customer: dict, address: dict):
	address = _address_input(address)
	existing = find_address(party, address)
	if existing:
		# bump modified so saved addresses stay ordered by last use
		frappe.db.set_value("Address", existing, "modified", frappe.utils.now())
		return frappe.get_doc("Address", existing)
	doc = frappe.get_doc(
		{
			"doctype": "Address",
			"address_title": customer["full_name"],
			"address_type": "Shipping",
			"address_line1": address.get("address_line1"),
			"address_line2": address.get("address_line2"),
			"city": address.get("city"),
			"state": address.get("state"),
			"country": address.get("country") or frappe.db.get_default("country"),
			"pincode": address.get("pincode"),
			"phone": customer.get("phone"),
			"email_id": customer.get("email"),
			"links": [{"link_doctype": "Customer", "link_name": party}],
		}
	)
	doc.insert(ignore_permissions=True)
	return doc


def find_address(party: str, address: dict) -> str | None:
	"""An existing Address of this party with the same line, city, postal code and country.

	The country is part of the match (PR-Foundry/framework#396, review M6): delivery is
	quoted on the address as typed, and a door delivery must not land on an older foreign
	Address that shares a street, city and postal code.
	"""
	# Plain strings only: a list in a filter value is read as an operator and would match any address.
	address = _address_input(address)
	links = frappe.get_all(
		"Dynamic Link",
		filters={"parenttype": "Address", "link_doctype": "Customer", "link_name": party},
		pluck="parent",
	)
	if not links:
		return None
	return frappe.db.get_value(
		"Address",
		{
			"name": ["in", links],
			"address_line1": address.get("address_line1"),
			"city": address.get("city"),
			"pincode": address.get("pincode"),
			"country": address.get("country") or frappe.db.get_default("country"),
		},
	)


def create_sales_order(cart, party: str, shipping_address, shipping: dict | None = None):
	settings = frappe.get_cached_doc("Shop Settings")
	cart_module.refresh_rates(cart)
	_coupon, discount = cart_module.applied_discount(
		cart, sum(flt(row.rate) * flt(row.qty) for row in cart.items)
	)
	company_currency = frappe.get_cached_value("Company", settings.company, "default_currency")
	sales_order = frappe.get_doc(
		{
			"doctype": "Sales Order",
			"company": settings.company,
			"customer": party,
			"order_type": "Sales",
			"delivery_date": add_days(nowdate(), 3),
			"selling_price_list": settings.price_list,
			"currency": settings.currency or company_currency,
			"conversion_rate": 1,
			"plc_conversion_rate": 1,
			"customer_address": shipping_address.name,
			"shipping_address_name": shipping_address.name,
			"items": [
				{
					"item_code": row.item_code,
					"qty": row.qty,
					"rate": row.rate,
					"warehouse": settings.default_warehouse,
				}
				for row in cart.items
			],
		}
	)
	if discount:
		sales_order.apply_discount_on = "Grand Total"
		sales_order.discount_amount = discount
	apply_taxes(sales_order, settings)
	# Shipping is decided on the products alone, as the cart decides it, so the
	# extra lines (refundable deposits) go on after it (PR-Foundry/framework#388).
	apply_shipping(sales_order, settings, discount, shipping)
	for line in cart_module.extra_lines(cart):
		sales_order.append(
			"items",
			{
				"item_code": line["item_code"],
				"qty": line["qty"],
				"rate": line["rate"],
				"warehouse": settings.default_warehouse,
			},
		)
	sales_order.flags.ignore_permissions = True
	with elevated():
		_insert_order(sales_order, coupon_applied=bool(discount))
	if shipping:
		check_shipping_charged(sales_order, shipping)
	check_order_allowed(sales_order)
	with elevated():
		sales_order.submit()
	if shipping:
		# Submit validates again (the rule re-applies, other apps' hooks run): the charge
		# the Payment Request is made from must still be the quote (review M4).
		check_shipping_charged(sales_order, shipping)
	if discount:
		from shop.storefront import coupons

		coupons.redeem(cart.coupon_code)
	return sales_order


COUPON_WITH_DEPOSITS_REFUSAL = "This coupon can't be used on an order with container deposits."


def _insert_order(sales_order, coupon_applied: bool) -> None:
	"""Insert the order; a coupon ERPNext cannot keep off the deposits is refused plainly.

	PR-Foundry/framework#394: the erpnext fork refuses an order discount it cannot move
	off deposit lines without changing a tax (DiscountNotMovableError), in copy written
	for staff. Here the discount is always the shopper's coupon, so they are told what to
	do: remove it. (framework#395 makes the rule a per-company setting.)
	"""
	try:
		from erpnext.accounts.discount_exempt_rows import DiscountNotMovableError
	except ImportError:  # an erpnext without the fork patch never raises it
		DiscountNotMovableError = None
	log = frappe.local.message_log
	queued = len(log)
	try:
		sales_order.insert(ignore_permissions=True)
	except Exception as refused:
		if coupon_applied and DiscountNotMovableError and isinstance(refused, DiscountNotMovableError):
			del log[queued:]
			frappe.throw(_(COUPON_WITH_DEPOSITS_REFUSAL), title=_("Coupon not applied"))
		raise


CREDIT_LIMIT_REFUSAL = "This order is over your credit limit. Please contact us to place it."
APPROVAL_REFUSAL = "This order needs approval before it can be placed. Please contact us."


def check_order_allowed(sales_order) -> None:
	"""Run ERPNext's submit-time money controls as the shopper, before the elevated submit.

	PR-Foundry fork patch (PR-Foundry/framework#388). SalesOrder.on_submit runs
	the credit-limit check and the Authorization Rule check, and both decide on
	frappe.get_roles() and the session user. Inside elevated() those are
	Administrator's, so both passed for every shopper. Here they run on the
	inserted draft as the shopper, with ERPNext's own functions:

	- check_credit_limit with extra_amount = this order's
	  base_grand_total, which is exactly what get_customer_outstanding
	  counts for the order once it is submitted; the bypass is decided by
	  is_sales_order_credit_check_bypassed, the helper SalesOrder.check_credit_limit
	  uses, so a Customer Group's 'bypass at Sales Order' counts as well as the
	  Customer's own;
	- Authorization Control.validate_approving_authority with the same
	  arguments on_submit passes.

	ERPNext's refusals name the Customer, its outstanding and the credit
	controllers' email addresses. A shopper (often a guest) gets plain copy instead.
	"""
	from erpnext.selling.doctype.customer.customer import (
		check_credit_limit,
		is_sales_order_credit_check_bypassed,
	)

	if not is_sales_order_credit_check_bypassed(sales_order.customer, sales_order.company):
		_refuse_plainly(
			lambda: check_credit_limit(
				sales_order.customer, sales_order.company, extra_amount=sales_order.base_grand_total
			),
			_(CREDIT_LIMIT_REFUSAL),
		)
	_refuse_plainly(
		lambda: frappe.get_cached_doc("Authorization Control").validate_approving_authority(
			sales_order.doctype, sales_order.company, sales_order.base_grand_total, sales_order
		),
		_(APPROVAL_REFUSAL),
	)


def _refuse_plainly(check, message: str) -> None:
	"""Run check; on its refusal, drop ERPNext's internal messages and refuse with message."""
	log = frappe.local.message_log
	queued = len(log)
	try:
		check()
	except frappe.ValidationError:
		del log[queued:]
		frappe.throw(message, title=_("Order not placed"))


def apply_taxes(sales_order, settings):
	if not settings.tax_template:
		return
	from erpnext.accounts.services.taxes import get_taxes_and_charges

	sales_order.taxes_and_charges = settings.tax_template
	for tax in get_taxes_and_charges("Sales Taxes and Charges Template", settings.tax_template) or []:
		sales_order.append("taxes", tax)


def apply_shipping(sales_order, settings, discount: float, chosen: dict | None = None):
	"""Book delivery on the order with ERPNext's own charge mechanisms; Shop adds no sums.

	``chosen`` is a provider's quoted option (PR-Foundry/framework#396). With a
	``shipping_rule`` the order names that ERPNext Shipping Rule and ERPNext's
	``calculate_shipping_charges`` adds its row during validation; the provider's
	``order_fields`` tell its rule what was quoted. Otherwise the option's amount is
	an Actual charge on Shop's shipping account, as the flat rate is.
	"""
	if chosen:
		if chosen.get("shipping_rule"):
			sales_order.update(_provider_order_fields(chosen))
			sales_order.shipping_rule = chosen["shipping_rule"]
			return
		if not settings.shipping_account:
			frappe.throw(_("Delivery is not set up on this store."), title=_("Delivery unavailable"))
		shipping = flt(chosen["amount"])
	else:
		subtotal = sum(flt(row.qty) * flt(row.rate) for row in sales_order.items)
		shipping = cart_module.shipping_charge(subtotal - flt(discount))
	if not shipping:
		return
	sales_order.append(
		"taxes",
		{
			"charge_type": "Actual",
			"account_head": settings.shipping_account,
			"description": _("Shipping"),
			"tax_amount": shipping,
		},
	)


def _provider_order_fields(chosen: dict) -> dict:
	"""Only custom fields: a provider records its own facts, never the order's money or party."""
	meta = frappe.get_meta("Sales Order")
	fields = {}
	for fieldname, value in chosen.get("order_fields", {}).items():
		field = meta.get_field(fieldname)
		if not field or not field.get("is_custom_field"):
			cart_module._refuse_shipping(
				f"{chosen['key']} asked to set {fieldname!r}, which is not a custom field of Sales Order", []
			)
		fields[fieldname] = value
	return fields


SHIPPING_NOT_CHARGED = "Shop shipping charge mismatch"


def shipping_charged(sales_order) -> float:
	"""The delivery charge on an order: Shop's own row, or its Shipping Rule's rows."""
	rule_account = (
		frappe.db.get_value("Shipping Rule", sales_order.shipping_rule, "account") if sales_order.get("shipping_rule") else None
	)
	# Shop's own row is found by its description in any case or language, as upstream's
	# label did, so past orders keep their figure after the shipping account changes or
	# when the page renders in another language (review M8).
	labels = {"shipping", _("Shipping").strip().lower()}
	return sum(
		flt(row.tax_amount)
		for row in sales_order.taxes
		if row.charge_type == "Actual"
		and (
			(rule_account and row.account_head == rule_account)
			or (row.description or "").strip().lower() in labels
		)
	)


def check_shipping_charged(sales_order, chosen: dict) -> None:
	"""Refuse an order whose booked delivery is not the quote the shopper accepted.

	The quote and the order's charge come from one provider, but through two paths (the
	hook and its Shipping Rule). If they ever part, the shopper would pay a figure they
	were never shown, so the order is not placed and the operator is told why.
	"""
	precision = sales_order.precision("total_taxes_and_charges") or 2
	booked = flt(shipping_charged(sales_order), precision)
	quoted = flt(chosen["amount"], precision)
	if booked == quoted:
		return
	frappe.log_error(
		title=SHIPPING_NOT_CHARGED,
		message=f"Option {chosen['key']} quoted {quoted}, the draft order booked {booked}.",
	)
	frappe.throw(_("Delivery could not be priced. Please try again later."), title=_("Delivery unavailable"))


def convert_cart(cart, sales_order):
	cart.status = "Converted"
	cart.sales_order = sales_order.name
	cart.save(ignore_permissions=True)


def create_payment_request(sales_order, customer: dict) -> str | None:
	from erpnext.accounts.doctype.payment_request.payment_request import make_payment_request

	settings = frappe.get_cached_doc("Shop Settings")
	# make_payment_request checks Payment Request create and Sales Order read, which
	# no shopper holds; the order is the one this request just placed.
	with elevated():
		payment_request = make_payment_request(
			dt="Sales Order",
			dn=sales_order.name,
			recipient_id=customer.get("email"),
			payment_gateway_account=settings.payment_gateway_account,
			submit_doc=1,
			mute_email=1,
			return_doc=1,
		)
		return payment_request.get_payment_url()
