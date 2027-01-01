import frappe
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils import add_days, flt, nowdate
from frappe.utils.caching import request_cache

from shop.storefront import pricing

CART_COOKIE = "shop_cart_token"
MAX_CART_ITEMS = 50
ABANDON_AFTER_DAYS = 30
DELETE_AFTER_DAYS = 90


@frappe.whitelist(allow_guest=True, methods=["GET", "POST"], rate_limit=None)
def get_cart() -> dict:
	return cart_payload(resolve_cart())


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=60, seconds=60)
def add_item(item_code: str, qty: float = 1) -> dict:
	shop_product = validate_purchasable(item_code)
	cart = resolve_cart(create=True)
	row = find_row(cart, item_code)
	if row:
		row.qty += max(flt(qty), 1)
	elif len(cart.items) >= MAX_CART_ITEMS:
		frappe.throw(_("Cart is full"))
	else:
		cart.append("items", {"item_code": item_code, "shop_product": shop_product, "qty": max(flt(qty), 1)})
	save_cart(cart)
	return cart_payload(cart)


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=60, seconds=60)
def set_qty(item_code: str, qty: float) -> dict:
	cart = resolve_cart()
	if not cart:
		return cart_payload(None)
	row = find_row(cart, item_code)
	if row:
		if flt(qty) > 0:
			row.qty = flt(qty)
		else:
			cart.remove(row)
		save_cart(cart)
	return cart_payload(cart)


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=20, seconds=60)
def apply_coupon(code: str) -> dict:
	from shop.storefront import coupons

	cart = resolve_cart()
	if not cart or not cart.items:
		frappe.throw(_("Your cart is empty"))
	refresh_rates(cart)
	coupon = coupons.resolve(code)
	coupons.discount_for(coupon, sum(flt(row.rate) * flt(row.qty) for row in cart.items))
	cart.coupon_code = coupon.name
	cart.save(ignore_permissions=True)
	return cart_payload(cart)


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=60, seconds=60)
def remove_coupon() -> dict:
	cart = resolve_cart()
	if cart and cart.coupon_code:
		cart.coupon_code = None
		cart.save(ignore_permissions=True)
	return cart_payload(cart)


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=60, seconds=60)
def clear() -> dict:
	cart = resolve_cart()
	if cart:
		cart.items = []
		save_cart(cart)
	return cart_payload(cart)


def resolve_cart(create: bool = False):
	cart = find_cart()
	if cart or not create:
		return cart
	cart = frappe.new_doc("Shop Cart")
	if not is_guest():
		cart.user = frappe.session.user
	cart.insert(ignore_permissions=True)
	set_cart_cookie(cart)
	return cart


def find_cart():
	token = request_token()
	if token:
		name = frappe.db.get_value("Shop Cart", {"token": token, "status": "Active"})
		if name:
			return frappe.get_doc("Shop Cart", name)
	if not is_guest():
		name = frappe.db.get_value(
			"Shop Cart", {"user": frappe.session.user, "status": "Active"}
		)
		if name:
			return frappe.get_doc("Shop Cart", name)
	return None


def save_cart(cart):
	refresh_rates(cart)
	cart.save(ignore_permissions=True)
	set_cart_cookie(cart)


def refresh_rates(cart):
	prices = pricing.get_prices([row.item_code for row in cart.items])
	for row in cart.items:
		row.rate = prices.get(row.item_code, {}).get("rate", 0)


