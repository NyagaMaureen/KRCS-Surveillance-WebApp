"""Monitoring Reports (SRS D.5, KRCS 16 Nov 2026).

  R34  Surveillance Signal Summary   signals in the period, by week, channel, disease and sub-county
  R35  Alert and Triage              events, priority, risk score and time to start verification
  R36  Investigation and Response    decisions, closures and field tasks for the events of the period
  R37  Data Quality                  the Data Quality checks for the period, plus MOH 505 completeness
  R38  AI Performance                how often each AI part agreed with what people decided
  R39  Operational KPI               the main performance measures, one row per sub-county
  R40  Integration Health            CBS, MOH 505, WhatsApp, push, AI model, speech to text, weather
  R40b System Health                 errors, background jobs, logins and phones waiting to send

R41 every report is generated the same way: get_report(report, filters) -> summary (cards, charts) and detail (table).
R42 filters: region, sub_county, from_date, to_date, disease, channel (each report says which it uses).
R43 summary and detail views.  R44 exports: CSV and Excel here (export_report); PDF and JPEG are made in the browser
and logged with log_export. Exports need Export Monitoring Reports.  R46 every generation and export is logged
(Report Run Log) and shows in the Audit Log.  R45 (scheduled reports) comes later.

Access: one permission per report, ticked in Roles & Permissions (KRCS 23 Nov 2026); with none ticked the page is
hidden. Users limited to a region see that region; Surveillance Officers, FHWs and CHAs see their own sub-county only
(user_scope.locked_area).

AI measures (R38, also on the dashboard's System Performance tab):
  Disease suggestions  the list of possible diseases shown to the officer (case definitions, possible diseases and the
                     AI model; logged by ai_classifier.get_report_candidates as AI Prediction rows, kind "Shown to officer")
                     against the report's final disease, once an officer chose it or its event was confirmed / escalated.
                     The model's own answers are also kept (kind "Model") for reference.
  Risk engine        events decided in the period: risk score 50+ ("High" or "Very high") against Confirmed / Escalated.
  Voice notes        Voice Extraction Review rows (logged when an officer adds details from a voice note).
  Speech to text     AI Model Metric rows the AI server sends from MLflow (push_model_metrics), e.g. metric "wer".
  Data Assistant     Chatbot Query Log, as on the AI Assistant Query Log page.
"""
import io
import json
from datetime import timedelta
from collections import Counter, defaultdict
from statistics import median

import frappe
from frappe.utils import add_days, cint, flt, get_datetime, getdate, now_datetime, nowdate

from surveillance.capabilities import has_capability, require_capability
from surveillance.user_scope import locked_area

EXPORT = "export_monitoring_reports"
PUSH = "push_model_metrics"
RUN_LOG = "Report Run Log"
HIGH_RISK = 50          # risk score at or above this is "High" or "Very high" (risk.LEVELS)
DECIDED_POSITIVE = {"Confirmed", "Escalated"}
SEEN_AGAIN_MINUTES = 10  # the same report with the same filters opened again within this is not logged twice

FILTERS_ALL = ["region", "sub_county", "period", "disease", "channel"]
REPORTS = [
	{"key": "R34", "title": "Surveillance Signal Summary", "filters": FILTERS_ALL,
	 "description": "How many signals came in, for which diseases, from where and through which channel."},
	{"key": "R35", "title": "Alert and Triage", "filters": ["region", "sub_county", "period", "disease"],
	 "description": "How many events there were, how urgent they were, and how fast officers started checking them."},
	{"key": "R36", "title": "Investigation and Response", "filters": ["region", "sub_county", "period", "disease"],
	 "description": "What was decided for each event, which are closed, and the field tasks done for them."},
	{"key": "R37", "title": "Data Quality", "filters": ["region", "sub_county", "period"],
	 "description": "Reports with a missing place, sent late or not matched to a disease, and facilities missing MOH 505 weeks."},
	{"key": "R38", "title": "AI Performance", "filters": ["region", "sub_county", "period", "disease"],
	 "description": "How often the AI's suggestions matched what officers decided in the end."},
	{"key": "R39", "title": "Operational KPI", "filters": ["region", "sub_county", "period", "channel"],
	 "description": "How fast reports are picked up and handled, sub-county by sub-county."},
	{"key": "R40", "title": "Integration Health", "filters": ["period"], "hq": True,
	 "description": "Whether data from CBS, MOH 505, WhatsApp, phones and the AI server is coming in."},
	{"key": "R40b", "title": "System Health", "filters": ["period"], "hq": True,
	 "description": "Errors, failed background jobs, sign-ins and phones with reports waiting to send."},
	{"key": "R41", "title": "Community Surveillance Performance", "filters": ["region", "sub_county", "period", "channel"],
	 "description": "How well community reporting performs: true and false signals, accuracy, how fast verification started, and what was done."},
]
REPORT_MAP = {r["key"]: r for r in REPORTS}


# ---------- access and filters ----------

def _require(report=None):
	if not _allowed_keys():
		frappe.throw("You do not have permission to see Monitoring Reports.", frappe.PermissionError)
	if report is None:
		return None
	r = REPORT_MAP.get(report)
	if not r:
		frappe.throw("Unknown report.")
	if not _report_allowed(r):
		frappe.throw("Your role cannot see this report. Ask your administrator to tick it in Roles & Permissions.",
			frappe.PermissionError)
	return r


# One permission per report, ticked in Roles & Permissions (KRCS 23 Nov 2026); none ticked: no Monitoring Reports
def _cap(code):
	return "monitoring_" + code.lower()


def _allowed_keys():
	from surveillance.capabilities import get_user_capabilities
	caps = get_user_capabilities()
	return {r["key"] for r in REPORTS if _cap(r["key"]) in caps}


def _report_allowed(r):
	return r["key"] in _allowed_keys()


SYSTEM_REPORTS = ("R37", "R38", "R40", "R40b")   # the Data & AI Admin dashboard's tabs: no case figures


def _parse(filters):
	if isinstance(filters, str):
		filters = json.loads(filters or "{}")
	return frappe._dict(filters or {})


def _filters(raw):
	"""The report filters after the user's area lock (hq_dashboard._f) plus disease."""
	from surveillance.hq_dashboard import _f
	raw = _parse(raw)
	f = _f(raw.region, raw.sub_county, raw.from_date, raw.to_date, raw.channel)
	f.disease = raw.disease or None
	area = locked_area()
	if area:
		from surveillance.user_scope import pick_sub_county
		f.scope = f"{pick_sub_county(area, raw.sub_county)} sub-county"
	elif f.sub_county:
		f.scope = f"{(raw.sub_county or '').strip()} sub-county"
	elif f.region:
		f.scope = frappe.db.get_value("Region", f.region, "region_name") or f.region
	else:
		f.scope = "National"
	f.weeks = _weeks(f)
	f.text = _filters_text(f)
	return f


def _filters_text(f):
	"""The filters in words, for the exported files and the Audit Log (KRCS 20 Nov 2026)."""
	from surveillance.hq_dashboard import CHANNEL_LABEL, _diseases
	parts = [f"Area: {f.scope}", f"Period: {f.from_d.strftime('%-d %b %Y')} to {f.to_d.strftime('%-d %b %Y')}",
		f"Disease: {_diseases()[f.disease].disease_name if f.disease and f.disease in _diseases() else (f.disease or 'All')}",
		f"Channel: {CHANNEL_LABEL.get(f.channel, f.channel) if f.channel else 'All'}"]
	return " · ".join(parts)


def _weeks(f):
	out, w = [], _week(f.from_d)
	while w <= f.to_d:
		out.append(w)
		w = add_days(w, 7)
	return out


def _week(d):
	d = getdate(d)
	return add_days(d, -d.weekday())


def _period_weeks(f):
	"""Whole weeks in the period: Last 4 weeks = 4 (it touches 5 calendar weeks)."""
	return max(1, min(round(((f.to_d - f.from_d).days + 1) / 7), 52))


def _moh_note(comp, weeks):
	"""MOH 505 reports come in weekly per facility, and are counted over the latest weeks that were uploaded."""
	if not comp.get("upTo"):
		return "no MOH 505 files uploaded yet"
	try:
		up = f" up to {_wlabel(comp['upTo'])}"
	except Exception:
		up = ""
	return f"of weekly facility reports, latest {weeks} weeks uploaded{up}"


def _wlabel(w):
	return f"W{getdate(w).isocalendar()[1]}"


def _in_period(v, f):
	return bool(v) and f.start <= get_datetime(v) <= f.end


def _pct(a, b, digits=1):
	return round(a * 100 / b, digits) if b else None


def _card(key, label, value, note=""):
	return {"key": key, "label": label, "value": value, "note": note}


def _chart(key, title, kind, labels, series, note=""):
	"""kind: bar | hbar | line | doughnut. series: [{label, data}]"""
	return {"key": key, "title": title, "type": kind, "labels": [str(x) for x in labels], "series": series, "note": note}


def _counter_chart(key, title, kind, counter, keys=None, label="Count", limit=None, note=""):
	items = [(k, counter.get(k, 0)) for k in keys] if keys else counter.most_common(limit)
	return _chart(key, title, kind, [k for k, _ in items], [{"label": label, "data": [n for _, n in items]}], note)


def _sub_of(name_or_text, subs=None):
	"""Case Report.sub_county is a Sub County link: its readable name, lower case for matching."""
	if not name_or_text:
		return ""
	subs = subs if subs is not None else _subs()
	s = subs.get(name_or_text)
	return ((s.sub_county_name if s else name_or_text) or "").strip()


def _subs():
	return {s.name: s for s in frappe.get_all("Sub County", fields=["name", "sub_county_name", "region"])}


def _scope_subs(f):
	"""Lower-case names of the pilot sub-counties in the user's scope."""
	from surveillance.events import _scope
	pilot, _d = _scope()
	names = set()
	for s in frappe.get_all("Sub County", filters={"region": f.region} if f.region else {}, fields=["sub_county_name"]):
		n = (s.sub_county_name or "").strip().lower()
		if n and (not pilot or n in pilot):
			names.add(n)
	if f.sub_county:
		names = {f.sub_county}
	return names


def _events(f, date_field="creation", extra_fields=()):
	from surveillance.hq_dashboard import _event_filters, _event_in_sub
	ef = _event_filters(f, **{date_field: ["between", [f.start, f.end]]})
	if f.disease:
		ef["disease"] = f.disease
	fields = ["name", "creation", "title", "disease", "disease_name", "severity", "status", "sub_county", "area", "region",
		"risk_score", "decision", "decided_on", "closed_on", "first_reported", "people", "reports", "outcome", *extra_fields]
	return [e for e in frappe.get_all("Surveillance Event", filters=ef, fields=fields, order_by="creation desc",
		limit_page_length=0) if _event_in_sub(e, f)]


def _risk_level(score):
	from surveillance.risk import LEVELS
	if score is None:
		return "—"
	return next((label for floor, label in LEVELS if cint(score) >= floor), "Low")


def _dt(v):
	return str(v)[:16] if v else ""


# ---------- R34 Surveillance Signal Summary ----------

def _r34(f):
	from surveillance.hq_dashboard import CHANNEL_LABEL, _diseases, _disease_label, _signals
	dis = _diseases()
	rows = _signals(f, dis, all_diseases=True)
	if f.disease:
		rows = [r for r in rows if r["disease"] == f.disease]
	from surveillance.alert_thresholds import active_diseases
	active = set(active_diseases())
	per_week = Counter(_week(r["at"]) for r in rows if r["at"])
	by_disease = Counter(_disease_label(dis, r["disease"]) for r in rows)
	by_sub = Counter(r["subCounty"] or "No sub-county" for r in rows)
	return {
		"cards": [
			_card("signals", "Signals received", len(rows), f"{sum(1 for r in rows if not r['disease'] or r['disease'] in active)} for active diseases"),
			_card("people", "People affected", sum(r["people"] for r in rows), "as reported"),
			_card("grouped", "Grouped into events", sum(1 for r in rows if r["event"]), "signals that formed or joined an event"),
			_card("escalated", "Escalated", sum(1 for r in rows if r["escalated"]), "to county / MOH"),
			_card("unmatched", "Not matched to a disease", sum(1 for r in rows if not r["disease"]), "need an officer's review"),
		],
		"charts": [
			_chart("weeks", "Signals per week", "bar", [_wlabel(w) for w in f.weeks],
				[{"label": "Signals", "data": [per_week.get(w, 0) for w in f.weeks]}]),
			_counter_chart("channels", "Signals by channel", "bar",
				Counter(CHANNEL_LABEL.get(r["channel"], r["channel"]) for r in rows), label="Signals"),
			_counter_chart("diseases", "Signals by disease", "hbar", by_disease, label="Signals", limit=12,
				note="The 12 most reported"),
			_counter_chart("subcounties", "Signals by sub-county", "hbar", by_sub, label="Signals"),
		],
		"columns": [("id", "Signal"), ("date", "Received"), ("channel", "Channel"), ("disease", "Disease"),
			("subCounty", "Sub-county"), ("category", "Human or animal"), ("type", "Signal type"), ("status", "Status"),
			("people", "People"), ("event", "Event")],
		"rows": [{"id": r["id"], "date": _dt(r["at"]), "channel": CHANNEL_LABEL.get(r["channel"], r["channel"]),
			"disease": _disease_label(dis, r["disease"]), "subCounty": r["subCounty"], "category": r["category"],
			"type": r["type"], "status": r["status"], "people": r["people"], "event": r["event"] or ""}
			for r in sorted(rows, key=lambda r: str(r["at"] or ""), reverse=True)],
	}


