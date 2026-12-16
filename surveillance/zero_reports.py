"""Zero reporting (KRCS 14 Dec 2026).

A CHP or CHV who saw nothing to report sends a zero report once a week. A worker counts as having reported in a week if they
sent a case report OR a zero report, on any channel of this system. USSD workers are counted from CBS as numbers only
(CBS Reporting Week: how many reported by USSD, zero reports and CBS's compliance rate); no names or phones are saved.
"""
import frappe
from frappe import _
from frappe.utils import add_days, get_fullname, getdate, now_datetime, nowdate

CHANNELS = ("Web", "Mobile", "WhatsApp")
MAX_WEEKS = 13


def week_start(d=None):
	d = getdate(d or nowdate())
	return add_days(d, -d.weekday())


def mask_phone(phone):
	"""+254712345678 -> +254•••••678, 0712345678 -> 0712•••678: enough to recognise a number, not to use it (KRCS 16 Dec 2026)."""
	p = "".join((phone or "").split())
	if len(p) < 8:
		return "•" * len(p)
	return p[:4] + "•" * (len(p) - 7) + p[-3:]


def _require_worker():
	from surveillance.health_units import CHP_ROLES
	if not (set(frappe.get_roles()) & CHP_ROLES):
		frappe.throw(_("Zero reports are sent by CHPs and CHVs."), frappe.PermissionError)


def _sent_case_report(user, week):
	return frappe.db.exists("Case Report", {"reported_by": user, "creation": ["between", [f"{week} 00:00:00", f"{add_days(week, 6)} 23:59:59"]]})


@frappe.whitelist(methods=["POST"])
def submit_zero_report(channel="Web"):
	"""'No cases this week' from the web form; mobile and WhatsApp call the same endpoint. Sending it twice changes nothing."""
	_require_worker()
	if channel not in CHANNELS:
		channel = "Web"
	week = week_start()
	user = frappe.session.user
	if not frappe.db.exists("Zero Report", {"user": user, "week_start": week}):
		frappe.get_doc({"doctype": "Zero Report", "user": user, "week_start": week, "channel": channel,
			"reported_on": now_datetime()}).insert(ignore_permissions=True)
	return my_zero_report_status()


@frappe.whitelist()
def my_zero_report_status():
	"""Has this worker reported this week? 'by' says how: a zero report or a case report."""
	_require_worker()
	week, user = week_start(), frappe.session.user
	zero = frappe.db.get_value("Zero Report", {"user": user, "week_start": week}, ["channel", "reported_on"], as_dict=True)
	case = bool(_sent_case_report(user, week))
	return {"week": str(week), "reported": bool(zero) or case, "by": "zero" if zero else ("case" if case else None),
		"channel": zero.channel if zero else None, "sentOn": str(zero.reported_on) if zero else None}


def _weeks(from_d, to_d):
	first, last, out = week_start(from_d), week_start(to_d), []
	while first <= last:
		out.append(first)
		first = add_days(first, 7)
	return out[-MAX_WEEKS:]