def cart_payload(cart) -> dict:
	if not cart or not cart.items:
		return {
			"items": [],
			"item_count": 0,
			"is_empty": True,
			"subtotal": 0,
			"formatted_subtotal": pricing.format_amount(0),
			"extra_lines": [],
			"extra_total": 0,
			"formatted_extra_total": pricing.format_amount(0),
			"coupon": None,
			"discount": 0,
			"total": 0,
			"formatted_total": pricing.format_amount(0),
		}
	products = product_details(cart)
	items = []
	subtotal = 0.0
	for row in cart.items:
		amount = flt(row.rate) * flt(row.qty)
		subtotal += amount
		items.append(
			{
				"item_code": row.item_code,
				"qty": display_qty(row.qty),
				"rate": row.rate,
				"formatted_rate": pricing.format_amount(row.rate),
				"amount": amount,
				"formatted_amount": pricing.format_amount(amount),
				**products.get(row.shop_product, {}),
			}
		)
	coupon, discount = applied_discount(cart, subtotal)
	# With a shipping-quote provider and no flat rate, delivery is priced at checkout,
	# once there is an address: the cart shows no figure rather than a false "Free".
	shipping_pending = shipping_decided_at_checkout()
	shipping = 0.0 if shipping_pending else shipping_charge(subtotal - discount)
	extras = []
	extra_total = 0.0
	for line in extra_lines(cart):
		amount = flt(line["rate"]) * flt(line["qty"])
		extra_total += amount
		extras.append(
			{
				**line,
				"qty": display_qty(line["qty"]),
				"formatted_rate": pricing.format_amount(line["rate"]),
				"amount": amount,
				"formatted_amount": pricing.format_amount(amount),
			}
		)
	# Extra lines (deposits) are left out of the coupon and the free-shipping test,
	# as on the order: ERPNext leaves rows registered with erpnext_discount_exempt_items
	# out of the coupon spread and its Pricing Rules (framework#394, docs/hooks.md).
	total = subtotal + extra_total - discount + shipping
	return {
		"items": items,
		"item_count": display_qty(sum(flt(row.qty) for row in cart.items)),
		"is_empty": False,
		"subtotal": subtotal,
		"formatted_subtotal": pricing.format_amount(subtotal),
		"extra_lines": extras,
		"extra_total": extra_total,
		"formatted_extra_total": pricing.format_amount(extra_total),
		"coupon": coupon,
		"discount": discount,
		"formatted_discount": pricing.format_amount(discount),
		"shipping": shipping,
		"formatted_shipping": _("Calculated at checkout")
		if shipping_pending
		else (pricing.format_amount(shipping) if shipping else "Free"),
		"shipping_pending": shipping_pending,
		"total": total,
		"formatted_total": pricing.format_amount(total),
	}


EXTRA_LINES_HOOK = "shop_cart_extra_lines"
EXTRA_LINE_REFUSED = "Shop extra cart line refused"


def extra_lines(cart) -> list[dict]:
	"""Lines other apps charge with the cart's products, such as container deposits.

	PR-Foundry fork patch (PR-Foundry/framework#388); the hook is documented in
	``docs/hooks.md``. Each ``shop_cart_extra_lines`` hook is called with the cart's
	product lines and the Shop company and price list, and returns the lines its
	app will charge on the Sales Order. The cart shows them and counts them in its
	total, and ``create_sales_order`` books them as given, so the shopper pays what
	the cart showed. Shop prices nothing here: each rate is the provider's own.
	"""
	if not cart or not cart.items:
		return []
	settings = frappe.get_cached_doc("Shop Settings")
	products = [{"item_code": row.item_code, "qty": flt(row.qty)} for row in cart.items]
	lines = []
	for path in frappe.get_hooks(EXTRA_LINES_HOOK):
		try:
			provided = frappe.get_attr(path)(
				products=[dict(p) for p in products],
				company=settings.company,
				price_list=settings.price_list,
			)
		except Exception:
			_refuse_extra_lines(f"{path} failed", products, frappe.get_traceback())
		for line in provided or []:
			lines.append(_checked_extra_line(path, line, products))
	return lines