# ---------- R35 Alert and Triage ----------

def _r35(f):
	from surveillance import analytics
	events = _events(f)
	acts = analytics._actions(events)
	timing = {e.name: analytics.verification_timing(e, acts) for e in events}   # (hours, target, state)
	hours = {k: v[0] for k, v in timing.items()}
	started = [e for e in events if hours[e.name] is not None]
	t = analytics.timing_summary(events, acts)   # waiting past the target counts as late (KRCS 30 Nov 2026)
	per_week = defaultdict(list)
	for e in started:
		per_week[_week(e.creation)].append(hours[e.name])
	med = round(median(hours[e.name] for e in started), 1) if started else None
	sev = Counter(e.severity or "standard" for e in events)
	return {
		"cards": [
			_card("events", "Events created", len(events), "clusters of signals"),
			_card("high_risk", "High or very high risk", sum(1 for e in events if cint(e.risk_score) >= HIGH_RISK),
				f"risk score {HIGH_RISK} or more"),
			_card("started", "Verification started", len(started), f"of {len(events)} events"),
			_card("in_target", "Verification started on time", "—" if t["pct"] is None else f"{t['pct']:g}%",
				f"{t['onTime']} of {t['due']} events due; {t['overdue']} still waiting past their target" if t["due"] else "no event due yet"),
			_card("median", "Median time to start verification", "—" if med is None else _hours_text(med),
				f"of the {len(started)} event{'' if len(started) == 1 else 's'} where it started" if started else "verification not started yet"),
		],
		"charts": [
			_counter_chart("severity", "Events by priority", "bar", sev, keys=["critical", "high", "standard"], label="Events"),
			_counter_chart("risk", "Events by risk level", "bar", Counter(_risk_level(e.risk_score) for e in events),
				keys=["Very high", "High", "Medium", "Low"], label="Events"),
			_counter_chart("status", "Events by status", "bar", Counter(e.status for e in events),
				keys=["New", "Verified", "Investigating", "Confirmed", "Escalated", "Closed"], label="Events"),
			_chart("median_week", "Median hours to start verification, per week", "bar", [_wlabel(w) for w in f.weeks],
				[{"label": "Median hours", "data": [round(median(per_week[w]), 1) if per_week.get(w) else None for w in f.weeks]}],
				"Weeks with no verification started are empty"),
		],
		"columns": [("id", "Event"), ("disease", "Disease"), ("subCounty", "Sub-county"),
			("riskScore", "Risk score"), ("riskLevel", "Risk level"), ("status", "Status"), ("created", "Created"),
			("hours", "Time to start verification"), ("target", "Target"), ("inTarget", "On time"), ("decision", "Decision")],
		"rows": [{"id": e.name, "disease": e.disease_name or e.title or "", "subCounty": e.sub_county or "",
			"severity": e.severity or "", "riskScore": e.risk_score if e.risk_score is not None else "",
			"riskLevel": _risk_level(e.risk_score), "status": e.status, "created": _dt(e.creation),
			"hours": _hours_text(hours[e.name]) if hours[e.name] is not None else
				f"Not started ({_hours_text((now_datetime() - get_datetime(e.creation)).total_seconds() / 3600)} so far)",
			"target": f"{timing[e.name][1]} h",
			"inTarget": {"on_time": "Yes", "late": "No, started late", "overdue": "No, still waiting", "waiting": "Not due yet"}[timing[e.name][2]],
			"decision": e.decision or ""}
			for e in events],
		"notes": [
			"Time to start verification: hours from the event being created (its first signal arriving) to an officer pressing "
			"\"Start verification\" in the Review Queue. The median is the middle value: half the events started faster, half slower.",
			"Verification started on time: of the events that are due (verification started, or the target time has passed), "
			"how many started within the target for their disease (24, 48 or 72 hours). Events still waiting past their target "
			"count as late; events still within their target are not counted yet.",
			f"Risk score: the AI risk engine's score from 0 to 100; {HIGH_RISK} or more is High or Very high.",
		],
	}


# ---------- R36 Investigation and Response ----------

def _closed_at(e, acts):
	"""When the event was closed. Discarding closes an event too (at verification), but only "Close" sets closed_on,
	so a discarded event uses its decision time, or the time of its Discarded / Closed action."""
	if e.status != "Closed":
		return None
	if e.closed_on:
		return e.closed_on
	if e.decided_on:
		return e.decided_on
	at = [a.at for a in acts.get(e.name, []) if a.action in ("Discarded", "Closed") and a.at]
	return max(at) if at else None


def _r36(f):
	from frappe.utils import get_fullname
	from surveillance import analytics
	events = _events(f)
	names = [e.name for e in events]
	acts = analytics._actions(events)
	tasks = frappe.get_all("Event Task", filters={"event": ["in", names]}, limit_page_length=0, order_by="creation asc",
		fields=["name", "event", "task_type", "title", "assigned_to", "assigned_by", "status", "due_date", "completed_on",
			"creation", "outcome", "disease_name", "sub_county", "area", "facility"]) if names else []
	today = getdate(nowdate())
	by_event = defaultdict(list)
	for t in tasks:
		by_event[t.event].append(t)
	open_status = ("Assigned", "In progress", "Blocked")
	overdue = {t.name for t in tasks if t.status in open_status and t.due_date and getdate(t.due_date) < today}
	closed = {e.name: _closed_at(e, acts) for e in events}
	closed = {k: v for k, v in closed.items() if v}
	status_of = {e.name: e.status for e in events}
	days_to_close = {e.name: round((get_datetime(closed[e.name]) - get_datetime(e.creation)).total_seconds() / 86400, 1)
		for e in events if e.name in closed}
	decisions = Counter(e.decision or "No decision yet" for e in events)
	types = ["Field visit", "Referral", "Sample collection", "Follow-up", "Response action"]
	done = Counter(t.task_type for t in tasks if t.status == "Done")
	open_ = Counter(t.task_type for t in tasks if t.status in open_status)
	failed = Counter(t.task_type for t in tasks if t.status == "Could not complete")
	names_cache = {}

	def who(user):
		if not user:
			return ""
		if user not in names_cache:
			names_cache[user] = get_fullname(user)
		return names_cache[user]
	discarded = sum(1 for e in events if e.get("outcome") == "Discarded")
	return {
		"cards": [
			_card("events", "Events in the period", len(events)),
			_card("decided", "Decision made", sum(1 for e in events if e.decision), f"{decisions['Confirmed']} confirmed, {decisions['Escalated']} escalated"),
			_card("closed", "Closed", len(closed), f"{discarded} of them discarded at verification" if discarded else "events closed so far"),
			_card("days", "Median days to close", "—" if not days_to_close else f"{round(median(days_to_close.values()), 1)}", "from the event arriving to closing or discarding"),
			_card("tasks", "Field tasks", len(tasks), f"{sum(done.values())} done"),
			_card("overdue", "Tasks overdue", len(overdue), "past their due date, not done"),
		],
		"charts": [
			_counter_chart("decisions", "Decisions", "bar", decisions,
				keys=["Confirmed", "Not confirmed", "Discarded", "Escalated", "No decision yet"], label="Events"),
			_chart("tasks", "Field tasks by type", "hbar", types, [
				{"label": "Done", "data": [done.get(t, 0) for t in types]},
				{"label": "Still open", "data": [open_.get(t, 0) for t in types]},
				{"label": "Could not complete", "data": [failed.get(t, 0) for t in types]}]),
		],
		"tableTitle": "Events",
		"columns": [("id", "Event"), ("disease", "Disease"), ("subCounty", "Sub-county"), ("status", "Status"),
			("decision", "Decision"), ("decidedOn", "Decided on"), ("closedOn", "Closed on"), ("daysToClose", "Days to close"),
			("tasksDone", "Tasks done"), ("tasksTotal", "Tasks"), ("tasksOverdue", "Tasks overdue")],
		"rows": [{"id": e.name, "disease": e.disease_name or e.title or "", "subCounty": e.sub_county or "", "status": e.status,
			"decision": e.decision or "", "decidedOn": _dt(e.decided_on), "closedOn": _dt(closed.get(e.name)),
			"daysToClose": days_to_close.get(e.name, ""), "tasksDone": sum(1 for t in by_event[e.name] if t.status == "Done"),
			"tasksTotal": len(by_event[e.name]), "tasksOverdue": sum(1 for t in by_event[e.name] if t.name in overdue)} for e in events],
		"notes": [
			"Events in the period: events created in the period; their decisions, closures and tasks are counted whenever they happened.",
			"Closed includes events discarded at verification: discarding closes an event. Its closing date is when it was discarded.",
			"Tasks overdue: still assigned, in progress or blocked after their due date. The Detail view lists every task, "
			"who it was assigned to and its outcome (choose Field tasks).",
		],
		# second table: every field task of these events, what it was and who had it
		"tables": [{"key": "tasks", "title": "Field tasks", "columns": [("event", "Event"), ("type", "Type"),
			("task", "What to do"), ("place", "Place"), ("assignedTo", "Assigned to"), ("assignedBy", "Assigned by"),
			("assignedOn", "Assigned on"), ("due", "Due"), ("status", "Status"), ("completedOn", "Completed on"),
			("overdue", "Overdue"), ("outcome", "Outcome")],
			"rows": [{"id": t.name, "event": t.event, "type": t.task_type, "task": t.title or "",
				"place": ", ".join(x for x in [t.facility and f"Refer to {t.facility}", t.area, t.sub_county] if x),
				"assignedTo": who(t.assigned_to), "assignedBy": who(t.assigned_by), "assignedOn": _dt(t.creation),
				"due": str(t.due_date or ""), "status": t.status, "completedOn": _dt(t.completed_on),
				"overdue": "Yes" if t.name in overdue else ("" if t.status in open_status else "No"),
				"outcome": (t.outcome or "")[:300], "eventStatus": status_of.get(t.event, "")} for t in tasks]}],
	}


# ---------- R37 Data Quality ----------

DQ_LABELS = {"location": "Missing place", "late": "Sent late", "unclassified": "No disease matched",
	"duplicate": "Possible duplicate", "completeness": "MOH 505 week missing"}


def _r37(f):
	"""The Data Quality page's checks (officer.get_data_quality), for this period and area. Issues already checked
	on the Data Quality page are kept here and marked Checked."""
	from surveillance.analytics import _completeness
	from surveillance.officer import DQ_DISMISS
	dismissed = set(frappe.get_all(DQ_DISMISS, pluck="issue_key")) if frappe.db.table_exists(DQ_DISMISS) else set()
	subs = _subs()
	issues = []

	def add(kind, key, record, detail, source, at=None, sub=""):
		issues.append({"kind": DQ_LABELS[kind], "record": record, "detail": detail, "source": source, "date": _dt(at),
			"subCounty": sub, "checked": "Yes" if f"{kind}:{key}" in dismissed else "No"})

	cr = {"creation": ["between", [f.start, f.end]]}
	if f.region and not f.sub_county:
		cr["region"] = f.region
	reports = [r for r in frappe.get_all("Case Report", filters=cr, limit_page_length=0, order_by="creation asc",
		fields=["name", "location_name", "sub_county", "latitude", "longitude", "onset_date", "creation", "suspected_disease",
			"review_outcome", "symptom_tags", "reported_by", "owner", "channel"])
		if not f.sub_county or _sub_of(r.sub_county, subs).lower() == f.sub_county]
	for r in reports:
		sub, src = _sub_of(r.sub_county, subs), r.channel or "Web"
		if not r.sub_county:
			add("location", r.name, r.name, f"No sub-county. Place given: {r.location_name or 'none'}.", src, r.creation)
		elif r.latitude in (None, 0) and r.longitude in (None, 0):
			add("location", r.name, r.name, "No GPS point, so it does not show on the map.", src, r.creation, sub)
		if r.onset_date and getdate(r.creation) > add_days(getdate(r.onset_date), 1):
			add("late", r.name, r.name, f"Sent {(getdate(r.creation) - getdate(r.onset_date)).days} days after symptoms started.",
				src, r.creation, sub)
		if not r.suspected_disease and not r.review_outcome:
			add("unclassified", r.name, r.name, f"Symptoms: {r.symptom_tags or 'none given'}.", src, r.creation, sub)
	groups = defaultdict(list)
	for r in reports:
		groups[(r.reported_by or r.owner, (r.sub_county or "").lower(), (r.symptom_tags or "").lower())].append(r)
	for grp in groups.values():
		for a, b in zip(grp, grp[1:]):
			if (get_datetime(b.creation) - get_datetime(a.creation)).total_seconds() <= 86400:
				add("duplicate", f"{a.name}|{b.name}", f"{a.name} and {b.name}", "Same reporter, place and symptoms within 24 hours.",
					b.channel or "Web", b.creation, _sub_of(b.sub_county, subs))

	sf = {"source": "CBS", "signal_date": ["between", [f.start, f.end]]}
	if f.region and not f.sub_county:
		sf["region"] = f.region
	for s in frappe.get_all("Surveillance Signal", filters=sf, fields=["ref", "disease", "sub_county", "area", "signal_date"],
			limit_page_length=0):
		if f.sub_county and (s.sub_county or "").strip().lower() != f.sub_county:
			continue
		if not s.sub_county:
			add("location", f"cbs-{s.ref}", f"USSD report {s.ref}", f"No sub-county. Place given: {s.area or 'none'}.", "CBS", s.signal_date)
		if not s.disease or s.disease == "unclassified-illness":
			add("unclassified", f"cbs-{s.ref}", f"USSD report {s.ref}", "No disease matched.", "CBS", s.signal_date, s.sub_county or "")

	weeks = _period_weeks(f)
	comp = _completeness(weeks, _scope_subs(f))
	for c in comp.get("facilities") or []:
		if c["pct"] < 100:
			add("completeness", f"{c['facility']}:{comp.get('upTo')}", c["facility"],
				f"{c['reported']} of the last {c['weeks']} weeks reported.", "MOH 505", comp.get("upTo"), c["subCounty"] or "")

	kinds = Counter(i["kind"] for i in issues)
	low = sorted(comp.get("facilities") or [], key=lambda c: c["pct"])[:15]
	return {
		"cards": [
			_card("issues", "Issues found", len(issues), f"{sum(1 for i in issues if i['checked'] == 'Yes')} already checked"),
			_card("checked", "Reports checked", len(reports), "field reports in the period"),
			_card("location", "Missing place", kinds[DQ_LABELS["location"]]),
			_card("late", "Sent late", kinds[DQ_LABELS["late"]], "more than a day after symptoms started"),
			_card("duplicate", "Possible duplicates", kinds[DQ_LABELS["duplicate"]]),
			_card("completeness", "MOH 505 reports received", "—" if comp.get("overall") is None else f"{comp['overall']}%",
				_moh_note(comp, weeks)),
		],
		"charts": [
			_counter_chart("kinds", "Issues by kind", "hbar", kinds, keys=list(DQ_LABELS.values()), label="Issues"),
			_counter_chart("sources", "Issues by source", "bar", Counter(i["source"] for i in issues), label="Issues"),
			_chart("facilities", "MOH 505 completeness, lowest facilities", "hbar", [c["facility"] for c in low],
				[{"label": "% of weeks reported", "data": [c["pct"] for c in low]}], "Percent of weeks reported"),
		],
		"columns": [("kind", "Issue"), ("record", "Record"), ("detail", "Detail"), ("source", "Source"), ("subCounty", "Sub-county"),
			("date", "Date"), ("checked", "Checked")],
		"rows": sorted(issues, key=lambda i: i["date"], reverse=True),
	}


