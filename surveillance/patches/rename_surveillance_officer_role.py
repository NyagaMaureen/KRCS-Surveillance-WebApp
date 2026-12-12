"""Role "Surveillance Officer" is now "KRCS Surveillance Officer" (KRCS UAT, 8 Dec 2026).

Safe on every site, and safe to run again:
- not renamed yet: renames the Role (Frappe updates users, role capabilities and permissions that link to it)
  and its Surveillance Role record
- already renamed by hand on the Desk: nothing to rename; only removes a leftover old record if the new one exists
- Knowledge Base documents that name the role in "Applied to" are updated, because that is plain text
"""
import frappe

OLD, NEW = "Surveillance Officer", "KRCS Surveillance Officer"


def _merge_into_new():
	"""Both roles exist (a deploy can recreate the old one from the fixtures): move users and capabilities across, then drop the old role."""
	users_with_new = set(frappe.get_all("Has Role", filters={"role": NEW}, fields=["parent", "parenttype"], as_list=True))
	for r in frappe.get_all("Has Role", filters={"role": OLD}, fields=["name", "parent", "parenttype"]):
		if (r.parent, r.parenttype) in users_with_new:
			frappe.db.delete("Has Role", {"name": r.name})
		else:
			frappe.db.set_value("Has Role", r.name, "role", NEW, update_modified=False)
	have = set(frappe.get_all("Role Capability", filters={"role": NEW}, pluck="capability"))
	for r in frappe.get_all("Role Capability", filters={"role": OLD}, fields=["name", "capability"]):
		if r.capability in have:
			frappe.db.delete("Role Capability", {"name": r.name})
		else:
			frappe.db.set_value("Role Capability", r.name, "role", NEW, update_modified=False)


def _rename(doctype):
	if not frappe.db.exists(doctype, OLD):
		return
	if frappe.db.exists(doctype, NEW):
		if doctype == "Role":
			_merge_into_new()
		frappe.delete_doc(doctype, OLD, ignore_permissions=True, force=True)
		return
	frappe.rename_doc(doctype, OLD, NEW, force=True)


def execute():
	_rename("Role")
	_rename("Surveillance Role")
	if frappe.db.exists("DocType", "Knowledge Document"):
		for row in frappe.get_all("Knowledge Document", filters={"applied_to": ["like", f"%{OLD}%"]}, fields=["name", "applied_to"]):
			parts = [p.strip() for p in (row.applied_to or "").split(",") if p.strip()]
			fixed = [NEW if p == OLD else p for p in parts]
			if fixed != parts:
				frappe.db.set_value("Knowledge Document", row.name, "applied_to", ", ".join(fixed), update_modified=False)
	frappe.db.commit()
