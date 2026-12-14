"""Shop capabilities exposed to the store assistant.

Every tool is a thin wrapper over the same admin API the panel uses, so the
assistant can only do what a Shop Manager could do by hand.

Write tools run inside agent_commerce's approvals, which undo a failed tool to a
savepoint. Work that cannot be rolled back must wait for the commit (see the
approvals module). Known limit: ``send_to_fulfillment`` calls the fulfilment
provider's API while the tool runs; if the change then fails and is rolled back,
the provider has still been told, and that call cannot be undone.
"""

import frappe
from agent_commerce.registry import agent_tool

from shop.api import analytics, carts, customers, discounts, inventory
from shop.api import orders as orders_api
from shop.api import products as products_api
from shop.api import reviews as reviews_api
from shop.api import settings as settings_api
from shop.api import variants as variants_api


@agent_tool(audiences={"staff"})
def store_overview() -> dict:
	"""Sales and store health: revenue, orders, average order value, conversion,
	top products, plus counts of unfulfilled orders, low stock items and open carts."""
	return {"performance": analytics.get_overview(days=30), "today": _dashboard()}


def _dashboard() -> dict:
	from shop.api.admin import get_dashboard

	return get_dashboard()


@agent_tool(audiences={"staff"})
def list_products(search: str | None = None, status: str | None = None) -> dict:
	"""List storefront products with price, stock and publish state.
	status can be "published" or "draft"."""
	return products_api.get_products(search=search, status=status, limit=50)


@agent_tool(audiences={"staff"})
def product_details(product: str) -> dict:
	"""Everything about one product, including images, pricing, highlights and variants.
	Pass the product slug, for example "ceramic-mug"."""
	return products_api.get_product(product)


@agent_tool(
	audiences={"staff"},
	writes=True,
	title="Add a product",
	text_params=("product_name", "short_description", "description"),
)
def add_product(
	product_name: str,
	price: float,
	short_description: str | None = None,
	description: str | None = None,
	compare_at_price: float | None = None,
	opening_stock: float = 0,
	collections: list[str] | None = None,
	published: bool = True,
	cost_per_unit: float | None = None,
) -> dict:
	"""Create a new product, including its catalogue item, price and opening stock.
	Opening stock needs cost_per_unit, what one unit cost the shop; ask for it, never guess it."""
	return products_api.create_product(
		product_name=product_name,
		price=price,
		short_description=short_description,
		description=description,
		compare_at_price=compare_at_price,
		opening_stock=opening_stock,
		collections=collections,
		published=published,
		valuation_rate=cost_per_unit,
	)


@agent_tool(
	audiences={"staff"},
	writes=True,
	title="Change a product",
	text_params=("product_name", "short_description", "description", "highlights"),
)
def update_product(
	product: str,
	product_name: str | None = None,
	price: float | None = None,
	compare_at_price: float | None = None,
	short_description: str | None = None,
	description: str | None = None,
	highlights: str | None = None,
	collections: list[str] | None = None,
	published: bool | None = None,
) -> dict:
	"""Change a product. Only the fields you pass are updated. highlights is one bullet per line."""
	payload = {"name": product}
	current = products_api.get_product(product)
	for field, value in {
		"product_name": product_name,
		"price": price,
		"compare_at_price": compare_at_price,
		"short_description": short_description,
		"description": description,
		"highlights": highlights,
		"collections": collections,
		"published": published,
	}.items():
		payload[field] = current.get(field) if value is None else value
	return products_api.save_product(payload)


@agent_tool(
	audiences={"staff"},
	writes=True,
	title="Add a product with options",
	text_params=("product_name", "options"),
)
def add_product_with_options(
	product_name: str,
	options: list[dict],
	price: float,
	opening_stock: float = 0,
	cost_per_unit: float | None = None,
) -> dict:
	"""Create a product that varies by options and build every combination.
	options looks like [{"attribute": "Size", "values": ["Small", "Large"]}].
	Opening stock needs cost_per_unit, what one unit cost the shop; ask for it, never guess it."""
	return variants_api.create_variant_product(
		product_name=product_name,
		options=options,
		price=price,
		opening_stock=opening_stock,
		valuation_rate=cost_per_unit,
	)


@agent_tool(audiences={"staff"})
def list_variants(product: str) -> dict:
	"""Variants of a product with their price, stock and availability."""
	return variants_api.get_variants(product)