# ---------- R38 AI Performance ----------

SHOWN = "Shown to officer"
AI_CARD_NOTE = {"top_suggestion": "First suggestion right", "in_suggestions": "Right disease in the suggested possible diseases",
	"priority_caught": "Priority cases caught", "alerts_real": "Alerts confirmed as real", "alerts_false": "False alarms",
	"images": "Photos classified correctly",
	"risk_agree": "Risk score agreed with the officer", "ack_time": "Time to acknowledge",
	"voice": "Voice note details accepted", "wer": "Word error rate",
	"answer_rate": "Questions answered", "helpful": "Answers rated helpful"}
SOURCE_LABEL = {"Case definition": "Case definition", "Possible": "Possible (warning sign)", "Model": "AI model",
	"Unlikely": "Listed as unlikely"}


def _suggestions(f):
	"""For each report, the first list of suggested diseases an officer was shown in the period (what they saw before
	deciding), with the report's final disease. Judged only when a person settled the disease: the officer chose it
	(classified_by = Officer), or its event was confirmed or escalated with that disease."""
	if not frappe.db.table_exists("AI Prediction") or not frappe.db.has_column("AI Prediction", "kind"):
		return []
	rows = frappe.get_all("AI Prediction", filters={"kind": SHOWN, "predicted_on": ["between", [f.start, f.end]]},
		limit_page_length=0, order_by="predicted_on asc",
		fields=["case_report", "predicted_on", "predicted_disease", "top_group", "suggested", "suggested_sources"])
	first = {}
	for r in rows:
		first.setdefault(r.case_report, r)
	if not first:
		return []
	subs = _subs()
	reports = {c.name: c for c in frappe.get_all("Case Report", filters={"name": ["in", list(first)]}, limit_page_length=0,
		fields=["name", "suspected_disease", "classified_by", "region", "sub_county"])}
	ev_of = {s.ref: s.event for s in frappe.get_all("Surveillance Signal", filters={"source": "Field", "ref": ["in", list(first)]},
		fields=["ref", "event"], limit_page_length=0)}
	decision = {e.name: e.decision for e in frappe.get_all("Surveillance Event",
		filters={"name": ["in", [e for e in ev_of.values() if e] or [""]]}, fields=["name", "decision"], limit_page_length=0)}
	out = []
	for name, p in first.items():
		c = reports.get(name)
		if not c:
			continue
		sub = _sub_of(c.sub_county, subs)
		if f.sub_county and sub.lower() != f.sub_county:
			continue
		if f.region and not f.sub_county and c.region != f.region:
			continue
		if f.disease and c.suspected_disease != f.disease:
			continue
		keys = [k for k in (p.suggested or "").split(",") if k]
		sources = (p.suggested_sources or "").split(",")
		settled_by = ("Officer" if c.classified_by == "Officer" else
			"Event confirmed" if decision.get(ev_of.get(name)) in DECIDED_POSITIVE else None)
		p.update({"final": c.suspected_disease, "decidedBy": c.classified_by, "settledBy": settled_by, "subCounty": sub,
			"shownKeys": keys, "sources": dict(zip(keys, sources)), "judged": bool(settled_by and c.suspected_disease)})
		out.append(p)
	return out


def _measure(key, part, measure, value, based, how, unit="%", target=None, at_most=False, not_in_use=False, plain=""):
	"""target: the baseline from the system design (section 7, proposed starting points to confirm with the Public
	Health Specialist). at_most: lower is better (e.g. false alarms). status: Meets target / Below target / Above target /
	Not enough data yet / Not in use yet / None when there is no target (KRCS 27 Nov 2026)."""
	if not_in_use:
		status = "Not in use yet"
	elif target is None:
		status = None
	elif value is None:
		status = "Not enough data yet"
	elif at_most:
		status = "Meets target" if value <= target else "Above target"
	else:
		status = "Meets target" if value >= target else "Below target"
	return {"key": key, "part": part, "measure": measure, "value": value, "unit": unit, "based": based, "how": how,
		"plain": plain or ("Not in use yet" if not_in_use else "No data yet" if value is None else ""),   # the measure in words, with counts
		"target": target, "targetText": None if target is None else f"{'≤' if at_most else '≥'} {target:g}{unit.strip()}",
		"status": status}


def _epi_alert_reviews(f, rows_out=None):
	"""Epi Trends alerts decided in the period: (real, false alarms, decided). An alert is decided on Epi Trends with
	Mark as reviewed (No action needed or Data error: a false alarm), or through its Review Queue investigation:
	real when that event was confirmed or escalated, a false alarm when it was discarded or closed as no event found.
	rows_out: a list to fill with one row per alert decided, for the R38 detail (KRCS 30 Nov 2026)."""
	if not frappe.db.table_exists("Risk Alert"):
		return 0, 0, 0
	from surveillance.alerts import _related_events
	filters = {"status": ["in", ["Confirmed", "Resolved", "Rejected"]], "modified": [">=", f.start]}
	if f.get("sub_county"):   # Risk Alerts hold the sub-county name, not a region
		filters["sub_county"] = frappe.db.get_value("Sub County", f.sub_county, "sub_county_name") or f.sub_county
	elif f.get("region"):
		filters["sub_county"] = ["in", frappe.get_all("Sub County", filters={"region": f.region}, pluck="sub_county_name") or [""]]
	real = false = 0
	for r in frappe.get_all("Risk Alert", filters=filters, fields=["name", "status", "reviewed_on", "modified", "disease_name",
			"sub_county", "week_start", "review_outcome"], limit_page_length=0):
		if not (f.start <= get_datetime(r.reviewed_on or r.modified) <= f.end):
			continue
		events, result = [], None
		if r.status == "Rejected":
			false += 1
			result = "False alarm"
		else:
			events = _related_events(frappe._dict(frappe.get_doc("Risk Alert", r.name).as_dict()))
			if any(e["status"] in ("Confirmed", "Escalated") or e.get("outcome") == "Responded" for e in events):
				real += 1
				result = "Real"
			elif events:
				false += 1
				result = "False alarm"
		if rows_out is not None and result:
			rows_out.append({"alert": r.name, "disease": r.disease_name or "", "subCounty": r.sub_county or "",
				"week": str(r.week_start or ""), "decided": _dt(r.reviewed_on or r.modified), "result": result,
				"how": f"Marked as reviewed: {r.review_outcome}" if r.status == "Rejected" and r.review_outcome
				else ("Investigated: " + ", ".join(e["id"] for e in events)) if events else "Marked as reviewed"})
	return real, false, real + false


def ai_measures(f, sugg=None, decided=None):
	"""The AI measures for this period and area. Also used by hq_dashboard.get_performance (AI performance panel)."""
	from surveillance.hq_dashboard import _chatbot, _diseases
	sugg = _suggestions(f) if sugg is None else sugg
	judged = [s for s in sugg if s.judged]
	top = [s for s in judged if s.shownKeys and s.shownKeys[0] == s.final]
	listed = [s for s in judged if s.final in s.shownKeys]

	decided = _events(f, "decided_on") if decided is None else decided
	decided = [e for e in decided if e.decision]
	high = [e for e in decided if cint(e.risk_score) >= HIGH_RISK]
	# the risk score agreed with the officer: high risk (50 or more) and confirmed or escalated, or lower risk and not
	# (system design: officer override rate 20% or less, so agreement 80% or more; KRCS 30 Nov 2026)
	agree = [e for e in decided if (cint(e.risk_score) >= HIGH_RISK) == (e.decision in DECIDED_POSITIVE)]
	high_not = sum(1 for e in high if e.decision not in DECIDED_POSITIVE)
	low_yes = sum(1 for e in decided if cint(e.risk_score) < HIGH_RISK and e.decision in DECIDED_POSITIVE)
	# time to acknowledge an alert = time from the event arriving to someone starting verification
	from surveillance import analytics
	created = _events(f)
	acts = analytics._actions(created)
	ack = [h for e in created if (h := analytics._hours_to_verify(e, acts)) is not None]
	ack_med = median(ack) if ack else None
	ack_unit = " min" if ack_med is not None and ack_med < 1 else " h"
	ack_text = _hours_text(ack_med) if ack_med is not None else ""
	ack_med = None if ack_med is None else (round(ack_med * 60) if ack_med < 1 else round(ack_med, 1))

	voice = _voice_reviews(f)
	offered = sum(cint(v.offered) for v in voice)
	accepted = sum(min(cint(v.accepted), cint(v.offered)) for v in voice)

	speech = _speech_correct()
	speech_avg = round(sum(v for _l, v, _d in speech) / len(speech), 1) if speech else None
	speech_based = ", ".join(f"{label} {v}%" for label, v, _d in speech) if speech else "Not sent by the AI server yet"
	wer = None if speech_avg is None else round(100 - speech_avg, 1)
	questions, rate, helpful, _asked = _chatbot(f, _diseases())
	usable, guidance, said_yes, rated = _assistant_counts(f)
	none = "No data yet"
	# priority diseases caught: of the reports that ended up a priority disease, how many had it in the suggestions
	try:
		from surveillance.triage import _queue_diseases
		priority = _queue_diseases()
	except Exception:  # noqa: BLE001
		priority = set()
	prio = [s for s in judged if s.final in priority]
	prio_caught = [s for s in prio if s.final in s.shownKeys]
	real, false, reviewed = _epi_alert_reviews(f)

	def of(n, total, what):
		return f"{n} of {total} {what}" if total else ""

	return [
		_measure("top_suggestion", "Disease suggestions", "First suggestion was the right disease",
			_pct(len(top), len(judged)), f"{len(judged)} reports" if judged else none,
			"The first disease on the list the officer saw, against the disease the report ended up with (the officer's "
			"choice, or the event being confirmed).", target=80,
			plain=of(len(top), len(judged), "reports: the first suggestion was the right disease")),
		_measure("in_suggestions", "Disease suggestions", "Right disease was in the suggested possible diseases",
			_pct(len(listed), len(judged)), f"{len(judged)} reports" if judged else none,
			"Case definitions, possible diseases and the AI model's suggestions, as shown to the officer.",
			plain=of(len(listed), len(judged), "reports: the right disease was in the suggested possible diseases")),
		_measure("priority_caught", "Disease suggestions", "Priority disease cases the suggestions caught",
			_pct(len(prio_caught), len(prio)), f"{len(prio)} priority disease reports" if prio else none,
			"Reports that ended up a priority disease (such as cholera) where that disease was in the suggestions. "
			"A missed case costs more than a false alarm, so the target is higher.", target=90,
			plain=of(len(prio_caught), len(prio), "reports that turned out to be a priority disease: that disease was in the suggestions")),
		_measure("risk_agree", "Risk score", "Risk score agreed with the officer's decision", _pct(len(agree), len(decided)),
			f"{len(decided)} events decided" if decided else none,
			f"High or very high risk (score {HIGH_RISK} or more) and the officer confirmed or escalated, or lower risk and the "
			"officer discarded or closed it. A low result means the risk settings need a review with the officers.", target=80,
			plain=(of(len(agree), len(decided), "decided events: the risk score agreed with the officer's decision")
				+ (f" ({high_not} high risk but not confirmed, {low_yes} lower risk but confirmed or escalated)" if high_not or low_yes else ""))),
		_measure("ack_time", "Risk score", "Time to acknowledge an alert (median)", ack_med,
			f"{len(ack)} events where verification started" if ack else none,
			"From the event arriving to someone starting verification, to show alerts are acted on. No target.", unit=ack_unit,
			plain=f"Half of the {len(ack)} events had verification started within {ack_text}" if ack else ""),
		_measure("voice", "Voice notes", "Details from voice notes that officers accepted", _pct(accepted, offered),
			f"{offered} details on {len(voice)} reports" if offered else none,
			"Symptoms, age and other details picked from voice notes, against what officers added to the report.", target=85,
			plain=of(accepted, offered, "details picked from voice notes were kept by the officer")),
		_measure("wer", "Speech to text", "Word error rate", wer, speech_based,
			"Share of words heard wrongly when each speech model is tested on recordings where the right words are known "
			"(average of the languages). Lower is better.", target=25, at_most=True,
			plain=f"Of every 100 words in the test recordings, {wer:g} were heard wrong" if wer is not None else "No test results from the AI server yet"),
		_measure("answer_rate", "Data Assistant", "Questions answered from KRCS documents", rate,
			f"{questions} questions" if questions else none,
			"Questions answered from approved KRCS documents. Others go to a person, not a guess. Questions about using the "
			"app are not counted.", target=70,
			plain=of(usable, guidance, "questions were answered from KRCS documents; the rest went to a person")),
		_measure("helpful", "Data Assistant", "Answers rated helpful", helpful,
			"of the answers users rated" if helpful is not None else none,
			"Users can mark an answer helpful or not. No target.",
			plain=of(said_yes, rated, "rated answers were marked helpful")),
		_measure("alerts_real", "Epi Trends alerts", "Rise alerts that turned out real", _pct(real, reviewed),
			f"{reviewed} alerts decided" if reviewed else none,
			"Epi Trends rise alerts that officers have decided on. Real: investigated in the Review Queue and the event was "
			"confirmed or escalated. False alarm: marked as reviewed (no action needed or a data error), or the investigation "
			"was discarded or closed with no event found. Alerts still waiting or being investigated are not counted.",
			target=75,
			plain=(of(real, reviewed, "rise alerts officers decided on turned out real")
				+ (f"; the other {false} {'was a false alarm' if false == 1 else 'were false alarms'}" if false else ""))),
		_measure("images", "Image classification", "Photos classified correctly", None, "Not in use yet",
			"Photos of skin conditions, once labelled reference images are available.", target=80, not_in_use=True,
			plain="Not in use yet"),
	]