def _checked_extra_line(path: str, line: dict, products: list[dict]) -> dict:
	"""Refuse a malformed line loudly: a silent zero would undercharge the order."""
	item_code = line.get("item_code") if isinstance(line, dict) else None
	qty = flt(line.get("qty")) if item_code else 0
	rate = line.get("rate") if item_code else None
	if not isinstance(item_code, str) or qty <= 0 or rate is None:
		_refuse_extra_lines(f"{path} returned a malformed extra cart line: {line!r}", products)
	return {
		"item_code": item_code,
		"item_name": frappe.get_cached_value("Item", item_code, "item_name") or item_code,
		"qty": qty,
		"rate": flt(rate),
	}


def _refuse_extra_lines(what: str, products: list[dict], traceback: str = ""):
	"""Log for the operator, refuse the shopper plainly.

	A cart whose extra lines cannot be priced cannot show a true total, so it is
	refused rather than shown short. The Error Log names the cart's products, so
	an operator can unpublish the one that triggers it without a deploy; the
	shopper, who may be a guest, sees no internal names.
	"""
	codes = ", ".join(p["item_code"] for p in products)
	# ``message`` replaces frappe.log_error's own traceback, so carry the provider's here.
	message = f"{what}. Cart products: {codes}"
	if traceback:
		message += f"\n\n{traceback}"
	frappe.log_error(title=EXTRA_LINE_REFUSED, message=message)
	frappe.throw(_("Your cart could not be priced. Please try again later."), title=_("Cart unavailable"))


def forget_coupon(cart) -> None:
	"""Drop a coupon that no longer applies. Page renders are read-only requests,
	so the write has to be committed explicitly or the cart keeps a dead code."""
	cart.db_set("coupon_code", None, update_modified=False)
	cart.coupon_code = None
	if frappe.request and frappe.request.method == "GET":
		frappe.db.commit()


SHIPPING_QUOTES_HOOK = "shop_shipping_quotes"
PICKUP_SEARCH_HOOK = "shop_pickup_point_search"
FLAT_OPTION = "shop:flat"
SHIPPING_QUOTE_REFUSED = "Shop shipping quote refused"
# What the browser may see of an option. shipping_rule and order_fields are the
# provider's instructions to the Sales Order, never the shopper's business.
PUBLIC_OPTION_FIELDS = ("key", "label", "amount", "message", "needs_pickup_point", "pickup_point_label")


def shipping_charge(
	order_value: float,
	products: list[dict] | None = None,
	option: str | None = None,
	address: dict | None = None,
	phone: str | None = None,
	pickup_point: str | None = None,
) -> float:
	"""What delivery costs: Shop's flat rate, or the chosen provider option's quote.

	PR-Foundry fork patch (PR-Foundry/framework#396). With no ``option`` (or Shop's own
	``shop:flat``) this is upstream's flat rate, unchanged. A provider's option is priced
	by its ``shop_shipping_quotes`` hook (``docs/hooks.md``) through ``chosen_shipping``.
	"""
	if not option or option == FLAT_OPTION:
		return _flat_rate(order_value)
	chosen = chosen_shipping(products or [], order_value, option, address, phone, pickup_point)
	return flt(chosen["amount"])


def _flat_rate(order_value: float) -> float:
	settings = frappe.get_cached_doc("Shop Settings")
	rate = flt(settings.get("flat_shipping_rate"))
	if not rate or not settings.get("shipping_account"):
		return 0.0
	threshold = flt(settings.get("free_shipping_above"))
	if threshold and order_value >= threshold:
		return 0.0
	return rate


def flat_rate_configured() -> bool:
	settings = frappe.get_cached_doc("Shop Settings")
	return bool(flt(settings.get("flat_shipping_rate")) and settings.get("shipping_account"))


SERVES_FAILED = "Shop shipping provider failed to answer serves"