@agent_tool(audiences={"staff"}, writes=True, title="Change a product option")
def update_variant(
	item_code: str,
	price: float | None = None,
	stock: float | None = None,
	available: bool | None = None,
	valuation_rate: float | None = None,
) -> dict:
	"""Change one variant's price, stock level or whether it can be bought. valuation_rate is the
	cost per unit: send it only when a stock change is refused because the variant has no cost
	yet, after asking the manager."""
	disabled = None if available is None else not available
	return variants_api.update_variant(
		item_code, price=price, stock=stock, disabled=disabled, valuation_rate=valuation_rate
	)


@agent_tool(audiences={"staff"})
def stock_levels(search: str | None = None, low_only: bool = False) -> dict:
	"""Current stock for every sellable item, with low stock flagged."""
	return inventory.get_inventory(search=search, low_only=low_only, limit=100)


@agent_tool(audiences={"staff"}, writes=True, title="Set stock")
def set_stock(item_code: str, qty: float, valuation_rate: float | None = None) -> dict:
	"""Set an item's stock to an exact quantity. valuation_rate is the cost per unit: send it
	only when the call is refused because the item has no cost yet, after asking the manager."""
	return inventory.set_stock(item_code, qty, valuation_rate=valuation_rate)


@agent_tool(audiences={"staff"})
def list_orders(status: str | None = None, payment: str | None = None, search: str | None = None) -> dict:
	"""Recent orders with payment and fulfillment state. payment is "Paid" or "Unpaid"."""
	return orders_api.get_orders(status=status, payment=payment, search=search, limit=50)


@agent_tool(audiences={"staff"})
def order_details(order: str) -> dict:
	"""One order in full: items, totals, customer, address and activity timeline."""
	return orders_api.get_order(order)


@agent_tool(audiences={"staff"}, writes=True, title="Mark an order paid")
def mark_order_paid(order: str) -> dict:
	"""Record payment against an order."""
	return orders_api.mark_paid(order)


@agent_tool(audiences={"staff"}, writes=True, title="Fulfil an order")
def fulfill_order(order: str) -> dict:
	"""Ship an order, which files the delivery and reduces stock."""
	return orders_api.fulfill(order)


@agent_tool(audiences={"staff"}, writes=True, title="Cancel an order")
def cancel_order(order: str) -> dict:
	"""Cancel an order."""
	return orders_api.cancel_order(order)


@agent_tool(audiences={"staff"})
def list_customers(search: str | None = None) -> dict:
	"""Customers with how many orders they placed and what they spent."""
	return customers.get_customers(search=search, limit=50)


@agent_tool(audiences={"staff"})
def customer_details(customer: str) -> dict:
	"""One customer with their orders, addresses and reviews."""
	return customers.get_customer(customer)


@agent_tool(audiences={"staff"})
def open_carts() -> dict:
	"""Carts shoppers left behind, with their contents and value."""
	return carts.get_carts(status="Active", limit=50)


@agent_tool(audiences={"staff"})
def list_reviews(product: str | None = None, rating: int | None = None, status: str | None = None) -> dict:
	"""Customer reviews, newest first, each with its status and `modified`.
	status can be "Pending" (awaiting approval), "Approved" (published) or "Rejected"."""
	return reviews_api.get_reviews(product=product, rating=rating, status=status, limit=50)


@agent_tool(audiences={"staff"}, writes=True, title="Approve a review")
def approve_review(review: str, modified: str) -> str:
	"""Publish a review on the storefront. Pass the review id and its `modified` from
	list_reviews: a review the shopper edited since then is refused, so read it again."""
	reviews_api.approve_review(review, modified)
	return f"Approved review {review}"


@agent_tool(audiences={"staff"}, writes=True, title="Reject a review")
def reject_review(review: str, modified: str) -> str:
	"""Keep a review off the storefront. Pass the review id and its `modified` from
	list_reviews: a review the shopper edited since then is refused, so read it again."""
	reviews_api.reject_review(review, modified)
	return f"Rejected review {review}"


@agent_tool(audiences={"staff"}, writes=True, title="Delete a review")
def delete_review(review: str) -> str:
	"""Remove a review. Use the review id from list_reviews."""
	reviews_api.delete_review(review)
	return f"Deleted review {review}"


@agent_tool(audiences={"staff"})
def list_discounts() -> list:
	"""Coupon codes with their value, usage and validity."""
	return discounts.get_coupons()