def _assistant_counts(f):
	"""(answered from documents, guidance questions, rated helpful, rated) for the Data Assistant sentences."""
	if not frappe.db.table_exists("Chatbot Query Log"):
		return 0, 0, 0, 0
	from surveillance.chatbot_log import MATCHED, NOT_GUIDANCE
	rows = frappe.get_all("Chatbot Query Log", filters={"level": "Conversation", "creation": ["between", [f.start, f.end]]},
		fields=["outcome", "access_decision", "feedback_helpful"], limit_page_length=0)
	guidance = [r for r in rows if r.outcome not in NOT_GUIDANCE and r.access_decision != "DENY"]
	rated = [r for r in rows if r.feedback_helpful]
	return (sum(1 for r in guidance if r.outcome in MATCHED), len(guidance), sum(1 for r in rated if r.feedback_helpful == "Yes"),
		len(rated))


def _speech_correct():
	"""[(language, % of words heard correctly, test date)] from the latest word error rate of each speech model."""
	out = []
	for m in _latest_per_model(("wer", "word_error_rate")):
		wer = flt(m.value) * 100 if flt(m.value) <= 1 else flt(m.value)   # MLflow may send 0.12 or 12
		out.append((_stt_label(m.model), round(max(0, 100 - wer), 1), getdate(m.recorded_on).strftime("%-d %b")))
	return out


def _voice_reviews(f):
	if not frappe.db.table_exists("Voice Extraction Review"):
		return []
	rows = frappe.get_all("Voice Extraction Review", filters={"reviewed_on": ["between", [f.start, f.end]]},
		fields=["case_report", "offered", "accepted", "reviewed_on"], limit_page_length=0)
	if not rows or not (f.region or f.sub_county):
		return rows
	subs = _subs()
	where = {c.name: c for c in frappe.get_all("Case Report", filters={"name": ["in", [r.case_report for r in rows]]},
		fields=["name", "region", "sub_county"], limit_page_length=0)}
	out = []
	for r in rows:
		c = where.get(r.case_report)
		if not c:
			continue
		if f.sub_county and _sub_of(c.sub_county, subs).lower() != f.sub_county:
			continue
		if f.region and not f.sub_county and c.region != f.region:
			continue
		out.append(r)
	return out


def _latest_per_model(names):
	"""The newest value of these metrics for each model (e.g. speech to text English, Kiswahili, mixed)."""
	if not frappe.db.table_exists("AI Model Metric"):
		return []
	latest = {}
	for r in frappe.get_all("AI Model Metric", filters={"metric": ["in", list(names)]}, order_by="recorded_on desc",
			fields=["model", "metric", "value", "model_version", "run_id", "recorded_on"], limit=500):
		latest.setdefault(r.model, r)
	return sorted(latest.values(), key=lambda r: r.model)


def _stt_label(model):
	"""speech-to-text-sw -> Kiswahili"""
	tail = (model or "").rsplit("-", 1)[-1].lower()
	return {"en": "English", "sw": "Kiswahili", "mixed": "Mixed"}.get(tail, model)


def _r38(f):
	from surveillance.hq_dashboard import _diseases, _disease_label
	dis = _diseases()
	sugg = _suggestions(f)
	decided = _events(f, "decided_on")
	measures = ai_measures(f, sugg, decided)
	judged = [s for s in sugg if s.judged]
	per_week = defaultdict(lambda: [0, 0])
	for s in judged:
		w = _week(s.predicted_on)
		per_week[w][1] += 1
		per_week[w][0] += bool(s.shownKeys) and s.shownKeys[0] == s.final
	# which kind of suggestion had the final disease (the first one that did)
	came_from = Counter(SOURCE_LABEL.get(s.sources.get(s.final), s.sources.get(s.final)) if s.final in s.shownKeys else "Not suggested"
		for s in judged)
	decided = [e for e in decided if e.decision]
	high = lambda e: cint(e.risk_score) >= HIGH_RISK   # noqa: E731
	pos = lambda e: e.decision in DECIDED_POSITIVE      # noqa: E731
	speech = _speech_correct()

	def name(k):
		return _disease_label(dis, k) if k else ""

	def shown(s):
		return "; ".join(f"{i + 1}. {name(k)} ({SOURCE_LABEL.get(s.sources.get(k), s.sources.get(k) or '')})" for i, k in enumerate(s.shownKeys))
	return {
		"cards": [dict(_card(m["key"], m["part"], "—" if m["value"] is None else f"{m['value']}{m['unit']}",
			(AI_CARD_NOTE.get(m["key"], m["measure"]).lower() if m["value"] is not None else "No data yet")
			+ (f" · target {m['targetText']}" if m.get("targetText") else "")), status=m.get("status")) for m in measures],
		"extraCharts": [
			_chart("speech", "Speech to text: word error rate, by language", "bar", [x[0] for x in speech],
				[{"label": "% of words wrong", "data": [round(100 - x[1], 1) for x in speech]}],
				"Latest test of each speech model. Target 25% or less"),
		],
		"measures": measures,
		"charts": [
			_chart("agree_week", "First suggestion matched the final disease, per week", "line", [_wlabel(w) for w in f.weeks],
				[{"label": "% matched", "data": [_pct(*per_week[w]) if per_week.get(w) else None for w in f.weeks]}],
				"Weeks with no settled reports are empty"),
			_counter_chart("came_from", "Where the final disease was in the suggestions", "hbar", came_from,
				keys=[SOURCE_LABEL["Case definition"], SOURCE_LABEL["Possible"], SOURCE_LABEL["Model"], SOURCE_LABEL["Unlikely"], "Not suggested"],
				label="Reports", note="Case definitions, possible diseases and the AI model, as shown to the officer"),
			_chart("risk", "Risk score against the officer's decision", "hbar",
				["High risk, confirmed or escalated", "High risk, not confirmed", "Lower risk, confirmed or escalated", "Lower risk, not confirmed"],
				[{"label": "Events", "data": [sum(1 for e in decided if high(e) and pos(e)), sum(1 for e in decided if high(e) and not pos(e)),
					sum(1 for e in decided if not high(e) and pos(e)), sum(1 for e in decided if not high(e) and not pos(e))]}]),
		],
		"notes": [
			"Suggestions start being saved when this update is installed: reports opened by an officer before then are not counted.",
			"A report counts once its disease is settled: an officer chose it on the report, or its event was confirmed or escalated.",
		],
		"columns": [("report", "Report"), ("date", "First shown"), ("subCounty", "Sub-county"), ("first", "First suggestion"),
			("shown", "All suggestions shown"), ("final", "Final disease"), ("settledBy", "Settled by"), ("firstMatched", "First matched"),
			("inList", "In the list")],
		"tableTitle": "Disease suggestions",
		"tables": _r38_tables(f, decided, high, pos),
		"rows": [{"report": s.case_report, "date": _dt(s.predicted_on), "subCounty": s.subCounty,
			"first": f"{name(s.shownKeys[0])} ({SOURCE_LABEL.get(s.sources.get(s.shownKeys[0]), '')})" if s.shownKeys else "None",
			"shown": shown(s), "final": name(s.final), "settledBy": s.settledBy or "Not settled yet",
			"firstMatched": ("Yes" if s.shownKeys and s.shownKeys[0] == s.final else "No") if s.judged else "",
			"inList": ("Yes" if s.final in s.shownKeys else "No") if s.judged else ""}
			for s in sorted(sugg, key=lambda s: str(s.predicted_on), reverse=True)],
	}


def _r38_tables(f, decided, high, pos):
	"""The other AI parts' records for the R38 detail view (KRCS 30 Nov 2026): risk score, voice notes, Data Assistant
	and Epi Trends alerts. Speech to text has only the model tests (in the chart)."""
	from surveillance.chatbot_log import MATCHED, NOT_GUIDANCE
	tables = [{"key": "risk", "title": "Risk score", "columns": [("event", "Event"), ("disease", "Disease"),
		("subCounty", "Sub-county"), ("score", "Risk score"), ("highRisk", f"High risk ({HIGH_RISK} or more)"),
		("decision", "Officer's decision"), ("against", "Went against the risk level"), ("decided", "Decided on")],
		"rows": [{"event": e.name, "disease": e.disease_name or "", "subCounty": e.sub_county or "", "score": cint(e.risk_score),
			"highRisk": "Yes" if high(e) else "No", "decision": e.decision, "against": "Yes" if high(e) != pos(e) else "No",
			"decided": _dt(e.decided_on)}
			for e in sorted(decided, key=lambda e: str(e.decided_on), reverse=True)]}]

	voice = _voice_reviews(f)
	tables.append({"key": "voice", "title": "Voice notes", "columns": [("report", "Report"), ("reviewed", "Checked on"),
		("offered", "Details picked from the voice note"), ("accepted", "Accepted by the officer")],
		"rows": [{"report": v.case_report, "reviewed": _dt(v.get("reviewed_on")), "offered": cint(v.offered),
			"accepted": min(cint(v.accepted), cint(v.offered))} for v in sorted(voice, key=lambda v: str(v.get("reviewed_on")), reverse=True)]})

	chat = []
	if frappe.db.table_exists("Chatbot Query Log"):
		chat = frappe.get_all("Chatbot Query Log", filters={"level": "Conversation", "creation": ["between", [f.start, f.end]]},
			fields=["creation", "query_text", "outcome", "access_decision", "feedback_helpful"], order_by="creation desc",
			limit_page_length=0)

	def answered(r):
		if r.outcome in NOT_GUIDANCE or r.access_decision == "DENY":
			return "Not counted (not a guidance question)"
		return "Yes" if r.outcome in MATCHED else "No, sent to a person"
	tables.append({"key": "assistant", "title": "Data Assistant", "columns": [("asked", "Asked on"), ("question", "Question"),
		("answered", "Answered from KRCS documents"), ("helpful", "Rated helpful")],
		"rows": [{"asked": _dt(r.creation), "question": (r.query_text or "")[:300], "answered": answered(r),
			"helpful": r.feedback_helpful or "Not rated"} for r in chat]})

	alerts = []
	_epi_alert_reviews(f, alerts)
	tables.append({"key": "alerts", "title": "Epi Trends alerts", "columns": [("alert", "Alert"), ("disease", "Disease"),
		("subCounty", "Sub-county"), ("week", "Week of"), ("decided", "Decided on"), ("result", "Result"), ("how", "How it was decided")],
		"rows": sorted(alerts, key=lambda r: r["decided"], reverse=True)})
	return tables


# ---------- R39 Operational KPI ----------

