// The Item form's way to the shop: create the item's shop product, or open it (framework#437).
frappe.ui.form.on("Item", {
	refresh(frm) {
		if (frm.is_new() || !frappe.model.can_read("Shop Product")) return;
		const manager = frappe.user.has_role(["Shop Manager", "System Manager"]);
		frappe.db
			.get_value("Shop Product", { item: frm.doc.name }, ["name", "published"])
			.then(({ message }) => {
				if (message && message.name) {
					frm.dashboard.add_comment(
						message.published ? __("On the shop: Published") : __("On the shop: Draft"),
						message.published ? "green" : "orange",
						true
					);
					if (manager) {
						frm.add_custom_button(__("Open in Shop"), () => {
							window.location.href = `/shop/products/${encodeURIComponent(message.name)}`;
						});
					}
					return;
				}
				// The shop sells a template, never one of its variants.
				if (manager && !frm.doc.variant_of && !frm.doc.disabled) {
					frm.add_custom_button(__("Create shop product"), () => {
						window.location.href = `/shop/products/new?mode=link&item=${encodeURIComponent(
							frm.doc.name
						)}`;
					});
				}
			});
	},
});
