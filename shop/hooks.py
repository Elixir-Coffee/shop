app_name = "shop"
app_title = "Shop"
app_publisher = "Frappe"
app_description = "B2C e-commerce storefront powered by Frappe Builder and ERPNext"
app_email = "suraj@frappe.io"
app_license = "mit"

use_json_request_body = True

required_apps = ["frappe", "erpnext", "payments", "builder"]

add_to_apps_screen = [
	{
		"name": "shop",
		"logo": "/assets/shop/frontend/shop-logo.svg",
		"title": "Shop",
		"route": "/shop",
		"has_permission": "shop.api.admin.check_app_permission",
	}
]

website_route_rules = [
	{"from_route": "/shop/<path:app_path>", "to_route": "shop"},
]

override_doctype_class = {
	"Payment Request": "shop.overrides.payment_request.ShopPaymentRequest",
}

# The Item form links to its shop product, both ways in (framework#437).
doctype_js = {"Item": "public/js/item.js"}

override_doctype_dashboards = {"Item": "shop.item_dashboard.get_data"}

after_install = "shop.install.after_install"
after_migrate = "shop.install.after_migrate"

doc_events = {
	"Contact": {"validate": "shop.contact_guard.refuse_party_link"},
	"Address": {"validate": "shop.contact_guard.refuse_party_link"},
}

on_session_creation = "shop.storefront.cart.merge_guest_cart"

shop_fulfillment_providers = {
	"manual": "shop.fulfillment.providers.manual.ManualProvider",
	"amazon_mcf": "shop.fulfillment.providers.amazon.AmazonProvider",
}

shop_carrier_tracking_urls = {
	"Delhivery": "https://www.delhivery.com/track/package/{tracking_number}",
	"Bluedart": "https://www.bluedart.com/tracking/{tracking_number}",
	"DTDC": "https://www.dtdc.in/tracking/{tracking_number}",
}

scheduler_events = {
	"daily": [
		"shop.storefront.cart.cleanup_carts",
	],
	"hourly": [
		"shop.fulfillment.service.sync_open_shipments",
	],
}

before_tests = "shop.install.before_tests"

# Imported only by agent_commerce, which registers these as the store assistant's tools.
agent_commerce_tools = ["shop.agent.tools"]

# Builder page scripts may frappe.call only these (builder fork patch, framework#411): server
# scripts stay disabled, so the generated pages cannot rely on stock safe_exec.
builder_page_data_methods = [
	"shop.storefront.page_data.account_orders",
	"shop.storefront.page_data.basic",
	"shop.storefront.page_data.cart_page",
	"shop.storefront.page_data.checkout_page",
	"shop.storefront.page_data.collection_page",
	"shop.storefront.page_data.home",
	"shop.storefront.page_data.listing",
	"shop.storefront.page_data.order_confirmation",
	"shop.storefront.page_data.product_page",
]

export_python_type_annotations = True
require_type_annotated_api_methods = True