# event actions that mean an officer is working on it (events.ACTION_LABEL, plus disease changes and notes)
OFFICER_ACTIONS = {"Verification started", "Field investigation started", "Confirmed", "Escalated to county / MoH", "Discarded",
	"Closed", "Closed: no event found", "Disease changed", "Note"}
NOT_FOR_REVIEW = {"Not for review", "Recorded"}


def _picked_up(reports):
	"""Hours from each report arriving to an officer first acting on it: the first officer action on the event the
	report is in (0 if officers were already working on that event), or the report's own review. None if not yet."""
	names = [r.name for r in reports]
	if not names:
		return {}
	ev_of = {s.ref: s.event for s in frappe.get_all("Surveillance Signal", filters={"source": "Field", "ref": ["in", names]},
		fields=["ref", "event"], limit_page_length=0) if s.event}
	first = {}
	if ev_of:
		for a in frappe.get_all("Surveillance Event Action", filters={"parenttype": "Surveillance Event",
				"parent": ["in", list(set(ev_of.values()))], "action": ["in", list(OFFICER_ACTIONS)]},
				fields=["parent", "at"], order_by="at asc", limit_page_length=0):
			first.setdefault(a.parent, a.at)
	out = {}
	for r in reports:
		at = first.get(ev_of.get(r.name)) or r.reviewed_on
		out[r.name] = max((get_datetime(at) - get_datetime(r.creation)).total_seconds() / 3600, 0) if at else None
	return out


def _r39(f):
	from surveillance import analytics
	subs_map = _subs()
	scope = _scope_subs(f)
	cr = {"creation": ["between", [f.start, f.end]]}
	if f.region and not f.sub_county:
		cr["region"] = f.region
	if f.channel:
		cr["channel"] = f.channel
	reports = [r for r in frappe.get_all("Case Report", filters=cr, limit_page_length=0,
		fields=["name", "creation", "sub_county", "reported_by", "owner", "reviewed_on", "status"])
		if _sub_of(r.sub_county, subs_map).lower() in scope]
	hours = _picked_up([r for r in reports if r.status not in NOT_FOR_REVIEW])
	events = _events(f)
	acts = analytics._actions(events)
	tf = {"due_date": ["between", [f.from_d, f.to_d]]}
	if f.region and not f.sub_county:
		tf["region"] = f.region
	tasks = [t for t in frappe.get_all("Event Task", filters=tf, fields=["sub_county", "status", "due_date", "completed_on"],
		limit_page_length=0) if (t.sub_county or "").strip().lower() in scope]
	comp = analytics._completeness(_period_weeks(f), scope)
	comp_by = defaultdict(list)
	for c in comp.get("facilities") or []:
		comp_by[(c["subCounty"] or "").strip().lower()].append(c)

	def kpis(rs, evs, ts, facilities):
		need = [r for r in rs if r.name in hours]
		got = [hours[r.name] for r in need if hours[r.name] is not None]
		t = analytics.timing_summary(evs, acts)   # waiting past the target counts as late (KRCS 30 Nov 2026)
		started, in_t = [None] * t["started"], t["onTime"]
		on_time = sum(1 for t in ts if t.status == "Done" and t.completed_on and getdate(t.completed_on) <= getdate(t.due_date))
		weeks = sum(c["weeks"] for c in facilities)
		return {"reports": len(rs), "reporters": len({r.reported_by or r.owner for r in rs}), "needReview": len(need),
			"picked48": _pct(sum(1 for h in got if h <= 48), len(need)), "pickedN": sum(1 for h in got if h <= 48),
			"medianPicked": round(median(got), 1) if got else None, "events": len(evs), "started": len(started), "inTarget": in_t,
			"verifiedInTarget": _pct(in_t, t["due"]), "verifyDue": t["due"], "tasksDue": len(ts), "tasksOnTimeN": on_time,
			"tasksOnTime": _pct(on_time, len(ts)), "moh505": _pct(sum(c["reported"] for c in facilities), weeks, 0),
			"mohWeeks": weeks, "mohReported": sum(c["reported"] for c in facilities)}

	rows = []
	for sub in sorted(scope):
		label = next((s.sub_county_name for s in subs_map.values() if (s.sub_county_name or "").strip().lower() == sub), sub)
		k = kpis([r for r in reports if _sub_of(r.sub_county, subs_map).lower() == sub],
			[e for e in events if (e.sub_county or "").strip().lower() == sub or sub in (e.area or "").lower()],
			[t for t in tasks if (t.sub_county or "").strip().lower() == sub], comp_by.get(sub, []))
		rows.append({"subCounty": label, **{key: ("" if v is None else v) for key, v in k.items()}})
	k = kpis(reports, events, tasks, comp.get("facilities") or [])
	per_week = Counter(_week(r.creation) for r in reports)
	reporters_week = defaultdict(set)
	for r in reports:
		reporters_week[_week(r.creation)].add(r.reported_by or r.owner)
	show = lambda v, unit="%": "—" if v is None else f"{v}{unit}"   # noqa: E731
	return {
		"cards": [
			_card("reports", "Field reports", k["reports"], f"sent by {k['reporters']} different people"),
			_card("picked48", "Picked up within 48 hours", show(k["picked48"]),
				f"{k['pickedN']} of {k['needReview']} reports for the Review Queue"
				+ (f"; half within {_hours_text(k['medianPicked'])}" if k["medianPicked"] is not None else "")),
			_card("verified", "Verification started on time", show(k["verifiedInTarget"]),
				f"{k['inTarget']} of {k['verifyDue']} events due, counting those still waiting past their target"),
			_card("tasks", "Field tasks done by the due date", show(k["tasksOnTime"]), f"{k['tasksOnTimeN']} of {k['tasksDue']} tasks due in the period"),
			_card("moh505", "MOH 505 reports received", show(k["moh505"]),
				f"{k['mohReported']} of {k['mohWeeks']} weekly facility reports, latest {_period_weeks(f)} weeks uploaded"
				if k["mohWeeks"] else "no MOH 505 files uploaded yet"),
		],
		"charts": [
			_chart("reports_week", "Field reports per week", "bar", [_wlabel(w) for w in f.weeks],
				[{"label": "Reports", "data": [per_week.get(w, 0) for w in f.weeks]}]),
			_chart("reporters_week", "Active reporters per week", "line", [_wlabel(w) for w in f.weeks],
				[{"label": "Reporters", "data": [len(reporters_week.get(w, ())) for w in f.weeks]}], "People who sent at least one report"),
			_chart("by_sub", "Field reports by sub-county", "hbar", [r["subCounty"] for r in rows],
				[{"label": "Reports", "data": [r["reports"] or 0 for r in rows]}]),
		],
		"columns": [("subCounty", "Sub-county"), ("reports", "Field reports"), ("reporters", "Reporters"),
			("needReview", "For the Review Queue"), ("picked48", "% picked up within 48 h"), ("medianPicked", "Median hours to pick up"),
			("events", "Events"), ("started", "Verification started"), ("verifiedInTarget", "% started on time (of events due)"),
			("tasksDue", "Tasks due"), ("tasksOnTime", "% tasks done by due date"), ("moh505", "% MOH 505 weeks reported")],
		"rows": rows,
		"notes": [
			"Picked up: from a report arriving to an officer first acting on its event in the Review Queue (starting "
			"verification, a decision, changing the disease or adding a note). If officers were already working on that event, "
			"it counts as picked up at once. Reports outside the Review Queue (other diseases or areas) are not counted.",
			"Verification started on time: hours from the event being created to \"Start verification\", against the target for "
			"its disease (24, 48 or 72 hours). Events still waiting past their target count as late.",
			"Field tasks done by the due date: tasks due in the period, marked Done on or before their due date.",
			"MOH 505 weeks reported: of all facility-weeks in the period (each active facility, each week), how many the "
			"facility reported, from the uploaded MOH 505 reporting files.",
		],
	}


# ---------- R41 Community Surveillance Performance (KRCS, 14 Dec 2026) ----------

def _r41(f):
	"""The dashboard tab's numbers (community_performance.compute) as a report: the same definitions, per sub-county."""
	from surveillance import community_performance as cp
	d = cp.compute(f)
	aw, tw, ch = d["accuracyWeekly"], d["timelinessWeekly"], d["channels"]
	zr = d.get("zeroReporting") or {}
	extra = []
	if zr.get("weekly", {}).get("labels"):
		extra.append(_chart("reporting_week", "CHPs and CHVs who reported each week (%)", "bar", zr["weekly"]["labels"],
			[{"label": "Reported (case or zero report)", "data": [v or 0 for v in zr["weekly"]["percent"]]}]))
	if zr.get("unitList"):
		top = zr["unitList"][:15]
		extra.append(_chart("units", "Case reports by community health unit", "hbar", [u["unit"] for u in top],
			[{"label": "Case reports", "data": [u["reports"] for u in top]}], "The 15 busiest units; zero reports are on the dashboard"))
	return {
		"cards": [_card(c["key"], c["label"], c["value"], c["note"]) for c in d["cards"]],
		"charts": [
			_chart("signals_week", "Community signals each week: true, false and pending", "bar", aw["labels"],
				[{"label": "True", "data": aw["true"]}, {"label": "False", "data": aw["false"]}, {"label": "Pending", "data": aw["pending"]}]),
			_chart("timely_week", "Events with verification started within 24 hours (%)", "line", tw["labels"],
				[{"label": "Started within 24 hours", "data": [v or 0 for v in tw["percent"]]}], f"Target {tw['target']}%"),
			_chart("channels", "Community signals by channel", "hbar", ch["labels"], [{"label": "Signals", "data": ch["data"]}]),
		] + extra,
		"columns": [("area", "Sub-county"), ("signals", "Community signals"), ("true", "True"), ("false", "False"),
			("pending", "Pending"), ("accuracy", "Accuracy %")],
		"rows": [{**a, "accuracy": "" if a["accuracy"] is None else a["accuracy"]} for a in d["byArea"]],
		"notes": [f"{x['label']}: {x['value']}. {x['note']}" for x in d.get("details", [])]
			+ ([f"Not reported this week ({zr['weekLabel']}): {len(zr['silent'])} CHPs and CHVs"] if zr else []),
	}


# ---------- R40 Integration Health ----------

INTEGRATIONS = [
	# key, name, error titles (LIKE), job (Scheduled Job Type contains), how often new data should arrive (hours)
	("cbs", "CBS", ["CBS %"], "cbs_feed", 24),
	("moh505", "MOH 505 (KHIS files)", [], None, None),   # judged by the newest week loaded (MOH505_LATE_DAYS)
	("whatsapp", "WhatsApp reporting", ["WhatsApp %"], None, None),
	("push", "Phone notifications", ["Expo push%"], "push.check_receipts", None),
	("ai_model", "AI disease model", ["AI classifier unreachable%"], None, None),
	("speech", "Speech to text", ["Voice note transcription failed%"], "transcription", None),
	("weather", "Weather data", ["Weather import failed%"], "import_weather", 48),
]
INTEGRATION_STATUS_TEXT = {"OK": "Working", "Warning": "Needs a look", "Down": "Down", "Not set up": "Not set up yet"}
RECENT_HOURS = 24        # errors in the last day make an integration "Needs a look"; older ones are only listed
MOH505_LATE_DAYS = 14    # the newest MOH 505 week loaded should be at most two weeks old


def _errors(titles, f):
	if not titles:
		return []
	out = []
	for t in titles:
		out += frappe.get_all("Error Log", filters={"method": ["like", t], "creation": ["between", [f.start, f.end]]},
			fields=["name", "method", "creation", "error"], limit_page_length=0)
	return out


def _jobs(match, f):
	if not match:
		return []
	return frappe.get_all("Scheduled Job Log", filters={"scheduled_job_type": ["like", f"%{match}%"],
		"creation": ["between", [f.start, f.end]]}, fields=["status", "creation"], limit_page_length=0)