def serving_providers(company: str | None = None) -> list[str]:
	"""The ``shop_shipping_quotes`` providers that serve this company (Shop's by default).

	PR-Foundry fork patch (PR-Foundry/framework#396, rounds 4 and 5). A provider function
	may carry a ``serves(company) -> bool`` attribute; one without it serves every company,
	as before. A provider that does not serve the company is treated as absent, so a
	company that does not use it gets upstream Shop: the flat rate, free when unset.

	A provider that will not import, or whose ``serves`` raises, is counted as serving and
	logged once an hour: the cart still renders, and checkout fails closed (the quote is
	refused) rather than giving delivery away. Asked once per request.
	"""
	return list(_serving_providers(company or frappe.get_cached_doc("Shop Settings").company))


@request_cache
def _serving_providers(company: str) -> tuple[str, ...]:
	serving = []
	for path in frappe.get_hooks(SHIPPING_QUOTES_HOOK):
		try:
			serves = getattr(frappe.get_attr(path), "serves", None)
			if serves is None or serves(company):
				serving.append(path)
		except Exception:
			_report_serves_failure(path, company)
			serving.append(path)
	return tuple(serving)


def _report_serves_failure(path: str, company: str) -> None:
	key = f"shop:serves_failed:{path}"
	if frappe.cache.get_value(key):
		return
	frappe.cache.set_value(key, 1, expires_in_sec=_REPORT_EVERY_SECONDS)
	frappe.log_error(title=SERVES_FAILED, message=f"{path} for {company}\n\n{frappe.get_traceback()}")


def has_shipping_providers() -> bool:
	"""A provider prices delivery for Shop's company (round 4: not merely installed)."""
	return bool(serving_providers())


def shipping_decided_at_checkout() -> bool:
	"""A provider prices delivery and there is no flat rate to fall back on.

	Upstream treated an unconfigured flat rate as free delivery. With a provider
	installed that would let a shopper skip the courier's charge, so the shopper
	must choose one of the provider's options instead.
	"""
	return has_shipping_providers() and not flat_rate_configured()


def shipping_options(
	products: list[dict],
	order_value: float,
	address: dict | None = None,
	phone: str | None = None,
	pickup_point: str | None = None,
) -> list[dict]:
	"""Every delivery option for these products and this address, Shop's flat rate first.

	PR-Foundry fork patch (PR-Foundry/framework#396). Each ``shop_shipping_quotes``
	hook returns its options; ``docs/hooks.md`` is the contract. Shop's flat rate is
	offered when it is configured, or when no provider is installed (upstream's
	behaviour, free when unset). An option whose ``amount`` is ``None`` is shown with
	its ``message`` but cannot be chosen.
	"""
	settings = frappe.get_cached_doc("Shop Settings")
	options = []
	if flat_rate_configured() or not has_shipping_providers():
		options.append(
			{
				"key": FLAT_OPTION,
				"label": _("Standard delivery"),
				"amount": _flat_rate(order_value),
				"message": "",
				"needs_pickup_point": False,
				"pickup_point_label": "",
			}
		)
	context = {
		"products": [dict(p) for p in products],
		"order_value": flt(order_value),
		"company": settings.company,
		"currency": settings.currency
		or frappe.get_cached_value("Company", settings.company, "default_currency"),
		"price_list": settings.price_list,
		"address": dict(address) if address else None,
		"phone": phone or None,
		"pickup_point": pickup_point or None,
	}
	seen = {FLAT_OPTION}
	for path in serving_providers(settings.company):
		try:
			provided = frappe.get_attr(path)(**{k: (list(v) if k == "products" else v) for k, v in context.items()})
		except Exception:
			_refuse_shipping(f"{path} failed", products, frappe.get_traceback())
		for option in provided or []:
			checked = _checked_option(path, option, products)
			if checked["key"] in seen:
				_refuse_shipping(f"{path} returned a duplicate shipping option key {checked['key']!r}", products)
			seen.add(checked["key"])
			options.append(checked)
	return options


