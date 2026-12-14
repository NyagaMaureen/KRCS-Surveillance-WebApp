"""Community surveillance performance now has its own permission (KRCS, 14 Dec 2026).

The dashboard tab used to open for everyone who sees the dashboard. So that nobody loses it, every role that has View
Analytics (View Dashboard) gets "View Community Surveillance Performance". Administrators can untick it per role in
Roles & Permissions. Safe to run again.
"""
import frappe

NEW = "view_community_performance"


def execute():
	from surveillance.capabilities import ROLE_CAPABILITY, sync_role_permissions
	roles = set(frappe.get_all(ROLE_CAPABILITY, filters={"capability": "view_analytics"}, pluck="role"))
	have = set(frappe.get_all(ROLE_CAPABILITY, filters={"capability": NEW}, pluck="role"))
	for role in sorted(roles - have):
		frappe.get_doc({"doctype": ROLE_CAPABILITY, "role": role, "capability": NEW}).insert(ignore_permissions=True)
		sync_role_permissions(role)