def _r40(f):
	"""Status: OK; Needs a look (errors or failures in the last 24 hours, or no new data for longer than expected);
	Down (both); Not set up (never any data). Errors earlier in the period are counted and named in the notes only."""
	from surveillance.hq_dashboard import _latest
	now = now_datetime()
	recent = now - timedelta(hours=RECENT_HOURS)
	rows, all_errors, error_rows = [], [], []
	for key, name, titles, job, every in INTEGRATIONS:
		errs = _errors(titles, f)
		all_errors += [(name, e.creation) for e in errs]
		error_rows += [{"when": _dt(e.creation), "integration": name, "error": e.method or "",
			"meaning": _plain_error(_last_line(e.error), e.method), "exact": _last_line(e.error),
			"log": e.name} for e in errs]
		runs = _jobs(job, f)
		failed = [r.creation for r in runs if r.status == "Failed"]
		notes, late = [], False
		if key == "cbs":
			# a sync that worked but brought nothing new still counts (KRCS 18 Nov 2026): cbs_feed records each good sync
			last = max(filter(None, [frappe.db.get_global("cbs_last_sync_ok"),
				_latest("Surveillance Signal", "creation", {"source": "CBS"}),
				_latest("Weekly Count", "modified", {"source": "CBS"})]), default=None, key=get_datetime)
		elif key == "moh505":
			last = _latest("IDSR Facility Week", "modified")
			week = _latest("IDSR Facility Week", "week_start")
			if week:
				ws = getdate(week)
				ago = (getdate(nowdate()) - ws).days // 7
				late = (getdate(nowdate()) - ws).days > MOH505_LATE_DAYS
				span = f"{_wlabel(ws)} ({ws.strftime('%-d %b')} to {add_days(ws, 6).strftime('%-d %b %Y')})"
				notes.append(f"Late: the newest week loaded is {span}, {ago} week{'' if ago == 1 else 's'} ago; a file is expected every week"
					if late else f"Up to date: the newest week loaded is {span}")
			else:
				notes.append("No MOH 505 week has been loaded yet")
			ups = frappe.get_all("IDSR Upload", filters={"creation": ["between", [f.start, f.end]]}, fields=["status", "creation"])
			st = Counter(u.status for u in ups)
			failed += [u.creation for u in ups if u.status == "Failed"]
			if ups:
				parts = [f"{st[s]} {label}" for s, label in [("Ingested", "loaded"), ("Ready", "uploaded but not loaded yet"),
					("Failed", "failed"), ("Discarded", "discarded (not loaded)")] if st.get(s)]
				notes.append(f"{len(ups)} file{'' if len(ups) == 1 else 's'} uploaded in this period: " + ", ".join(parts))
			else:
				notes.append("No files uploaded in this period")
		elif key == "whatsapp":
			last = _latest("Case Report", "creation", {"channel": "WhatsApp"})
		elif key == "push":
			last = _latest("Push Message", "creation")
			msgs = frappe.get_all("Push Message", filters={"creation": ["between", [f.start, f.end]]}, fields=["status", "creation"])
			st = Counter(m.status for m in msgs)
			failed += [m.creation for m in msgs if m.status == "Error"]
			notes.append(f"{len(msgs)} sent, {st.get('Delivered', 0)} delivered, {st.get('Error', 0)} failed" if msgs else "nothing sent in the period")
		elif key == "ai_model":
			last = _latest("AI Prediction", "predicted_on")
			if not (frappe.conf.get("ai_classifier_url") and frappe.conf.get("ai_classifier_token")):
				notes.append("not connected on this site")
		elif key == "speech":
			att = frappe.get_all("Case Report Attachment", filters={"attachment_type": "Voice Note",
				"creation": ["between", [f.start, f.end]]}, fields=["transcript_status", "creation"])
			st = Counter(a.transcript_status for a in att)
			last = _latest("Case Report Attachment", "transcribed_on")
			failed += [a.creation for a in att if a.transcript_status == "Failed"]
			notes.append(f"{st.get('Done', 0)} voice notes transcribed, {st.get('Failed', 0)} failed, {st.get('Queued', 0)} waiting")
		else:
			last = _latest("Weather Snapshot", "creation")
		if every and last and (now - get_datetime(last)).total_seconds() > every * 3600:
			late = True
			notes.append(f"No new data for over {every} hours")
		# a problem counts only if it came in the last 24 hours AND after the last good data: an error followed by a
		# good sync is over (KRCS 18 Nov 2026)
		since = max(recent, get_datetime(last)) if last else recent
		recent_problems = sum(1 for e in errs if get_datetime(e.creation) > since) + sum(1 for c in failed if get_datetime(c) > since)
		if errs:   # short: the exact errors are in the Errors table (KRCS 30 Nov 2026)
			latest_err = max(get_datetime(e.creation) for e in errs)
			n = len(errs)
			when = latest_err.strftime("%-d %b, %H:%M")
			if recent_problems:
				notes.append(f"{n} error{'' if n == 1 else 's'}, the last on {when}, and no good data since")
			else:
				notes.append(f"Working again after {n} error{'' if n == 1 else 's'} (the last on {when})")
		if not last and not errs and not failed:
			status = "Not set up"
		elif (late and recent_problems) or (not last and recent_problems):
			status = "Down"
		elif late or recent_problems:
			status = "Warning"
		else:
			status = "OK"
		rows.append({"integration": name, "status": status, "statusText": INTEGRATION_STATUS_TEXT[status],
			"lastData": _dt(last) or "never", "errors": len(errs),
			"lastError": _dt(max((e.creation for e in errs), default=None)), "failed": len(failed), "note": ". ".join(n[:1].upper() + n[1:] for n in notes)})
	per_day = Counter(getdate(c) for _n, c in all_errors)
	days = [add_days(f.from_d, i) for i in range((f.to_d - f.from_d).days + 1)]
	ok = sum(1 for r in rows if r["status"] == "OK")
	return {
		"cards": [
			_card("ok", "Working normally", f"{ok} of {len(rows)}", "integrations"),
			_card("warning", "Need a look", sum(1 for r in rows if r["status"] == "Warning"), "errors in the last 24 hours, or data is late"),
			_card("down", "Down", sum(1 for r in rows if r["status"] == "Down"), "errors and data is late"),
			_card("errors", "Errors logged", len(all_errors), "in the whole period"),
		],
		"charts": [
			_chart("by_integration", "Errors and failed items by integration", "hbar", [r["integration"] for r in rows],
				[{"label": "Errors", "data": [r["errors"] for r in rows]}, {"label": "Failed items", "data": [r["failed"] for r in rows]}]),
			_chart("per_day", "Integration errors per day", "bar", [d.strftime("%-d %b") for d in days],
				[{"label": "Errors", "data": [per_day.get(d, 0) for d in days]}]),
		],
		"columns": [("integration", "Integration"), ("statusText", "Status"), ("lastData", "Last data received"),
			("errors", "Errors in the period"), ("lastError", "Last error"), ("failed", "Failed items"), ("note", "Notes")],
		"rows": rows,
		"tableTitle": "Integrations",
		# each integration error with the exact error (KRCS 30 Nov 2026)
		"tables": [{"key": "errors", "title": "Errors", "columns": [("when", "When"), ("integration", "Integration"),
			("error", "What failed"), ("meaning", "What it means"), ("exact", "Exact error"), ("log", "Error Log entry")],
			"rows": sorted(error_rows, key=lambda r: r["when"], reverse=True)[:500]}],
		"notes": [
			"OK: data is arriving and there were no errors in the last 24 hours. Needs a look: errors or failed items in the "
			"last 24 hours, or no new data for longer than expected (CBS 24 hours, weather 48 hours, MOH 505: newest week "
			"loaded more than 2 weeks old). Down: both. Older errors are counted and named but do not change the status.",
			"Errors come from the system's Error Log (for example \"CBS hourly sync failed\"); failed items are files, "
			"messages or voice notes that did not go through.",
		],
	}


# ---------- R40b System Health ----------

def _r40b(f):
	days = [add_days(f.from_d, i) for i in range((f.to_d - f.from_d).days + 1)]
	between = ["between", [f.start, f.end]]
	errors = frappe.get_all("Error Log", filters={"creation": between}, fields=["name", "creation", "method", "error"],
		order_by="creation desc", limit_page_length=0)
	jobs = frappe.get_all("Scheduled Job Log", filters={"creation": between, "status": "Failed"},
		fields=["creation", "scheduled_job_type"], limit_page_length=0)
	logins = frappe.get_all("Activity Log", filters={"operation": "Login", "creation": between},
		fields=["creation", "status", "user"], limit_page_length=0)
	sync = frappe.get_all("Mobile Sync Stats", filters={"day": ["between", [f.from_d, f.to_d]]},
		fields=["day", "user", "queued", "failed", "max_queue_age_minutes"], limit_page_length=0) \
		if frappe.db.table_exists("Mobile Sync Stats") else []
	try:
		from frappe.utils.scheduler import is_scheduler_disabled
		scheduler = "Off" if is_scheduler_disabled() else "On"
	except Exception:
		scheduler = "—"
	err_day = Counter(getdate(e.creation) for e in errors)
	groups = {}   # the exact error -> how often, where, first and last seen (KRCS 30 Nov 2026)
	for e in errors:
		exact = _last_line(e.error) or (e.method or "Unknown error")
		g = groups.setdefault(exact, {"error": exact, "where": Counter(), "times": 0, "first": e.creation, "last": e.creation, "log": e.name})
		g["times"] += 1
		g["where"][e.method or "Unknown"] += 1
		if get_datetime(e.creation) < get_datetime(g["first"]):
			g["first"] = e.creation
		if get_datetime(e.creation) > get_datetime(g["last"]):
			g["last"], g["log"] = e.creation, e.name
	grouped = sorted(groups.values(), key=lambda g: (-g["times"], str(g["last"])))
	job_day = Counter(getdate(j.creation) for j in jobs)
	ok_day = Counter(getdate(x.creation) for x in logins if x.status == "Success")
	bad_day = Counter(getdate(x.creation) for x in logins if x.status != "Success")
	users_day = defaultdict(set)
	for x in logins:
		if x.status == "Success":
			users_day[getdate(x.creation)].add(x.user)
	sync_day = defaultdict(lambda: [0, 0, 0])
	for s in sync:
		d = sync_day[getdate(s.day)]
		d[0] += cint(s.queued)
		d[1] += cint(s.failed)
		d[2] = max(d[2], cint(s.max_queue_age_minutes))
	last_sync = max((getdate(s.day) for s in sync), default=None)
	waiting_now = sum(1 for s in sync if last_sync and getdate(s.day) == last_sync and cint(s.queued))
	labels = [d.strftime("%-d %b") for d in days]
	return {
		"cards": [
			_card("errors", "Errors", len(errors), f"{len(groups)} different error{'' if len(groups) == 1 else 's'}"),
			_card("jobs", "Background jobs failed", len(jobs), f"scheduler is {scheduler.lower()}" if scheduler != "—" else ""),
			_card("users", "People who signed in", len({x.user for x in logins if x.status == "Success"})),
			_card("failed_logins", "Failed sign-ins", sum(bad_day.values())),
			_card("phones", "Phones with reports waiting", waiting_now, f"on {last_sync.strftime('%-d %b')}" if last_sync else "no phone sync data yet"),
		],
		"charts": [
			_chart("errors_day", "Errors and failed jobs per day", "bar", labels,
				[{"label": "Errors", "data": [err_day.get(d, 0) for d in days]},
				 {"label": "Failed jobs", "data": [job_day.get(d, 0) for d in days]}]),
			_chart("logins_day", "Sign-ins per day", "line", labels,
				[{"label": "Signed in", "data": [ok_day.get(d, 0) for d in days]},
				 {"label": "Failed", "data": [bad_day.get(d, 0) for d in days]}]),
			_chart("top_errors", "Most frequent errors", "hbar", [g["error"] for g in grouped[:10]],
				[{"label": "Times", "data": [g["times"] for g in grouped[:10]]}]),
		],
		"columns": [("day", "Day"), ("errors", "Errors"), ("jobsFailed", "Failed jobs"), ("signedIn", "People signed in"),
			("failedLogins", "Failed sign-ins"), ("waiting", "Reports waiting on phones"), ("syncFailed", "Phone sends failed"),
			("longestWait", "Longest wait on a phone (min)")],
		"rows": [{"day": str(d), "errors": err_day.get(d, 0), "jobsFailed": job_day.get(d, 0), "signedIn": len(users_day.get(d, ())),
			"failedLogins": bad_day.get(d, 0), "waiting": sync_day[d][0] if d in sync_day else "",
			"syncFailed": sync_day[d][1] if d in sync_day else "", "longestWait": sync_day[d][2] if d in sync_day else ""}
			for d in reversed(days)],
		"tableTitle": "Day by day",
		# second table: each different error, word for word, how often and where (KRCS 30 Nov 2026)
		"tables": [{"key": "errors", "title": "Errors", "columns": [("meaning", "What it means"), ("error", "Exact error"),
			("where", "Where it happened"), ("times", "Times"), ("first", "First seen"), ("last", "Last seen"), ("log", "Latest Error Log entry")],
			"rows": [{"meaning": _plain_error(g["error"], next(iter(g["where"]), "")), "error": g["error"], "where": "; ".join(f"{k} ({n})" if len(g["where"]) > 1 else k for k, n in g["where"].most_common(3)),
				"times": g["times"], "first": _dt(g["first"]), "last": _dt(g["last"]), "log": g["log"]} for g in grouped[:500]]}],
	}


def _plain_error(exact, where=""):
	"""What an error means, in plain words, for people who are not developers (KRCS 30 Nov 2026). The exact error is
	always shown next to it."""
	import re
	e = exact or ""
	host = re.search(r"host='([^']+)'", e)
	place = host.group(1) if host else ""
	known = {"10.249.99.50": "the AI server", "cbs.redcross.or.ke": "the CBS server", "localhost": "a service on this server"}
	place = known.get(place, place)
	low = e.lower()
	if any(k in low for k in ("connectionerror", "connecttimeout", "read timed out", "max retries exceeded", "timed out",
			"failed to resolve", "connection refused", "name or service not known")):
		if "mail server" in low or "smtp" in low:
			return "Emails could not be sent: the email server did not answer"
		return f"Could not reach {place}" if place else "Could not reach another service"
	if "outgoingemailerror" in low or "outgoing mail" in low or "email account" in low:
		return "Emails could not be sent: the email account is not set up"
	if "permissionerror" in low or "not permitted" in low or "do not have permission" in low:
		return "Someone tried to open something their role does not allow"
	if "operationalerror" in low or "deadlock" in low or "lock wait timeout" in low:
		return "The database was busy or could not be reached"
	if "doesnotexisterror" in low or "not found" in low:
		return "Something the system looked for no longer exists"
	if "validationerror" in low:
		return "The system refused some data that was not valid"
	if any(k in low for k in ("typeerror", "attributeerror", "keyerror", "nameerror", "indexerror", "valueerror")):
		fn = re.search(r"(\w+)\(\)", e)
		part = fn.group(1) if fn else (where.rsplit(".", 1)[-1] if where and "." in where else "")
		return f"A bug in the system{f' ({part})' if part else ''}: a developer needs to fix it"
	return "An unexpected error"