def chosen_shipping(
	products: list[dict],
	order_value: float,
	option: str,
	address: dict | None = None,
	phone: str | None = None,
	pickup_point: str | None = None,
) -> dict:
	"""The one option the shopper chose, freshly quoted; refused if it cannot be charged."""
	for candidate in shipping_options(products, order_value, address, phone, pickup_point):
		if candidate["key"] != option:
			continue
		if candidate["amount"] is None:
			frappe.throw(
				candidate["message"] or _("That delivery option is not available for this order."),
				title=_("Delivery not available"),
			)
		if candidate["needs_pickup_point"] and not pickup_point:
			frappe.throw(
				_("Choose a {0} for this delivery option.").format(
					(candidate["pickup_point_label"] or _("pickup point")).lower()
				),
				title=_("Delivery not chosen"),
			)
		return candidate
	frappe.throw(
		_("That delivery option is not available for this order. Please choose another."),
		title=_("Delivery not available"),
	)


def public_option(option: dict) -> dict:
	return {field: option.get(field) for field in PUBLIC_OPTION_FIELDS}


def _checked_option(path: str, option: dict, products: list[dict]) -> dict:
	"""Refuse a malformed option loudly: a silent zero would give delivery away."""
	if not isinstance(option, dict):
		_refuse_shipping(f"{path} returned a malformed shipping option: {option!r}", products)
	key, label, amount = option.get("key"), option.get("label"), option.get("amount")
	malformed = (
		not isinstance(key, str)
		or not key
		or not isinstance(label, str)
		or (amount is not None and (isinstance(amount, bool) or not isinstance(amount, int | float)))
		or (amount is not None and amount < 0)
		or not isinstance(option.get("order_fields") or {}, dict)
	)
	if malformed:
		_refuse_shipping(f"{path} returned a malformed shipping option: {option!r}", products)
	return {
		"key": key,
		"label": label,
		"amount": None if amount is None else flt(amount),
		"message": option.get("message") or "",
		"needs_pickup_point": bool(option.get("needs_pickup_point")),
		"pickup_point_label": option.get("pickup_point_label") or "",
		"shipping_rule": option.get("shipping_rule") or None,
		"order_fields": dict(option.get("order_fields") or {}),
	}


def _refuse_shipping(what: str, products: list[dict], traceback: str = ""):
	"""Log for the operator, refuse the shopper plainly (as ``_refuse_extra_lines``)."""
	codes = ", ".join(p["item_code"] for p in products)
	message = f"{what}. Cart products: {codes}"
	if traceback:
		message += f"\n\n{traceback}"
	frappe.log_error(title=SHIPPING_QUOTE_REFUSED, message=message)
	frappe.throw(_("Delivery could not be priced. Please try again later."), title=_("Delivery unavailable"))


NO_DELIVERY_TITLE = "Shop: no delivery option available"
_REPORT_EVERY_SECONDS = 3600


def report_no_delivery() -> None:
	"""Tell the operator, once an hour per set of providers, that checkout offers nothing.

	PR-Foundry/framework#396 (review I3): with a provider and no flat rate, a provider that
	offers nothing (switched off, misconfigured) stops every order. Failing closed is right,
	free delivery would be wrong, but it must be visible. Guests reach this up to 60 times
	a minute, so it is one Error Log per cause, never one per request.
	"""
	providers = sorted(serving_providers())
	key = "shop:no_delivery:" + ",".join(providers)
	if frappe.cache.get_value(key):
		return
	frappe.cache.set_value(key, 1, expires_in_sec=_REPORT_EVERY_SECONDS)
	frappe.log_error(
		title=NO_DELIVERY_TITLE,
		message=(
			"Checkout offered no delivery option: no flat rate is set (Shop Settings) and no "
			f"shop_shipping_quotes provider returned one. Providers: {', '.join(providers)}. "
			"Check each provider's settings (for Courier Guy: Courier Guy Settings enabled, "
			"API key, origin locker), or set a flat rate."
		),
	)


def cart_products(cart) -> list[dict]:
	"""The cart's product lines in the shape every Shop hook receives."""
	return [{"item_code": row.item_code, "qty": flt(row.qty), "rate": flt(row.rate)} for row in cart.items]