def reporting(f, chps):
	"""Completeness for the dashboard: per week, how many of the CHPs and CHVs in scope sent a case or zero report,
	who has not reported in the latest week, and the CBS (USSD) numbers for that week."""
	from surveillance.community_performance import _pct, _week_label
	weeks = _weeks(f.from_d, f.to_d)
	if not weeks:
		return None
	chp_set = set(chps)
	lo, hi = f"{weeks[0]} 00:00:00", f"{add_days(weeks[-1], 6)} 23:59:59"
	reported = {w: set() for w in weeks}
	if chp_set:
		for r in frappe.get_all("Case Report", filters={"reported_by": ["in", list(chp_set)], "creation": ["between", [lo, hi]]},
				fields=["reported_by", "creation"], limit_page_length=0):
			w = week_start(r.creation)
			if w in reported:
				reported[w].add(r.reported_by)
		for r in frappe.get_all("Zero Report", filters={"user": ["in", list(chp_set)], "week_start": ["in", weeks]},
				fields=["user", "week_start"], limit_page_length=0):
			w = getdate(r.week_start)
			if w in reported:
				reported[w].add(r.user)
	total = len(chp_set)
	latest = weeks[-1]
	silent = []
	if chp_set:
		from surveillance.hq_dashboard import _sub_names
		from surveillance.user_scope import user_sub_counties
		subs = _sub_names()
		for u in frappe.get_all("User", filters={"name": ["in", sorted(chp_set - reported[latest])]},
				fields=["name", "full_name", "mobile_no"], order_by="full_name", limit_page_length=200):
			areas = sorted({subs[i].sub_county_name for i in user_sub_counties(u.name) if i in subs})
			silent.append({"user": u.name, "name": u.full_name or get_fullname(u.name), "phone": mask_phone(u.mobile_no), "area": ", ".join(areas)})
	# community health units (villages) with at least one worker who reported, out of the units that have a worker in this view
	from surveillance.health_units import units_of
	unit_of = {u: units_of(u) for u in chp_set}
	all_units = {x for v in unit_of.values() for x in v}
	live_units = {x for u in reported[latest] for x in unit_of.get(u, [])}
	units = {"reporting": len(live_units), "total": len(all_units), "percent": _pct(len(live_units), len(all_units)),
		"quiet": sorted(frappe.get_all("Community Health Unit", filters={"name": ["in", sorted(all_units - live_units)]}, pluck="health_unit_name"))[:50]} if all_units else None
	# every community health unit that sent something in the chosen period, with how many reports (case and zero)
	unit_list = []
	if all_units:
		start, end = getdate(f.from_d), getdate(f.to_d)
		per = {}
		for r in frappe.get_all("Case Report", filters={"reported_by": ["in", list(chp_set)], "creation": ["between", [f"{start} 00:00:00", f"{end} 23:59:59"]]},
				fields=["reported_by", "community_health_unit"], limit_page_length=0):
			for x in ([r.community_health_unit] if r.community_health_unit else unit_of.get(r.reported_by, [])):
				per.setdefault(x, [0, 0])[0] += 1
		for r in frappe.get_all("Zero Report", filters={"user": ["in", list(chp_set)], "week_start": ["between", [week_start(start), end]]},
				fields=["user"], limit_page_length=0):
			for x in unit_of.get(r.user, []):
				per.setdefault(x, [0, 0])[1] += 1
		names = {u.name: u for u in frappe.get_all("Community Health Unit", filters={"name": ["in", sorted(per)]},
			fields=["name", "health_unit_name", "sub_county"], limit_page_length=0)}
		subs = {s.name: s.sub_county_name for s in frappe.get_all("Sub County", fields=["name", "sub_county_name"], limit_page_length=0)}
		for k, (cases, zero) in per.items():
			u = names.get(k)
			if u:
				unit_list.append({"unit": u.health_unit_name, "subCounty": subs.get(u.sub_county, ""), "reports": cases, "zeroReports": zero})
		unit_list.sort(key=lambda x: (-x["reports"], -x["zeroReports"], x["unit"]))
	cbs = frappe.db.get_value("CBS Reporting Week", {"week_start": latest},
		["ussd_reporters", "zero_reports", "compliance_rate", "stats_pulled", "updated_on"], as_dict=True)
	synced = frappe.db.get_global("cbs_last_sync_ok")
	if not cbs and synced:   # the feed ran and found no USSD reports yet this week: that is zero, not "unknown"
		cbs = frappe._dict(ussd_reporters=0, zero_reports=0, compliance_rate=0, stats_pulled=0, updated_on=synced)
	return {
		"week": str(latest), "weekLabel": _week_label(latest),
		"reported": len(reported[latest]), "total": total, "percent": _pct(len(reported[latest]), total),
		"weekly": {"labels": [_week_label(w) for w in weeks], "percent": [_pct(len(reported[w]), total) for w in weeks],
			"reported": [len(reported[w]) for w in weeks]},
		"silent": silent, "units": units, "unitList": unit_list[:100],
		"cbs": {"ussdReporters": cbs.ussd_reporters, "zeroReports": cbs.zero_reports if cbs.stats_pulled else None,
			"complianceRate": cbs.compliance_rate if cbs.stats_pulled else None, "updated": str(cbs.updated_on)} if cbs else None,
	}


def save_cbs_week(week, ussd_reporters=None, zero_reports=None, compliance_rate=None, stats_pulled=None):
	"""Numbers only, from the CBS feed. A value that is None keeps what was saved before."""
	week = week_start(week)
	name = frappe.db.get_value("CBS Reporting Week", {"week_start": week})
	doc = frappe.get_doc("CBS Reporting Week", name) if name else frappe.get_doc({"doctype": "CBS Reporting Week", "week_start": week})
	for k, v in (("ussd_reporters", ussd_reporters), ("zero_reports", zero_reports), ("compliance_rate", compliance_rate),
			("stats_pulled", stats_pulled)):
		if v is not None:
			doc.set(k, v)
	doc.updated_on = now_datetime()
	doc.save(ignore_permissions=True) if name else doc.insert(ignore_permissions=True)


def remind_silent():
	"""Scheduler (Friday morning): an in-app notice, and a phone push where the worker has the app, to every active CHP and CHV
	who has not sent a case or zero report this week. No email, no SMS (KRCS 14 Dec 2026)."""
	from surveillance import community_performance as cp
	f = frappe._dict(region=None, sub_county=None)
	week = week_start()
	for user in cp._chps(f):
		if frappe.db.exists("Zero Report", {"user": user, "week_start": week}) or _sent_case_report(user, week):
			continue
		frappe.get_doc({"doctype": "Notification Log", "for_user": user, "type": "Alert",
			"subject": "Reminder: send this week's report. If you saw nothing to report, send a zero report."}).insert(ignore_permissions=True)