def _last_line(trace):
	"""The useful last line of a traceback, e.g. "TypeError: ... is not subscriptable"."""
	lines = [x.strip() for x in (trace or "").strip().splitlines() if x.strip()]
	return (lines[-1] if lines else "")[:300]


# What each report shows (KRCS 17 Nov 2026: lighter reports). The builders work out more; these are kept.
SIMPLE = {
	"R34": {"cards": ["signals", "people", "grouped", "unmatched"], "charts": ["weeks", "diseases", "subcounties", "channels"],
		"cols": ["id", "date", "channel", "disease", "subCounty", "status", "people"]},
	"R35": {"cards": ["events", "high_risk", "in_target", "median"], "charts": ["risk", "median_week", "status"],
		"cols": ["id", "disease", "subCounty", "riskLevel", "status", "created", "hours", "target", "inTarget"]},
	"R36": {"cards": ["events", "decided", "closed", "overdue"], "charts": ["decisions", "tasks"], "cols": None},
	"R37": {"cards": ["issues", "location", "late", "completeness"], "charts": ["kinds", "facilities"], "cols": None},
	"R38": {"cards": ["top_suggestion", "priority_caught", "voice", "wer", "answer_rate", "alerts_real"], "charts": ["speech", "came_from"],
		"cols": ["report", "date", "subCounty", "first", "final", "settledBy", "firstMatched", "inList"]},
	"R39": {"cards": ["reports", "picked48", "verified", "tasks"], "charts": ["reports_week", "by_sub"], "cols": None},
	"R40": {"cards": ["ok", "warning", "down", "errors"], "charts": ["by_integration", "per_day"],
		"cols": ["integration", "statusText", "lastData", "errors", "note"]},
	"R40b": {"cards": ["errors", "jobs", "failed_logins", "phones"], "charts": ["errors_day", "logins_day"], "cols": None},
	"R41": {"cards": ["signals", "wa_community", "true", "false", "accuracy", "verified24", "confirm", "investigation"],
		"charts": ["signals_week", "timely_week", "channels"], "cols": None},
}


def _top(chart):
	"""(label, value) of the biggest bar in a one-series chart, or None."""
	if not chart or not chart["series"]:
		return None
	pairs = [(label, v) for label, v in zip(chart["labels"], chart["series"][0]["data"]) if v]
	return max(pairs, key=lambda x: x[1]) if pairs else None


def _hours_text(h):
	"""0.4 -> '24 min', 5.2 -> '5.2 h', 50 -> '2.1 days'."""
	if h is None:
		return "—"
	if h < 1:
		return f"{round(h * 60)} min"
	if h < 48:
		return f"{round(h, 1):g} h"
	return f"{round(h / 24, 1):g} days"


def _span(days):
	"""0.1 -> '2 hours', 2.5 -> '2.5 days'."""
	try:
		d = float(days)
	except (TypeError, ValueError):
		return f"{days} days"
	if d < 1:
		h = max(1, round(d * 24))
		return f"{h} hour{'' if h == 1 else 's'}"
	return f"{d:g} day{'' if d == 1 else 's'}"


def _in_short(report, out, rows):
	"""A few plain sentences for the top of the summary, written from the report's own numbers. The first is the
	headline; the rest add only what the figures table does not already show (KRCS 30 Nov 2026)."""
	c = {x["key"]: x for x in out.get("cards", [])}
	ch = {x["key"]: x for x in out.get("charts", []) + out.get("extraCharts", [])}
	v = lambda k: c[k]["value"] if k in c else None   # noqa: E731
	s = []
	if report == "R34":
		s.append(f"{v('signals')} signals came in, with {v('people')} people affected.")
		for key, text in [("diseases", "Most reported disease: {} ({})."), ("subcounties", "Most signals came from {} ({})."),
				("channels", "Most signals came through {} ({})."), ("weeks", "Busiest week: {} ({} signals).")]:
			top = _top(ch.get(key))
			if top:
				s.append(text.format(*top))
	elif report == "R35":
		s.append(f"{v('events')} events were created.")
		waiting = sum(1 for r in rows if str(r.get("hours", "")).startswith("Not started"))
		if waiting:
			s.append(f"{waiting} events have not started verification yet.")
	elif report == "R36":
		s.append(f"{v('decided')} of {v('events')} events have a decision ({c['decided']['note']}).")
		if c.get("days", {}).get("value") not in (None, "—"):
			s.append(f"Half of the closed events were closed within {_span(c['days']['value'])}.")
		if v("tasks"):
			s.append(f"{v('tasks')} field tasks were assigned and {c['tasks']['note']}.")
	elif report == "R37":
		s.append(f"{v('issues')} data issues were found in {v('checked')} field reports and the CBS signals.")
		top = _top(ch.get("kinds"))
		if top:
			s.append(f"The most common issue: {top[0].lower()} ({top[1]}).")
		low = ch.get("facilities")
		if low and low["labels"]:
			s.append(f"Lowest: {low['labels'][0]} ({low['series'][0]['data'][0]}% of weeks).")
	elif report == "R38":
		def _lc(t):   # lower-case the first word only, so KRCS, Epi Trends and the like keep their capitals
			words = t.split(" ", 1)
			return (words[0].lower() if not words[0].isupper() else words[0]) + (" " + words[1] if len(words) > 1 else "")
		ms = out.get("measures", [])
		with_target = [m for m in ms if m.get("target") is not None and m["value"] is not None]
		if with_target:   # against the baselines in the system design (KRCS 27 Nov 2026)
			met = sum(1 for m in with_target if m.get("status") == "Meets target")
			s.append(f"{met} of {len(with_target)} measures with data meet their target.")
		for m in ms:
			if m["value"] is not None:
				s.append(f"{m['part']}: {_lc(m['measure'])} {m['value']}{m['unit']} ({m['based']})"
					+ (f", target {m['targetText']}." if m.get("targetText") else "."))
		missing = [f"{m['part']} ({_lc(m['measure'])})" for m in ms if m["value"] is None and m.get("status") != "Not in use yet"]
		if missing:
			s.append("No data yet for " + "; ".join(missing) + ".")
		later = [m["part"] for m in ms if m.get("status") == "Not in use yet"]
		if later:
			s.append("Not in use yet: " + ", ".join(later) + ".")
	elif report == "R41":
		s.append(f"{v('signals')} community signals came in; {v('true')} were true and {v('false')} false (accuracy {v('accuracy')}).")
		if v("wa_community"):
			s.append(f"{v('wa_community')} were WhatsApp reports from community members.")
		s.append(f"Verification started within 24 hours for {v('verified24')} of events (target 80%).")
	elif report == "R39":
		s.append(f"{v('reports')} field reports were sent ({c['reports']['note']}).")
		top = _top(ch.get("by_sub"))
		if top:
			s.append(f"Most reports came from {top[0]} ({top[1]}).")
	elif report == "R40":
		bad = [r for r in rows if r["status"] in ("Warning", "Down")]
		ok = sum(1 for r in rows if r["status"] == "OK")
		if not bad:
			s.append("All integrations are working normally.")
		else:
			down = sum(1 for r in bad if r["status"] == "Down")
			s.append(f"{ok} of {len(rows)} integrations are working normally; " + ", ".join(x for x in (
				f"{len(bad) - down} need{'s' if len(bad) - down == 1 else ''} a look" if len(bad) - down else "",
				f"{down} {'is' if down == 1 else 'are'} down" if down else "") if x) + ".")
		for r in bad:
			s.append(f"{r['integration']}: {'down' if r['status'] == 'Down' else 'needs a look'}" + (f" ({r['note']})." if r["note"] else "."))
		unset = [r["integration"] for r in rows if r["status"] == "Not set up"]
		if unset:
			s.append("Not set up yet: " + ", ".join(unset) + ".")
	elif report == "R40b":
		s.append(f"{v('errors')} errors and {v('jobs')} failed background jobs in the period.")
		top = _top(ch.get("top_errors"))
		if top:
			s.append(f"Most frequent error: {_plain_error(top[0]).lower()} ({top[1]} times).")

	return [x for x in s if x]


def _highlights(report, out, rows):
	"""Short facts for the grey highlight cards under the figures (KRCS 30 Nov 2026): [{key, label, value, icon}]."""
	c = {x["key"]: x for x in out.get("cards", [])}
	ch = {x["key"]: x for x in out.get("charts", []) + out.get("extraCharts", [])}
	h = []

	def top(key, label, icon, unit=""):
		t = _top(ch.get(key))
		if t:
			h.append({"key": key, "label": label, "value": f"{t[0]} · {t[1]}{unit}", "icon": icon})
	if report == "R34":
		top("diseases", "Most reported disease", "disease")
		top("subcounties", "Most signals from", "place")
		top("channels", "Most used channel", "channel")
		top("weeks", "Busiest week", "week", " signals")
	elif report == "R35":
		waiting = [r for r in rows if str(r.get("hours", "")).startswith("Not started")]
		late = sum(1 for r in waiting if r.get("inTarget") == "No, still waiting")
		h.append({"key": "waiting", "label": "Verification not started yet", "value": f"{len(waiting)} event{'' if len(waiting) == 1 else 's'}",
			"sub": f"{late} past their target" if late else "none past their target yet", "icon": "wait"})
		top("risk", "Most common risk level", "risk")
	elif report == "R36":
		if c.get("days", {}).get("value") not in (None, "—"):
			h.append({"key": "days", "label": "Half of the closed events closed within", "value": _span(c["days"]["value"]), "icon": "wait"})
		if c.get("tasks", {}).get("value"):
			h.append({"key": "tasks", "label": "Field tasks", "value": f"{c['tasks']['value']} assigned, {c['tasks']['note']}", "icon": "task"})
	elif report == "R37":
		top("kinds", "Most common issue", "issue")
		low = ch.get("facilities")
		if low and low["labels"]:
			h.append({"key": "lowest", "label": "Lowest MOH 505 reporting", "value": f"{low['labels'][0]} · {low['series'][0]['data'][0]}% of weeks", "icon": "place"})
	elif report == "R39":
		top("by_sub", "Most reports from", "place")
	return h


def _simplify(report, out, rows):
	keep = SIMPLE.get(report, {})
	out["inShort"] = _in_short(report, out, rows)
	out["highlights"] = _highlights(report, out, rows)
	if report == "R40":   # a row per integration with its status (KRCS 30 Nov 2026)
		out["integrations"] = [{"name": r["integration"], "status": r["status"], "lastData": r["lastData"],
			"note": r["note"]} for r in rows]
	out.pop("notes", None)   # explanations removed (KRCS 17 Nov 2026); the cards say what each number is
	charts = {x["key"]: x for x in out.get("charts", []) + out.pop("extraCharts", [])}
	cards = {x["key"]: x for x in out.get("cards", [])}
	out["cards"] = [cards[k] for k in keep.get("cards", cards) if k in cards]
	out["charts"] = [charts[k] for k in keep.get("charts", charts) if k in charts]
	return keep.get("cols")


BUILDERS = {"R34": _r34, "R35": _r35, "R36": _r36, "R37": _r37, "R38": _r38, "R39": _r39, "R40": _r40, "R40b": _r40b,
	"R41": lambda f: _r41(f)}


# ---------- API ----------

def _build(report, filters, check=True):
	"""check=False: the Data & AI dashboard tabs, which have their own permission (system_admin.DASHBOARD)."""
	r = _require(report) if check else REPORT_MAP[report]
	f = _filters(filters)
	out = BUILDERS[report](f)
	rows = out.pop("rows")
	only = _simplify(report, out, rows)
	cols = [{"key": k, "label": label} for k, label in out.pop("columns") if not only or k in only]
	# the detail view: the main table, plus any other tables (R36 has Events and Field tasks)
	tables = [{"key": "main", "title": out.pop("tableTitle", "Details"), "columns": cols, "rows": rows}]
	for x in out.pop("tables", []):
		tables.append({"key": x["key"], "title": x["title"], "columns": [{"key": k, "label": label} for k, label in x["columns"]],
			"rows": x["rows"]})
	return r, f, {
		"report": report, "title": r["title"], "description": r["description"], "filters": r["filters"],
		"scope": f.scope, "from": str(f.from_d), "to": str(f.to_d), "filtersText": f.text,
		"period": f"{f.from_d.strftime('%-d %b %Y')} to {f.to_d.strftime('%-d %b %Y')}",
		"generatedAt": str(now_datetime())[:16], "generatedBy": frappe.utils.get_fullname(frappe.session.user),
		"canExport": has_capability(EXPORT),
		"summary": out, "detail": {"columns": cols, "rows": rows, "tables": tables},
	}


def _log(report, action, fmt, filters, scope, rows, text=None):
	try:
		flt_text = (text or json.dumps({k: v for k, v in _parse(filters).items() if v}, sort_keys=True))[:1000]
		if action == "Viewed" and frappe.db.exists(RUN_LOG, {"user": frappe.session.user, "report": report, "action": "Viewed",
				"filters": flt_text, "at": [">=", now_datetime() - timedelta(minutes=SEEN_AGAIN_MINUTES)]}):
			return
		frappe.get_doc({"doctype": RUN_LOG, "report": report, "report_title": REPORT_MAP[report]["title"], "action": action,
			"format": fmt, "filters": flt_text, "scope": scope, "rows": cint(rows), "user": frappe.session.user,
			"at": now_datetime()}).insert(ignore_permissions=True)
	except Exception:
		frappe.log_error(title="Monitoring report log failed")