@agent_tool(audiences={"staff"}, writes=True, title="Create a discount")
def create_discount(
	coupon_code: str,
	discount_type: str,
	value: float,
	min_amt: float = 0,
	maximum_use: int = 0,
	valid_upto: str | None = None,
) -> str:
	"""Create a coupon code shoppers can enter at checkout.
	discount_type is "Percentage" or "Amount". valid_upto is YYYY-MM-DD."""
	discounts.save_coupon(
		{
			"coupon_code": coupon_code,
			"discount_type": discount_type,
			"value": value,
			"min_amt": min_amt,
			"maximum_use": maximum_use,
			"valid_upto": valid_upto,
			"enabled": True,
		}
	)
	return f"Created coupon {coupon_code.upper()}"


@agent_tool(audiences={"staff"}, writes=True, title="Turn a discount on or off")
def set_discount_enabled(coupon: str, enabled: bool) -> str:
	"""Turn a coupon on or off. Use the coupon id from list_discounts."""
	discounts.set_enabled(coupon, enabled)
	return f"{'Enabled' if enabled else 'Disabled'} {coupon}"


@agent_tool(audiences={"staff"})
def store_settings() -> dict:
	"""Current store configuration: payments, shipping, catalogue defaults and storefront theme."""
	return settings_api.get_settings()


@agent_tool(audiences={"staff"}, writes=True, title="Change store settings", text_params=("store_name",))
def update_store_settings(
	store_name: str | None = None,
	enable_cod: bool | None = None,
	flat_shipping_rate: float | None = None,
	free_shipping_above: float | None = None,
	low_stock_threshold: int | None = None,
	allow_out_of_stock: bool | None = None,
) -> dict:
	"""Change store settings. Only the values you pass are updated."""
	payload = {
		field: value
		for field, value in {
			"store_name": store_name,
			"enable_cod": enable_cod,
			"flat_shipping_rate": flat_shipping_rate,
			"free_shipping_above": free_shipping_above,
			"low_stock_threshold": low_stock_threshold,
			"allow_out_of_stock": allow_out_of_stock,
		}.items()
		if value is not None
	}
	return settings_api.save_settings(payload)


@agent_tool(audiences={"staff"})
def setup_progress() -> list:
	"""What is still left to do before the store is ready to sell."""
	from shop.api.admin import get_setup_guide

	return get_setup_guide()


@agent_tool(audiences={"staff"}, writes=True, title="Load the sample catalogue")
def load_sample_catalog() -> str:
	"""Fill an empty store with sample products, collections and reviews to try things out."""
	# After the commit: a failed or rolled-back approval must not have started the job.
	# No WELCOME10: its public 10% code would discount the shopper's real catalogue too.
	frappe.enqueue(
		"shop.demo.setup",
		queue="long",
		job_id="shop-demo-setup",
		enqueue_after_commit=True,
		with_coupon=False,
	)
	return "Sample catalog is being created. It appears in a few seconds."


@agent_tool(audiences={"staff"})
def storefront_pages() -> list:
	"""The live storefront pages and their addresses, so they can be opened or edited in Builder."""
	settings = frappe.get_cached_doc("Shop Settings")
	return [
		{"route": f"/{row.route}", "page": row.page, "edit_in_builder": f"/builder/page/{row.page}"}
		for row in settings.theme_pages
	]


@agent_tool(audiences={"staff"})
def fulfillment_providers() -> list:
	"""Who can ship orders for this store, and whether each is set up."""
	from shop.fulfillment.provider import available

	return available()


@agent_tool(audiences={"staff"})
def order_shipment(order: str) -> dict | None:
	"""The shipment raised for an order, with its status and tracking."""
	from shop.fulfillment import service

	return service.for_order(order)


@agent_tool(audiences={"staff"}, writes=True, title="Send an order to fulfilment")
def send_to_fulfillment(order: str, provider: str | None = None) -> dict:
	"""Hand an order to a fulfillment provider so they pick, pack and ship it."""
	from shop.fulfillment import service

	# Known limit (module docstring): the provider call is not undone by a rollback.
	return service.summary(service.send(order, provider))


@agent_tool(audiences={"staff"}, writes=True, title="Record a shipment", text_params=("carrier",))
def record_shipment(order: str, carrier: str | None = None, tracking_number: str | None = None) -> dict:
	"""Mark an order you packed yourself as shipped, with optional tracking details."""
	from shop.api.fulfillment import mark_shipped
	from shop.fulfillment import service

	existing = service.for_order(order)
	name = existing["name"] if existing else service.send(order, "manual")
	return mark_shipped(name, carrier=carrier, tracking_number=tracking_number)