def applied_discount(cart, subtotal: float):
	if not cart.coupon_code:
		return None, 0.0
	from shop.storefront import coupons

	try:
		code = frappe.db.get_value("Coupon Code", cart.coupon_code, "coupon_code")
		coupon = coupons.resolve(code)
		discount = coupons.discount_for(coupon, subtotal)
	except Exception:
		forget_coupon(cart)
		return None, 0.0
	return {"code": coupon.code, "formatted_discount": pricing.format_amount(discount)}, discount


def display_qty(qty: float) -> float | int:
	return int(qty) if qty == int(qty) else qty


def product_details(cart) -> dict:
	names = [row.shop_product for row in cart.items if row.shop_product]
	if not names:
		return {}
	details = {}
	for product in frappe.get_all(
		"Shop Product", filters={"name": ["in", names]}, fields=["name", "product_name", "slug"]
	):
		details[product.name] = {
			"product_name": product.product_name,
			"slug": product.slug,
			"image": first_image(product.name),
		}
	return details


def first_image(shop_product: str) -> str | None:
	return frappe.db.get_value(
		"Shop Product Image", {"parent": shop_product}, "image", order_by="idx asc"
	)


def validate_purchasable(item_code: str) -> str:
	item = frappe.db.get_value(
		"Item", item_code, ["has_variants", "variant_of", "disabled"], as_dict=True
	)
	if not item or item.disabled or item.has_variants:
		frappe.throw(_("Item {0} is not available").format(item_code))
	published_item = item.variant_of or item_code
	shop_product = frappe.db.get_value(
		"Shop Product", {"item": published_item, "published": 1}
	)
	if not shop_product:
		frappe.throw(_("Item {0} is not available").format(item_code))
	return shop_product


def find_row(cart, item_code: str):
	for row in cart.items:
		if row.item_code == item_code:
			return row
	return None


def set_cart_cookie(cart):
	if hasattr(frappe.local, "cookie_manager"):
		frappe.local.cookie_manager.set_cookie(
			CART_COOKIE, cart.token, httponly=True, samesite="Lax"
		)


def request_token() -> str | None:
	if not hasattr(frappe.local, "request") or not frappe.local.request:
		return None
	return frappe.local.request.cookies.get(CART_COOKIE)


def is_guest() -> bool:
	return frappe.session.user in ("Guest", None)


def merge_guest_cart(login_manager=None):
	token = request_token()
	if not token or is_guest():
		return
	name = frappe.db.get_value("Shop Cart", {"token": token, "status": "Active"})
	if not name:
		return
	guest_cart = frappe.get_doc("Shop Cart", name)
	user_cart_name = frappe.db.get_value(
		"Shop Cart",
		{"user": frappe.session.user, "status": "Active", "name": ["!=", name]},
	)
	if not user_cart_name:
		guest_cart.user = frappe.session.user
		guest_cart.save(ignore_permissions=True)
		return
	user_cart = frappe.get_doc("Shop Cart", user_cart_name)
	for row in guest_cart.items:
		existing = find_row(user_cart, row.item_code)
		if existing:
			existing.qty += row.qty
		else:
			user_cart.append(
				"items", {"item_code": row.item_code, "shop_product": row.shop_product, "qty": row.qty}
			)
	save_cart(user_cart)
	guest_cart.delete(ignore_permissions=True)


def cleanup_carts():
	frappe.db.set_value(
		"Shop Cart",
		{"status": "Active", "last_active": ["<", add_days(nowdate(), -ABANDON_AFTER_DAYS)]},
		"status",
		"Abandoned",
		update_modified=False,
	)
	for name in frappe.get_all(
		"Shop Cart",
		filters={"status": "Abandoned", "modified": ["<", add_days(nowdate(), -DELETE_AFTER_DAYS)]},
		pluck="name",
	):
		frappe.delete_doc("Shop Cart", name, ignore_permissions=True, delete_permanently=True)
