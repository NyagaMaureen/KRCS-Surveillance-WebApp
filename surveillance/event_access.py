"""Who may read Surveillance Events, their signals and referrals through Frappe's own API (KRCS tests SEC-12, SEC-42, MAO-35).

The Review Queue already limits events by place (events._scope_filters), but /api/resource/Surveillance Event and
the report itself were separate routes: Dadaab officers could open Turkana West events, with the reporter and GPS, even
though the same report was refused. The same rule now applies to every list, count and single read through Frappe:

- CHA: the events their Review Queue shows (health_units.visible_events);
- officers and FHWs with a sub-county: events in their sub-county or sub-counties, and events with no location;
- region-limited users (no View All Regions): their region, and events with no location;
- everyone else with access to events (national users, System Managers): all.

Surveillance Signals follow their event. Referrals (Event Task): an FHW sees referrals to their own facility, a CHP their
own tasks, everyone else the tasks of events they may see. Server code that uses frappe.get_all is not affected.
"""
import frappe

from surveillance.capabilities import has_capability

EVENT = "`tabSurveillance Event`"


def _exempt(user):
	return user in ("Administrator",) or "System Manager" in frappe.get_roles(user)


def _event_rule(user):
	"""('all',) | ('names', [events]) | ('place', [lowercase names and ids]) | ('region', region)"""
	if _exempt(user):
		return ("all",)
	from surveillance.health_units import visible_events
	vis = visible_events(user)
	if vis is not None:
		return ("names", sorted(vis))
	from surveillance.user_scope import locked_area
	area = locked_area(user)
	if area:
		return ("place", sorted({n.strip().lower() for n in area.sub_counties} | {i.strip().lower() for i in area.ids}))
	if has_capability("view_all_regions", user) or not frappe.get_meta("User").has_field("assigned_region"):
		return ("all",)
	region = frappe.db.get_value("User", user, "assigned_region")
	return ("region", region) if region else ("all",)


def _event_sql(rule, table=EVENT):
	kind = rule[0]
	if kind == "all":
		return ""
	if kind == "names":
		names = ", ".join(frappe.db.escape(n) for n in rule[1]) or "''"
		return f"{table}.name in ({names})"
	if kind == "place":
		places = ", ".join(frappe.db.escape(p) for p in rule[1]) or "''"
		return f"(lower(trim(ifnull({table}.sub_county, ''))) in ({places}) or ifnull({table}.sub_county, '') = '')"
	return f"({table}.region = {frappe.db.escape(rule[1])} or ifnull({table}.sub_county, '') = '')"


def event_query(user=None):
	user = user or frappe.session.user
	return _event_sql(_event_rule(user))


def event_permission(doc, ptype=None, user=None):
	user = user or frappe.session.user
	rule = _event_rule(user)
	kind = rule[0]
	if kind == "all":
		return None
	if kind == "names":
		return doc.name in rule[1]
	sub = (doc.get("sub_county") or "").strip().lower()
	if kind == "place":
		return (not sub) or sub in rule[1]
	return (not sub) or doc.get("region") == rule[1]


def _events_of(user):
	sql = event_query(user)
	return f"select name from {EVENT}" + (f" where {sql}" if sql else "")


def signal_query(user=None):
	user = user or frappe.session.user
	if event_query(user) == "":
		return ""
	return f"(ifnull(`tabSurveillance Signal`.event, '') = '' or `tabSurveillance Signal`.event in ({_events_of(user)}))"


def signal_permission(doc, ptype=None, user=None):
	user = user or frappe.session.user
	if event_query(user) == "" or not doc.get("event"):
		return None
	return bool(frappe.db.sql(f"select 1 from {EVENT} where name = %s and {event_query(user)}", doc.event))


def _facility_of(user):
	if not frappe.get_meta("User").has_field("assigned_facility"):
		return None
	return frappe.db.get_value("User", user, "assigned_facility") or None


def task_query(user=None):
	user = user or frappe.session.user
	if _exempt(user):
		return ""
	t = "`tabEvent Task`"
	u = frappe.db.escape(user)
	mine = f"{t}.assigned_to = {u} or {t}.assigned_by = {u} or {t}.owner = {u}"
	fac = _facility_of(user)
	if fac:   # an FHW: referrals to their own facility
		return f"({t}.facility = {frappe.db.escape(fac)} or {mine})"
	rule = _event_rule(user)
	if rule[0] == "all":
		return ""
	return f"(({mine}) or {t}.event in ({_events_of(user)}))"


def task_permission(doc, ptype=None, user=None):
	user = user or frappe.session.user
	if _exempt(user):
		return None
	if user in (doc.get("assigned_to"), doc.get("assigned_by"), doc.owner):
		return None
	fac = _facility_of(user)
	if fac:
		return doc.get("facility") == fac
	rule = _event_rule(user)
	if rule[0] == "all":
		return None
	return bool(doc.get("event")) and bool(frappe.db.sql(f"select 1 from {EVENT} where name = %s and {event_query(user)}", doc.event))
