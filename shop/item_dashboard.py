from frappe import _


def get_data(data: dict) -> dict:
	"""List the item's shop product on the Item form's Connections tab (framework#437)."""
	data.setdefault("non_standard_fieldnames", {})["Shop Product"] = "item"
	data.setdefault("transactions", []).append({"label": _("Shop"), "items": ["Shop Product"]})
	return data
