import frappe

NOTE = "IDSR edge case approved by KRCS, Oct 2026. Threshold and priority to confirm."


def execute():
	"""KRCS 1 Dec 2026: the working note on Diarrhoea with dehydration (under 5) is no longer shown. Only that exact
	note is cleared; any other note KRCS wrote is kept."""
	if not frappe.db.has_column("Alert Threshold Config", "note"):
		return
	for name in frappe.get_all("Alert Threshold Config", filters={"note": ["like", "IDSR edge case approved by KRCS%"]}, pluck="name"):
		if (frappe.db.get_value("Alert Threshold Config", name, "note") or "").strip() == NOTE:
			frappe.db.set_value("Alert Threshold Config", name, "note", "", update_modified=False)