def _options():
	"""Filter choices in the user's area: regions, sub-counties (pilot), active diseases, channels."""
	from surveillance.events import _scope, _user_region
	from surveillance.hq_dashboard import CHANNEL_LABEL, CHANNELS, _active, _diseases
	area = locked_area()
	mine = area.region if area else _user_region()
	pilot, _d = _scope()
	if area:   # their sub-county or sub-counties (KRCS 19 Nov 2026)
		regions = frappe.get_all("Region", filters={"name": ["in", area.regions or [""]]}, fields=["name", "region_name"], order_by="region_name asc")
		subs = sorted(frappe.get_all("Sub County", filters={"name": ["in", area.ids]}, fields=["sub_county_name", "region"]),
			key=lambda s: area.sub_counties.index(s.sub_county_name) if s.sub_county_name in area.sub_counties else 99)
	else:
		regions = frappe.get_all("Region", filters={"name": mine} if mine else {}, fields=["name", "region_name"], order_by="region_name asc")
		subs = [s for s in frappe.get_all("Sub County", filters={"region": mine} if mine else {},
			fields=["sub_county_name", "region"], order_by="sub_county_name asc") if (s.sub_county_name or "").strip().lower() in pilot]
	active = _active()
	dis = sorted(((k, d.disease_name or k) for k, d in _diseases().items() if k in active),
		key=lambda x: x[1].lower().removeprefix("suspected "))
	return {"lockedRegion": mine if not area or len(area.regions) <= 1 else None,
		"lockedSubCounty": area.sub_county if area and len(area.ids) == 1 else None, "pickSubCounty": bool(area and len(area.ids) > 1),
		"regions": [{"value": r.name, "label": r.region_name or r.name} for r in regions],
		"subCounties": [{"value": s.sub_county_name, "label": s.sub_county_name, "region": s.region} for s in subs],
		"diseases": [{"value": k, "label": v} for k, v in dis],
		"channels": [{"value": c, "label": CHANNEL_LABEL.get(c, c)} for c in CHANNELS]}


@frappe.whitelist()
def list_reports():
	_require()
	keys = _allowed_keys()
	return {"reports": [{k: r[k] for k in ("key", "title", "description", "filters")} for r in REPORTS if r["key"] in keys],
		"canExport": has_capability(EXPORT), "options": _options()}


@frappe.whitelist(methods=["POST"])
def get_report(report, filters=None):
	"""R41 / R43: one report, summary and detail. POST so the generation is logged (R46)."""
	_r, f, out = _build(report, filters)
	_log(report, "Viewed", "Screen", filters, f.scope, len(out["detail"]["rows"]), f.text)
	return out


@frappe.whitelist(methods=["POST"])
def export_report(report, format="xlsx", filters=None, table=None):
	"""R44: the report as Excel (a summary sheet and one sheet per detail table) or CSV (one detail table: table, else
	the main one). Needs Export Monitoring Reports."""
	require_capability(EXPORT)
	if format not in ("xlsx", "csv"):
		frappe.throw("Unknown format.")
	_r, f, out = _build(report, filters)
	tbl = next((x for x in out["detail"]["tables"] if x["key"] == table), out["detail"]["tables"][0])
	cols, rows = tbl["columns"], tbl["rows"]
	name = f"{out['title'].replace(' ', '_')}_{f.from_d}_{f.to_d}"
	if tbl["key"] != "main":
		name += f"_{tbl['title'].replace(' ', '_')}"
	if format == "csv":
		import csv
		buf = io.StringIO()
		w = csv.writer(buf)
		w.writerow([out["title"]])
		w.writerow([f"Filters: {f.text}"])
		w.writerow([f"Exported {str(now_datetime())[:16]} by {frappe.utils.get_fullname(frappe.session.user)}"])
		w.writerow([])
		w.writerow([c["label"] for c in cols])
		for r in rows:
			w.writerow([r.get(c["key"], "") for c in cols])
		content, name = buf.getvalue().encode("utf-8-sig"), f"{name}.csv"
	else:
		content, name = _xlsx(out), f"{name}.xlsx"
	_log(report, "Exported", "Excel" if format == "xlsx" else "CSV", filters, f.scope, len(rows), f.text)
	frappe.response["filename"] = name
	frappe.response["filecontent"] = content
	frappe.response["type"] = "binary"


def _xlsx(out):
	from openpyxl import Workbook
	from openpyxl.styles import Font, PatternFill
	wb = Workbook()
	ws = wb.active
	ws.title = "Summary"
	bold, white = Font(bold=True), Font(bold=True, color="FFFFFF")
	red = PatternFill("solid", fgColor="EE2435")
	ws.append([out['title']])
	ws["A1"].font = Font(bold=True, size=14)
	for label, value in [("Filters", out.get("filtersText") or ""), ("Area", out["scope"]), ("Period", out["period"]),
			("Exported", f"{out['generatedAt']} by {out['generatedBy']}")]:
		ws.append([label, value])
	if out["summary"].get("inShort"):
		ws.append([])
		ws.append(["Key points"])
		ws.cell(ws.max_row, 1).font = bold
		for line in out["summary"]["inShort"]:
			ws.append([line])
	ws.append([])
	ws.append(["Measure", "Value", "Note"])
	for c in ws[ws.max_row]:
		c.font, c.fill = white, red
	for c in out["summary"].get("cards", []):
		ws.append([c["label"], c["value"], c.get("note") or ""])
	for ch in out["summary"].get("charts", []):
		ws.append([])
		ws.append([ch["title"]])
		ws.cell(ws.max_row, 1).font = bold
		ws.append(["", *[s["label"] for s in ch["series"]]])
		for i, label in enumerate(ch["labels"]):
			ws.append([label, *[s["data"][i] for s in ch["series"]]])
	ws.column_dimensions["A"].width = 48
	ws.column_dimensions["B"].width = 18
	ws.column_dimensions["C"].width = 40
	for note in out["summary"].get("notes") or []:
		if note is out["summary"]["notes"][0]:
			ws.append([])
			ws.append(["How these are worked out"])
			ws.cell(ws.max_row, 1).font = bold
		ws.append([note])
	for tbl in out["detail"]["tables"]:
		dw = wb.create_sheet(("Detail" if tbl["key"] == "main" and len(out["detail"]["tables"]) == 1 else tbl["title"])[:31])
		cols = tbl["columns"]
		dw.append([c["label"] for c in cols])
		for c in dw[1]:
			c.font, c.fill = white, red
		for r in tbl["rows"]:
			dw.append([r.get(c["key"], "") for c in cols])
		for i, _c in enumerate(cols):
			dw.column_dimensions[dw.cell(1, i + 1).column_letter].width = 20
	buf = io.BytesIO()
	wb.save(buf)
	return buf.getvalue()


@frappe.whitelist(methods=["POST"])
def log_export(report, format, filters=None, rows=0):
	"""R46: PDF and JPEG are made in the browser; this records them. Needs Export Monitoring Reports."""
	require_capability(EXPORT)
	_require(report)
	if format not in ("PDF", "JPEG"):
		frappe.throw("Unknown format.")
	f = _filters(filters)
	_log(report, "Exported", format, filters, f.scope, rows, f.text)
	return {"ok": True}


# ---------- AI logging (called from ai_classifier and voice_extract; never breaks the caller) ----------

def log_predictions(items):
	"""items: [(report name, case key, case, model answer)] for fresh model answers. Saved in the background."""
	from surveillance.ai_classifier import HIDDEN, MODEL_TO_DISEASE, UNDER_FIVE
	rows = []
	for report, key, case, answer in items:
		tops = [t for t in ((answer or {}).get("top") or []) if t.get("disease") not in HIDDEN]
		if not tops:
			continue

		def mapped(t):
			if t["disease"] == "Diarrhoea (incl. dysentery)" and case.get("age_group") in UNDER_FIVE:
				return "diarrhoea-dehydration-u5"
			return MODEL_TO_DISEASE.get(t["disease"], "")
		rows.append({"kind": "Model", "case_report": report, "case_key": key, "model_version": str((answer or {}).get("model_version") or "")[:140],
			"age_group": case.get("age_group") or "", "top_group": tops[0]["disease"][:140],
			"top_probability": flt(tops[0].get("probability")), "predicted_disease": mapped(tops[0]),
			"top3_diseases": ",".join(m for m in (mapped(t) for t in tops[:3]) if m)})
	if rows:
		frappe.enqueue("surveillance.monitoring.save_predictions", queue="short", rows=rows)


def log_suggestions(report, candidates):
	"""The possible diseases shown to the officer for a report (ai_classifier.get_report_candidates), in order, with
	where each came from. Saved in the background; the same list for the same report is saved once."""
	import hashlib
	keys = [c["key"] for c in candidates if c.get("key")]
	if not keys:
		return
	sources = ["Unlikely" if c.get("unlikely") else (c.get("source") or "") for c in candidates if c.get("key")]
	key = "shown:" + hashlib.sha1(f"{report}|{','.join(keys)}|{','.join(sources)}".encode()).hexdigest()
	first = candidates[0]
	frappe.enqueue("surveillance.monitoring.save_predictions", queue="short", rows=[{
		"kind": SHOWN, "case_report": report, "case_key": key, "model_version": "", "top_group": (first.get("name") or "")[:140],
		"top_probability": flt(first.get("probability")) if first.get("probability") is not None else None,
		"predicted_disease": keys[0], "top3_diseases": ",".join(keys[:3]),
		"suggested": ",".join(keys)[:1000], "suggested_sources": ",".join(sources)[:1000]}])


def save_predictions(rows):
	for r in rows:
		same = {"case_key": r["case_key"]}
		if r.get("model_version"):
			same["model_version"] = r["model_version"]
		if frappe.db.exists("AI Prediction", same):
			continue
		frappe.get_doc({"doctype": "AI Prediction", "predicted_on": now_datetime(), **r}).insert(ignore_permissions=True)
	frappe.db.commit()


def voice_offered(report):
	"""What the voice notes of a report offer the officer now (before anything is added): labels."""
	from surveillance.voice_extract import for_rows
	rows = frappe.get_all("Case Report Attachment", filters={"parent": report, "parenttype": "Case Report",
		"attachment_type": "Voice Note", "transcript_status": "Done"},
		fields=["name", "transcript", "transcript_language", "spoken_language"])
	items = set()
	for p in (for_rows(report, rows) or {}).values():
		if not p or p.get("empty"):
			continue
		rep = p.get("report") or {}
		items |= {s["name"] for s in p.get("symptoms") or [] if not s.get("onReport")}
		if p.get("ageGroup") and p["ageGroup"] != rep.get("ageGroup"):
			items.add(f"age group {p['ageGroup']}")
		if p.get("animal") and p["animal"] != rep.get("animal"):
			items.add(f"animal contact {p['animal'].lower()}")
		if p.get("people") and p["people"] != rep.get("people"):
			items.add(f"people sick {p['people']}")
	return sorted(items)


def log_voice_review(report, offered, accepted):
	try:
		if offered is None:
			return
		frappe.get_doc({"doctype": "Voice Extraction Review", "case_report": report, "reviewed_by": frappe.session.user,
			"reviewed_on": now_datetime(), "offered": max(len(offered), len(accepted)), "accepted": len(accepted),
			"offered_items": ", ".join(offered)[:1000], "accepted_items": ", ".join(accepted)[:1000]}).insert(ignore_permissions=True)
	except Exception:
		frappe.log_error(title="Voice review log failed")


# ---------- model measures from MLflow (the AI server sends them) ----------

@frappe.whitelist(methods=["POST"])
def push_model_metrics(metrics=None, **single):
	"""The AI server sends model measures from MLflow. Needs Send AI Model Measures (give it only to the AI server's user).
	metrics: [{model, metric, value, model_version?, run_id?, dataset?, recorded_on?}] or the same fields on their own.
	A measure with the same model, metric and run is not saved twice."""
	require_capability(PUSH)
	items = frappe.parse_json(metrics) if isinstance(metrics, str) else metrics
	if not items:
		items = [{k: single.get(k) for k in ("model", "metric", "value", "model_version", "run_id", "dataset", "recorded_on")}]
	saved = 0
	for m in items[:200]:
		model, metric = str(m.get("model") or "").strip()[:140], str(m.get("metric") or "").strip().lower()[:140]
		if not model or not metric or m.get("value") is None:
			continue
		run = str(m.get("run_id") or "")[:140]
		if run and frappe.db.exists("AI Model Metric", {"model": model, "metric": metric, "run_id": run}):
			continue
		frappe.get_doc({"doctype": "AI Model Metric", "model": model, "metric": metric, "value": flt(m["value"]),
			"model_version": str(m.get("model_version") or "")[:140], "run_id": run, "dataset": str(m.get("dataset") or "")[:140],
			"recorded_on": get_datetime(m["recorded_on"]) if m.get("recorded_on") else now_datetime(), "source": "MLflow",
			"sent_by": frappe.session.user}).insert(ignore_permissions=True)
		saved += 1
	return {"saved": saved}
