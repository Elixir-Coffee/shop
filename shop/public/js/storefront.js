(function () {
	const state = {
		product: window.page_data && window.page_data.product,
		selection: {},
		cart: (window.page_data && window.page_data.cart) || null,
	};

	// Every node is built here, never from an HTML string: a value from the server (an item
	// name, a carrier's locker name) is set as text or as a property, so it can never close
	// an attribute or open a tag (PR-Foundry/framework#396, review C1). Strings and numbers
	// among the children become text nodes.
	function el(tag, props, ...children) {
		const node = document.createElement(tag);
		Object.entries(props || {}).forEach(([key, value]) => {
			if (value == null || value === false) return;
			if (key === "class") node.className = value;
			else if (key === "text") node.textContent = String(value);
			else if (key === "dataset") Object.assign(node.dataset, value);
			else if (["value", "checked", "disabled", "type", "name", "id", "htmlFor", "placeholder", "src", "href", "alt", "loading", "autocomplete"].includes(key))
				node[key] = value;
			else node.setAttribute(key, String(value));
		});
		children.forEach((child) => {
			if (child != null && child !== false) node.append(child instanceof Node ? child : String(child));
		});
		return node;
	}

	async function call(method, args) {
		const response = await fetch(`/api/method/${method}`, {
			method: "POST",
			headers: {
				"Content-Type": "application/json",
				"X-Frappe-CSRF-Token": (window.frappe && window.frappe.csrf_token) || "",
			},
			body: JSON.stringify(args || {}),
		});
		const body = await response.json();
		if (!response.ok) {
			const error = new Error(serverMessage(body));
			// The server's exception class, so a caller can recover from one refusal it
			// understands (a re-priced delivery) instead of matching message text.
			error.excType = body.exc_type || "";
			throw error;
		}
		return body.message;
	}

	function serverMessage(body) {
		try {
			const messages = JSON.parse(body._server_messages || "[]");
			if (messages.length) return JSON.parse(messages[0]).message.replace(/<[^>]+>/g, "");
		} catch (e) {
			// A malformed server message falls through to the generic one below.
		}
		return "Something went wrong. Please try again.";
	}

	function showError(message) {
		const target = document.querySelector('[data-shop="error"]');
		if (target) {
			target.textContent = message;
			target.style.display = "block";
		} else {
			alert(message);
		}
	}

	function updateCartCount(count) {
		document.querySelectorAll('[data-shop="cart-count"]').forEach((el) => {
			el.textContent = count;
			el.dataset.empty = count ? "false" : "true";
		});
	}

	async function refreshCartCount() {
		if (!document.querySelector('[data-shop="cart-count"]')) return;
		if (window.page_data && window.page_data.cart) {
			updateCartCount(window.page_data.cart.item_count || 0);
			return;
		}
		try {
			const cart = await call("shop.storefront.cart.get_cart");
			updateCartCount(cart.item_count || 0);
		} catch (e) {
			// The count is cosmetic; a failed refresh leaves the old number.
		}
	}

	async function addToCart(button) {
		const itemCode = button.dataset.itemCode;
		if (!itemCode) return;
		button.disabled = true;
		const label = button.textContent;
		try {
			const cart = await call("shop.storefront.cart.add_item", { item_code: itemCode });
			updateCartCount(cart.item_count || 0);
			if (drawerElement()) {
				renderDrawer(cart);
				openDrawer();
			} else {
				button.textContent = button.dataset.addedLabel || "Added";
				setTimeout(() => (button.textContent = label), 1500);
			}
		} catch (error) {
			showError(error.message);
		} finally {
			button.disabled = false;
		}
	}

	function drawerElement() {
		return document.querySelector('[data-shop="cart-drawer"]');
	}

	function openDrawer() {
		const drawer = drawerElement();
		if (!drawer) return false;
		drawer.dataset.open = "true";
		document.documentElement.style.overflow = "hidden";
		return true;
	}

	function closeDrawer() {
		const drawer = drawerElement();
		if (!drawer) return;
		drawer.dataset.open = "false";
		document.documentElement.style.overflow = "";
	}

	async function toggleDrawer() {
		const cart = await call("shop.storefront.cart.get_cart");
		renderDrawer(cart);
		openDrawer();
	}

	function renderDrawer(cart) {
		state.cart = cart;
		updateCartCount(cart.item_count || 0);
		const drawer = drawerElement();
		if (!drawer) return;
		const total = drawer.querySelector('[data-shop="drawer-total"]');
		if (total) total.textContent = cart.formatted_total || "";
		const list = drawer.querySelector('[data-shop="drawer-items"]');
		if (!list) return;
		if (!cart.items.length) {
			list.replaceChildren(el("p", { class: "drawer-empty", text: "Your cart is empty." }));
			return;
		}
		list.replaceChildren(
			...cart.items.map((item) => {
				const step = (delta, label, extra) =>
					el(
						"button",
						{
							type: "button",
							class: extra,
							dataset: { drawerStep: String(delta), itemCode: item.item_code },
							"aria-label": label,
						},
						delta === 0 ? "Remove" : delta < 0 ? "\u2212" : "+"
					);
				return el(
					"div",
					{ class: "drawer-item" },
					el("img", { class: "drawer-thumb", src: item.image || "", alt: "", loading: "lazy" }),
					el(
						"div",
						{ class: "drawer-info" },
						el("a", {
							class: "drawer-name",
							href: "/product/" + encodeURIComponent(item.slug || ""),
							text: item.product_name || item.item_code,
						}),
						el("span", { class: "drawer-rate", text: item.formatted_rate || "" }),
						el(
							"div",
							{ class: "drawer-qty" },
							step(-1, "Decrease quantity"),
							el("span", { text: item.qty }),
							step(1, "Increase quantity"),
							step(0, null, "drawer-remove")
						)
					),
					el("span", { class: "drawer-amount", text: item.formatted_amount || "" })
				);
			})
		);
	}

	async function drawerStep(itemCode, step) {
		const row = state.cart && state.cart.items.find((item) => item.item_code === itemCode);
		const qty = step === 0 ? 0 : Math.max((row ? row.qty : 1) + step, 0);
		try {
			const cart = await call("shop.storefront.cart.set_qty", { item_code: itemCode, qty: qty });
			renderDrawer(cart);
		} catch (error) {
			showError(error.message);
		}
	}

	async function setQty(itemCode, qty) {
		try {
			await call("shop.storefront.cart.set_qty", { item_code: itemCode, qty: qty });
			window.location.reload();
		} catch (error) {
			showError(error.message);
		}
	}

	function rowQty(itemCode) {
		const row = window.page_data && window.page_data.cart
			? window.page_data.cart.items.find((item) => item.item_code === itemCode)
			: null;
		return row ? row.qty : 1;
	}

	function mainImage() {
		return document.querySelector('[data-shop="main-image"]');
	}

	function showImage(src) {
		const target = mainImage();
		if (!target || !src || target.getAttribute("src") === src) return;
		target.setAttribute("src", src);
		document.querySelectorAll('[data-shop="thumb"]').forEach((thumb) => {
			thumb.dataset.selected = thumb.dataset.image === src ? "true" : "false";
		});
	}

	function initGallery() {
		const first = document.querySelector('[data-shop="thumb"]');
		if (first) first.dataset.selected = "true";
	}

	function initVariantPicker() {
		const product = state.product;
		if (!product || !product.has_variants) return;
		const defaultVariant = product.variants.find(
			(variant) => variant.item_code === product.default_item_code
		);
		if (defaultVariant) state.selection = Object.assign({}, defaultVariant.attributes);
		syncVariantUI();
	}

	function selectOption(button) {
		state.selection[button.dataset.attribute] = button.dataset.value;
		syncVariantUI();
	}

	function selectedVariant() {
		const product = state.product;
		if (!product) return null;
		return product.variants.find((variant) =>
			Object.entries(variant.attributes).every(
				([attribute, value]) => state.selection[attribute] === value
			)
		);
	}

	function syncVariantUI() {
		document.querySelectorAll('[data-shop="variant-option"]').forEach((button) => {
			const selected = state.selection[button.dataset.attribute] === button.dataset.value;
			button.dataset.selected = selected ? "true" : "false";
			button.setAttribute("aria-pressed", selected ? "true" : "false");
		});
		const variant = selectedVariant();
		const buttons = document.querySelectorAll('[data-shop="add-to-cart"], [data-shop="buy-now"]');
		if (!variant) {
			buttons.forEach((button) => (button.disabled = true));
			return;
		}
		buttons.forEach((button) => {
			button.dataset.itemCode = variant.item_code;
			button.disabled = !variant.in_stock;
			if (!variant.in_stock)
				button.textContent = button.dataset.outOfStockLabel || "Out of stock";
			else if (button.dataset.label) button.textContent = button.dataset.label;
		});
		if (variant.formatted_price) {
			document.querySelectorAll('[data-shop="pdp-price"]').forEach((price) => {
				price.textContent = variant.formatted_price;
			});
		}
		syncSavings(variant);
		if (variant.image) showImage(variant.image);
	}

	function syncSavings(variant) {
		const savings = document.querySelector('[data-shop="pdp-savings"]');
		if (savings) {
			savings.hidden = !variant.formatted_savings;
			const amount = savings.querySelectorAll("span")[1];
			if (amount && variant.formatted_savings) amount.textContent = variant.formatted_savings;
		}
		const badge = document.querySelector('[data-shop="pdp-discount"]');
		if (badge) {
			badge.hidden = !variant.discount_pct;
			const pct = badge.querySelector("span");
			if (pct && variant.discount_pct) pct.textContent = variant.discount_pct;
		}
	}

	async function buyNow(button) {
		const itemCode = button.dataset.itemCode;
		if (!itemCode) return;
		button.disabled = true;
		try {
			await call("shop.storefront.cart.add_item", { item_code: itemCode });
			window.location.href = "/checkout";
		} catch (error) {
			showError(error.message);
			button.disabled = false;
		}
	}

	async function submitCheckout(form) {
		const data = new FormData(form);
		const submit = form.querySelector('[type="submit"]');
		if (submit) submit.disabled = true;
		try {
			const result = await call("shop.storefront.checkout.place_order", {
				customer: {
					email: data.get("email"),
					full_name: data.get("full_name"),
					phone: data.get("phone"),
				},
				address: {
					address_line1: data.get("address_line1"),
					address_line2: data.get("address_line2"),
					city: data.get("city"),
					state: data.get("state"),
					country: data.get("country"),
					pincode: data.get("pincode"),
				},
				payment_method: data.get("payment_method") || "cod",
				...shippingChoice(),
			});
			window.location.href = result.payment_url || result.confirmation_url;
		} catch (error) {
			if (submit) submit.disabled = false;
			if (error.excType === "ShippingPriceChanged") {
				// The page sent the price it showed and the server refused it; re-quote so
				// the new price is on the page and the next attempt sends it (PR-Foundry/framework#396).
				// If the re-quote itself failed it has already shown why; the price-changed
				// message would overwrite that with a claim the page can no longer back.
				if (!(await loadShippingOptions())) return;
			}
			showError(error.message);
		}
	}

	document.addEventListener("click", (event) => {
		const stepper = event.target.closest("[data-drawer-step]");
		if (stepper) {
			drawerStep(stepper.dataset.itemCode, parseInt(stepper.dataset.drawerStep, 10));
			return;
		}
		const target = event.target.closest("[data-shop]");
		if (!target) return;
		const action = target.dataset.shop;
		if (action === "cart-toggle" && drawerElement()) {
			event.preventDefault();
			toggleDrawer();
		} else if (action === "drawer-close" || action === "drawer-backdrop") closeDrawer();
		else if (action === "coupon-remove") removeCoupon();
		else if (action === "add-to-cart") addToCart(target);
		else if (action === "buy-now") buyNow(target);
		else if (action === "thumb") showImage(target.dataset.image);
		else if (action === "rating-star") selectRating(parseInt(target.dataset.value, 10));
		else if (action === "variant-option") selectOption(target);
		else if (action === "qty-inc") setQty(target.dataset.itemCode, rowQty(target.dataset.itemCode) + 1);
		else if (action === "qty-dec") setQty(target.dataset.itemCode, rowQty(target.dataset.itemCode) - 1);
		else if (action === "remove") setQty(target.dataset.itemCode, 0);
	});

	document.addEventListener("keydown", (event) => {
		if (event.key === "Escape") closeDrawer();
	});

	document.addEventListener("submit", (event) => {
		const form = event.target.closest("[data-shop]");
		if (!form) return;
		if (form.dataset.shop === "checkout-form") {
			event.preventDefault();
			submitCheckout(form);
		} else if (form.dataset.shop === "review-form") {
			event.preventDefault();
			submitReview(form);
		} else if (form.dataset.shop === "coupon-form") {
			event.preventDefault();
			applyCoupon(form);
		} else if (form.dataset.shop === "return-form") {
			event.preventDefault();
			submitReturn(form);
		} else if (form.dataset.shop === "search-form") {
			event.preventDefault();
			const term = form.querySelector('[name="search"]');
			window.location.href = "/products?search=" + encodeURIComponent(term ? term.value : "");
		}
	});

	function loggedIn() {
		const match = document.cookie.match(/(?:^|; )user_id=([^;]*)/);
		return !!match && decodeURIComponent(match[1]) !== "Guest";
	}

	function initReviewForm() {
		const form = document.querySelector('[data-shop="review-form"]');
		const prompt = document.querySelector('[data-shop="review-signin"]');
		if (!form) return;
		if (loggedIn()) {
			form.style.display = "flex";
			if (prompt) prompt.style.display = "none";
		} else if (prompt) {
			prompt.setAttribute(
				"href",
				"/login?redirect-to=" + encodeURIComponent(window.location.pathname)
			);
		}
	}

	function selectRating(value) {
		state.reviewRating = value;
		document.querySelectorAll('[data-shop="rating-star"]').forEach((star) => {
			star.dataset.selected = parseInt(star.dataset.value, 10) <= value ? "true" : "false";
		});
	}

	async function submitReview(form) {
		if (!state.reviewRating) {
			showError("Pick a star rating first.");
			return;
		}
		const data = new FormData(form);
		const submit = form.querySelector('[type="submit"]');
		if (submit) submit.disabled = true;
		try {
			await call("shop.storefront.reviews.add_review", {
				product: window.page_data.product.name,
				rating: state.reviewRating,
				title: data.get("title"),
				review: data.get("review"),
			});
			// The reloaded page shows the shopper their own review marked "Awaiting approval".
			window.location.reload();
		} catch (error) {
			showError(error.message);
			if (submit) submit.disabled = false;
		}
	}

	async function applyCoupon(form) {
		const input = form.querySelector('[name="code"]');
		if (!input || !input.value.trim()) return;
		const submit = form.querySelector('[type="submit"]');
		if (submit) submit.disabled = true;
		try {
			await call("shop.storefront.cart.apply_coupon", { code: input.value.trim() });
			window.location.reload();
		} catch (error) {
			showError(error.message);
			if (submit) submit.disabled = false;
		}
	}

	async function removeCoupon() {
		try {
			await call("shop.storefront.cart.remove_coupon", {});
			window.location.reload();
		} catch (error) {
			showError(error.message);
		}
	}

	function applySavedAddress(picker) {
		const addresses = (window.page_data && window.page_data.addresses) || [];
		const chosen = addresses.find((address) => address.name === picker.value);
		const fields = ["address_line1", "address_line2", "city", "state", "country", "pincode"];
		fields.forEach((field) => {
			const input = document.querySelector(`[data-shop="checkout-form"] [name="${field}"]`);
			if (input) input.value = (chosen && chosen[field]) || "";
		});
	}

	function syncPaymentUI() {
		const chosen = document.querySelector('input[name="payment_method"]:checked');
		const submit = document.querySelector('[data-shop="checkout-form"] [type="submit"]');
		if (submit && chosen)
			submit.textContent = chosen.value === "gateway" ? "Pay now" : "Place order";
		const note = document.querySelector('[data-shop="gateway-note"]');
		if (note) note.hidden = chosen?.value !== "gateway";
	}

	function preselectPayment() {
		const radios = document.querySelectorAll(
			'[data-shop="checkout-form"] input[name="payment_method"]'
		);
		if (radios.length && ![...radios].some((radio) => radio.checked)) radios[0].checked = true;
	}

	async function submitReturn(form) {
		const data = new FormData(form);
		const submit = form.querySelector('[type="submit"]');
		if (submit) submit.disabled = true;
		try {
			await call("shop.storefront.returns.create_request", {
				order: window.location.pathname.split("/").filter(Boolean).pop(),
				token: new URLSearchParams(window.location.search).get("token") || undefined,
				item_code: data.get("item_code"),
				request_type: data.get("request_type"),
				reason: data.get("reason"),
			});
			window.location.reload();
		} catch (error) {
			showError(error.message);
			if (submit) submit.disabled = false;
		}
	}

	// Delivery options from shop_shipping_quotes providers (PR-Foundry/framework#396).
	// Nothing renders on a store with no provider: the flat rate stays as it was.
	// seq numbers each quote request; only the latest one's answer is applied.
	const shipping = { options: [], chosen: null, pickupPoint: null, pickupName: "", timer: null, seq: 0 };

	function shippingChoice() {
		const option = shipping.options.find((o) => o.key === shipping.chosen);
		if (!option) return {};
		return {
			shipping_option: option.key,
			pickup_point: option.needs_pickup_point ? shipping.pickupPoint : undefined,
			shipping_amount: option.amount,
		};
	}

	function checkoutField(name) {
		const input = document.querySelector(`[data-shop="checkout-form"] [name="${name}"]`);
		return input ? input.value.trim() : "";
	}

	function summaryValue(label) {
		// The order summary's money rows are a row of exactly two paragraphs, the label and
		// its figure, in both generated themes (money_row). Only such a row is updated, never
		// a stray paragraph that happens to read "Total" (review M10). A data-shop hook in the
		// generators would be firmer; it needs every theme page re-applied.
		for (const row of document.querySelectorAll("p")) {
			const figure = row.nextElementSibling;
			const pair = row.parentElement && row.parentElement.children.length === 2;
			if (pair && figure && figure.tagName === "P" && row.textContent.trim().toLowerCase() === label) {
				return figure;
			}
		}
		return null;
	}

	function shippingSection(form) {
		let section = form.querySelector('[data-shop="shipping-options"]');
		if (section) return section;
		section = document.createElement("fieldset");
		section.dataset.shop = "shipping-options";
		section.className = "shop-shipping";
		section.hidden = true;
		const payment = form.querySelector('input[name="payment_method"]');
		const anchor = payment ? payment.closest("fieldset, div") : form.querySelector('[type="submit"]');
		if (anchor && anchor.parentNode) anchor.parentNode.insertBefore(section, anchor);
		else form.appendChild(section);
		return section;
	}

	function scheduleQuote() {
		clearTimeout(shipping.timer);
		shipping.timer = setTimeout(loadShippingOptions, 400);
	}

	// Resolves false only when the quote request failed and its own error was shown. A failed
	// quote overtaken by a newer one shows nothing and resolves true, so a caller with its own
	// message to give still gives it (framework#415).
	async function loadShippingOptions() {
		const form = document.querySelector('[data-shop="checkout-form"]');
		if (!form) return true;
		const address = {};
		["address_line1", "address_line2", "city", "state", "country", "pincode"].forEach((field) => {
			address[field] = checkoutField(field);
		});
		const seq = ++shipping.seq;
		let result;
		try {
			result = await call("shop.storefront.checkout.get_shipping_options", {
				address,
				phone: checkoutField("phone"),
				pickup_point: shipping.pickupPoint,
			});
		} catch (error) {
			if (seq !== shipping.seq) return true;
			showError(error.message);
			return false;
		}
		// A slower, older quote (an address typed since) must not overwrite a newer one.
		if (seq !== shipping.seq) return true;
		if (!result.providers) return true;
		shipping.options = result.options || [];
		shipping.unavailable = result.unavailable || "";
		if (!shipping.options.some((o) => o.key === shipping.chosen && o.amount != null)) {
			const first = shipping.options.find((o) => o.amount != null);
			shipping.chosen = first ? first.key : null;
		}
		renderShipping(shippingSection(form));
		return true;
	}

	function renderShipping(section) {
		section.hidden = false;
		const rows = shipping.options.map((option) => {
			const available = option.amount != null;
			const radio = el("input", {
				type: "radio",
				name: "shipping_option",
				value: option.key,
				checked: option.key === shipping.chosen,
				disabled: !(available || option.needs_pickup_point),
			});
			radio.addEventListener("change", () => {
				shipping.chosen = radio.value;
				renderShipping(section);
			});
			return el(
				"label",
				{ class: "shop-shipping-option", dataset: { available: String(available) } },
				radio,
				el(
					"span",
					{ class: "shop-shipping-label" },
					option.label,
					option.message ? el("span", { class: "shop-shipping-note", text: option.message }) : null
				),
				el("span", { class: "shop-shipping-price", text: available ? option.formatted_amount : "" })
			);
		});
		const chosen = shipping.options.find((o) => o.key === shipping.chosen);
		let picker = null;
		if (chosen && chosen.needs_pickup_point) {
			const search = el("input", {
				id: "shop-pickup-search",
				type: "search",
				autocomplete: "off",
				placeholder: "Suburb, town or postal code",
				value: shipping.pickupName,
				dataset: { shop: "pickup-search" },
			});
			search.addEventListener("input", () => searchPickupPoints(search.value));
			picker = el(
				"div",
				{ class: "shop-pickup" },
				el("label", {
					class: "shop-pickup-label",
					htmlFor: "shop-pickup-search",
					text: chosen.pickup_point_label || "Pickup point",
				}),
				search,
				el("ul", { class: "shop-pickup-results", dataset: { shop: "pickup-results" } })
			);
		}
		const empty = el("p", {
			class: "shop-shipping-note",
			text: shipping.unavailable || "Enter your address to see delivery options.",
		});
		section.replaceChildren(el("legend", { text: "Delivery" }), ...(rows.length ? rows : [empty]), ...(picker ? [picker] : []));
		syncShippingSummary();
	}

	async function searchPickupPoints(query) {
		clearTimeout(shipping.searchTimer);
		shipping.searchTimer = setTimeout(async () => {
			const list = document.querySelector('[data-shop="pickup-results"]');
			if (!list || query.trim().length < 2) return;
			let points = [];
			try {
				points = await call("shop.storefront.checkout.search_pickup_points", {
					option: shipping.chosen,
					query,
				});
			} catch (error) {
				showError(error.message);
				return;
			}
			list.replaceChildren(
				...points.map((point) => {
					const button = el(
						"button",
						{ type: "button" },
						el("span", { class: "shop-pickup-name", text: point.name }),
						el("span", { class: "shop-shipping-note", text: point.address })
					);
					// Kept in the closure, never read back from the DOM.
					button.addEventListener("click", () => {
						shipping.pickupPoint = point.code;
						shipping.pickupName = point.name;
						loadShippingOptions();
					});
					return el("li", {}, button);
				})
			);
		}, 300);
	}

	function syncShippingSummary() {
		const option = shipping.options.find((o) => o.key === shipping.chosen);
		const submit = document.querySelector('[data-shop="checkout-form"] [type="submit"]');
		const ready = !!option && option.amount != null && (!option.needs_pickup_point || !!shipping.pickupPoint);
		if (submit) submit.disabled = !ready;
		if (!option || option.amount == null) return;
		const shippingCell = summaryValue("shipping");
		const totalCell = summaryValue("total");
		if (shippingCell) shippingCell.textContent = option.formatted_amount;
		if (totalCell) totalCell.textContent = option.formatted_total;
	}

	// Theme-neutral: inherits the page's font and colour, so both themes keep their look
	// without a re-generated page (the picker is added by script, not by the theme).
	const SHIPPING_CSS = `
		.shop-shipping { border: 0; padding: 0; margin: 0; display: flex; flex-direction: column; gap: 8px; width: 100%; }
		.shop-shipping legend { font-weight: 600; font-size: 15px; padding: 0 0 8px; }
		.shop-shipping-option { display: flex; align-items: flex-start; gap: 12px; padding: 12px 0;
			border-bottom: 1px solid color-mix(in srgb, currentColor 14%, transparent); cursor: pointer; }
		.shop-shipping-option[data-available="false"] { cursor: default; }
		.shop-shipping-option input { flex-shrink: 0; margin-top: 3px; }
		.shop-shipping-label { flex: 1; display: flex; flex-direction: column; gap: 2px; font-size: 15px; line-height: 20px; }
		.shop-shipping-price { flex-shrink: 0; min-width: 72px; text-align: right; font-variant-numeric: tabular-nums; font-size: 15px; }
		.shop-shipping-note { font-size: 13px; line-height: 18px; opacity: 0.72; }
		.shop-pickup { display: flex; flex-direction: column; gap: 6px; padding-top: 8px; }
		.shop-pickup-label { font-size: 14px; font-weight: 500; }
		.shop-pickup input { font: inherit; padding: 10px 12px; border: 1px solid color-mix(in srgb, currentColor 24%, transparent);
			border-radius: 6px; background: transparent; color: inherit; }
		.shop-pickup-results { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; }
		.shop-pickup-results button { all: unset; box-sizing: border-box; width: 100%; cursor: pointer; padding: 10px 2px;
			display: flex; flex-direction: column; gap: 2px; border-bottom: 1px solid color-mix(in srgb, currentColor 10%, transparent); }
		.shop-pickup-results button:focus-visible { outline: 2px solid currentColor; outline-offset: 2px; }
		.shop-pickup-name { font-size: 15px; }
	`;

	function injectShippingStyles() {
		if (document.getElementById("shop-shipping-css")) return;
		const style = document.createElement("style");
		style.id = "shop-shipping-css";
		style.textContent = SHIPPING_CSS;
		document.head.appendChild(style);
	}

	function initShipping() {
		const form = document.querySelector('[data-shop="checkout-form"]');
		if (!form) return;
		injectShippingStyles();
		["address_line1", "city", "state", "country", "pincode", "phone"].forEach((name) => {
			const input = form.querySelector(`[name="${name}"]`);
			if (input) input.addEventListener("change", scheduleQuote);
		});
		const picker = document.querySelector('[data-shop="address-picker"]');
		if (picker) picker.addEventListener("change", scheduleQuote);
		loadShippingOptions();
	}

	function initFilters() {
		const toggle = document.querySelector('[data-shop="filter-toggle"]');
		const panel = document.querySelector('[data-shop="filter-panel"]');
		if (!toggle || !panel) return;
		// applying a filter reloads the page, so the panel folds away on its own
		toggle.addEventListener("click", () => {
			const open = panel.dataset.open !== "true";
			panel.dataset.open = open ? "true" : "false";
			toggle.setAttribute("aria-expanded", open ? "true" : "false");
		});
	}

	function initBuyBar() {
		const bar = document.querySelector(".pdp-buybar");
		const anchor = document.querySelector('[data-shop="add-to-cart"]');
		if (!bar || !anchor || !("IntersectionObserver" in window)) return;
		new IntersectionObserver(
			(entries) => {
				bar.dataset.visible = entries[0].isIntersecting ? "false" : "true";
			},
			{ rootMargin: "-60px 0px 0px 0px" }
		).observe(anchor);
	}

	document.addEventListener("DOMContentLoaded", () => {
		initGallery();
		initVariantPicker();
		refreshCartCount();
		initReviewForm();
		preselectPayment();
		syncPaymentUI();
		initBuyBar();
		initFilters();
		initShipping();
		document
			.querySelectorAll('[data-shop="checkout-form"] input[name="payment_method"]')
			.forEach((radio) => radio.addEventListener("change", syncPaymentUI));
		const picker = document.querySelector('[data-shop="address-picker"]');
		if (picker) picker.addEventListener("change", () => applySavedAddress(picker));
	});
})();
