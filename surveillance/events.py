"""Review Queue: individual reports (signals) grouped into events for Surveillance Officers.

Signal = one de-identified report: a CBS report, a field Case Report, or (later) an EMR visit.
         Kept: source, reference (CBS case number / Case Report ID), date, disease, place, people, deaths.
         Never kept: names, phone numbers, free-text notes.
Event  = one report (signal) of a priority disease. Every new report starts its own event, so nothing
         is merged silently. Open events of the same disease in the same sub-county within WINDOW_DAYS
         are shown as "related", and an officer can merge them (merge_events) when they are one outbreak.
An officer works the event through the investigation workflow (investigation.py):
verify (questions), investigate (protocol steps), decide (confirm / discard / escalate), respond and close.

Officers see events for their assigned region only (User.assigned_region); users without a
region see every region.
"""
import re

import frappe
from frappe import _
from frappe.utils import add_days, cint, get_datetime, getdate, now_datetime

from surveillance.capabilities import has_capability, require_capability

VIEW = "view_review_queue"
ACT = "act_on_events"
WINDOW_DAYS = 7            # open events of the same disease + sub-county within this many days are "related"
SIGNAL_DAYS = 30           # CBS reports newer than this are kept as signals
BIG_REPORT = 50            # one report with this many people gets a "confirm the number" warning
UNCLASSIFIED = "unclassified-illness"
NOT_OF_CONCERN = "Not a disease of concern"

# Scope agreed with KRCS (Allan, 14 Oct 2026): pilot sites only, priority diseases only.
# Places (KRCS 30 Nov 2026): the sub-counties that are On in Settings > Alert Thresholds (Sub County "Active"), so
# adding a region or sub-county there brings in its reports and alerts everywhere: the Review Queue, Epi Trends,
# dashboards and reports. The old site config review_queue_sub_counties is no longer used.
# Diseases can still be set in site config:
#   bench --site <site> set-config review_queue_diseases '["measles", "awd-cholera", ...]'
PILOT_SUB_COUNTIES = ["Dadaab", "Fafi", "Turkana West"]   # only used before any Sub County exists (a new site)
QUEUE_DISEASES = [
	# priority diseases with a case definition
	"afp-polio", "vhf", "mpox", "yellow-fever", "meningococcal-meningitis", "awd-cholera", "measles",
	"anthrax", "rift-valley-fever", "covid-sari", "rabies",
	# provisional definitions (Nov 2026): these reports used to arrive as unclassified, so they stay in the queue
	"dysentery", "acute-jaundice",
	# highest priority, no case definition yet
	"bvd",
	# unusual events, and field reports where no case definition matched
	"unusual-illness-people", "unusual-death-people", "unusual-event", "unclassified-illness",
]


def active_sub_counties():
	"""Lower-case names of the sub-counties that are On. Read once per request or background job (a CBS sync checks
	hundreds of reports); areas.py clears it when a switch changes."""
	subs = getattr(frappe.local, "krcs_active_subs", None)
	if subs is None:
		rows = frappe.get_all("Sub County", fields=["sub_county_name", "is_active"], limit_page_length=0)
		if rows:
			subs = {(r.sub_county_name or "").strip().lower() for r in rows if r.is_active and (r.sub_county_name or "").strip()}
		else:
			subs = {x.strip().lower() for x in PILOT_SUB_COUNTIES}
		frappe.local.krcs_active_subs = subs
	return set(subs)


def _scope():
	diseases = frappe.conf.get("review_queue_diseases") or QUEUE_DISEASES
	return active_sub_counties(), set(diseases)


def in_scope(disease, sub_county, source=None):
	"""True if a report belongs in the Review Queue. Field reports with no sub-county are kept
	(they come from our own pilot users) and shown with a 'location missing' warning."""
	subs, diseases = _scope()
	if disease not in diseases:
		return False
	if not sub_county:
		return source == "Field"
	return sub_county.strip().lower() in subs

OPEN = ["New", "Verified", "Investigating", "Confirmed", "Escalated"]   # fewer statuses (KRCS 20 Nov 2026)
CLOSED = ["Closed"]   # why it closed is the outcome: Responded, Not confirmed, Discarded, Referred
LEVELS = ["standard", "high", "critical"]   # same three levels as disease priority and Risk Alerts
PRIORITY_SEVERITY = {"critical": "critical", "high": "high", "standard": "standard"}
SOURCE_ORDER = ["EMR", "Field", "CBS"]

# action -> (allowed from, new status, note required). Gates (answers, steps) are in investigation.check_gate.
ACTIONS = {
	"start": (["New"], "New", False),
	"investigate": (["New", "Verified"], "Investigating", False),
	"confirm": (["Investigating"], "Confirmed", True),
	"escalate": (["New", "Verified", "Investigating", "Confirmed"], "Escalated", True),
	"discard": (["New", "Verified"], "Closed", True),          # only at verification (KRCS, 28 Oct 2026)
	"close": (["Confirmed", "Escalated"], "Closed", True),
	"close_unconfirmed": (["Investigating"], "Closed", True),       # field investigation found no event
	"reopen": (CLOSED, "New", False),
}
# why a closed event ended (KRCS 20 Nov 2026)
OUTCOMES = {"discard": "Discarded", "close": "Responded", "close_unconfirmed": "Not confirmed"}
# Which event step each action belongs to (Roles & Permissions, KRCS 19 Nov 2026): any one of them is enough
ACTION_STEPS = {"start": (2,), "investigate": (3,), "confirm": (5,), "escalate": (3, 4, 5), "discard": (1, 2, 3),
	"close": (6,), "close_unconfirmed": (4, 5), "reopen": (6,)}
STEP_CAPS = {1: "step_signal", 2: "step_verification", 3: "ai_triage", 4: "step_investigation", 5: "step_decision",
	6: "step_response"}


def allowed_steps(user=None):
	"""The event steps a user sees and works on, from the step boxes in Roles & Permissions. Steps 4 to 6 are about
	the disease, so they need AI triage (step 3) too."""
	from surveillance.capabilities import get_user_capabilities
	caps = get_user_capabilities(user)
	steps = [n for n, key in STEP_CAPS.items() if key in caps]
	return steps if 3 in steps else [n for n in steps if n < 3]


def require_step(*steps):
	if not set(steps) & set(allowed_steps()):
		frappe.throw(_("Your role cannot work on this step of the event. Ask your administrator to tick it in Roles & "
			"Permissions."), frappe.PermissionError)


ACTION_LABEL = {"start": "Verification started", "investigate": "Field investigation started",
	"confirm": "Confirmed", "escalate": "Escalated to county / MoH", "discard": "Discarded",
	"close": "Closed", "close_unconfirmed": "Closed: no event found", "reopen": "Reopened"}


# ---------- signals in ----------

def _sub_county_info(county, sub_county):
	"""(region, county, sub_county) using our Sub County list; region is None if not found."""
	if not sub_county:
		return None, county, sub_county
	row = frappe.db.get_value("Sub County", {"sub_county_name": sub_county, "county": county},
		["region", "county", "sub_county_name"], as_dict=True) or frappe.db.get_value(
		"Sub County", {"sub_county_name": sub_county}, ["region", "county", "sub_county_name"], as_dict=True)
	if row:
		return row.region, row.county, row.sub_county_name
	return None, county, sub_county


def upsert_signal(data, regroup=True):
	"""Create or update one signal and keep its event up to date.

	data: source, ref, disease, reported, signal_date, county, sub_county, area, people, deaths, reason
	"""
	name = f"{data['source']}-{data['ref']}"
	region, county, sub_county = _sub_county_info(data.get("county"), data.get("sub_county"))
	values = {
		"source": data["source"], "ref": data["ref"], "disease": data.get("disease"),
		"reported": (data.get("reported") or "")[:140], "signal_date": get_datetime(data["signal_date"]),
		"county": county, "sub_county": sub_county, "area": data.get("area") or "",
		"region": region, "people": cint(data.get("people")), "deaths": cint(data.get("deaths")),
		"reason": data.get("reason") or "",
		"latitude": data.get("latitude") or None, "longitude": data.get("longitude") or None,
	}
	if frappe.db.exists("Surveillance Signal", name):
		doc = frappe.get_doc("Surveillance Signal", name)
		moved = any(str(doc.get(k) or "") != str(values[k] or "") for k in ("disease", "sub_county", "area"))
		place_moved = any(str(doc.get(k) or "") != str(values[k] or "") for k in ("sub_county", "area"))
		old_event = doc.event
		# officer changed the disease of the event's only report: the same event continues as the new disease
		relabel = moved and not place_moved and old_event and _can_relabel(old_event, name)
		doc.update(values)
		if moved and old_event and not relabel:
			doc.event = None
		doc.save(ignore_permissions=True)
		if relabel:
			_relabel_event(old_event, values["disease"], doc)
		elif moved and old_event:
			recompute_event(old_event)
	else:
		doc = frappe.get_doc({"doctype": "Surveillance Signal", **values}).insert(ignore_permissions=True)

	if not doc.event and regroup:
		_assign(doc)
	elif doc.event:
		recompute_event(doc.event)
	return doc.name


def remove_signal(source, ref, note=None, new_disease_name=None):
	"""note: why the report left (e.g. reclassified as malaria). An open event left with no reports is then
	closed with that note instead of staying empty in the queue, and the sub-county team is told (new_disease_name)."""
	name = f"{source}-{ref}"
	if not frappe.db.exists("Surveillance Signal", name):
		return
	event = frappe.db.get_value("Surveillance Signal", name, "event")
	frappe.delete_doc("Surveillance Signal", name, ignore_permissions=True, force=True)
	if event:
		recompute_event(event)
		if note and frappe.db.exists("Surveillance Event", event):
			old_name = frappe.db.get_value("Surveillance Event", event, "disease_name")
			if _close_if_empty(event, note) and new_disease_name:
				from surveillance import notifications
				notifications.on_left_queue(event, old_name, new_disease_name, ref)


def _can_relabel(event, signal_name):
	"""The event can simply change disease: it is open, built from reports (not an Epi Trends alert), and this
	report is its only one. With other reports on it, the changed report moves to its own event instead."""
	ev = frappe.db.get_value("Surveillance Event", event, ["status", "from_alert"], as_dict=True)
	if not ev or ev.status not in OPEN or ev.get("from_alert"):
		return False
	return not frappe.db.count("Surveillance Signal", {"event": event, "name": ["!=", signal_name]})


def _relabel_event(event, disease, sig):
	"""Same event, new disease: name, priority and severity follow the new disease, and the verification
	questions and protocol steps are rebuilt from its protocol, keeping answers and outcomes to identical
	questions and steps. Logged on the timeline; officers are notified as for a new event of that disease."""
	from surveillance.investigation import ensure_investigation
	doc = frappe.get_doc("Surveillance Event", event)
	meta = frappe.db.get_value("Alert Threshold Config", disease, ["disease_name", "priority"], as_dict=True) or {}
	old_name = doc.disease_name or doc.disease
	new_name = meta.get("disease_name") or disease
	answers = {r.question: r for r in (doc.verification or [])}
	outcomes = {r.step: r for r in (doc.checklist or [])}
	doc.disease, doc.disease_name, doc.priority = disease, new_name, meta.get("priority") or ""
	doc.severity = PRIORITY_SEVERITY.get((meta.get("priority") or "").lower(), "standard")   # officer decision: may go down
	doc.group_key = f"{_group_key(sig)}|{sig.name}"
	if answers or outcomes:
		doc.set("verification", [])
		doc.set("checklist", [])
		doc.protocol = None
		ensure_investigation(doc)
		for r in doc.verification:
			old = answers.get(r.question)
			if old and old.answer:
				r.answer, r.answered_by, r.answered_on = old.answer, old.answered_by, old.answered_on
		for r in doc.checklist:
			old = outcomes.get(r.step)
			if old and (old.outcome or old.done):
				r.outcome, r.reason, r.done, r.done_by, r.done_on = old.outcome, old.reason, old.done, old.done_by, old.done_on
	doc.append("actions", {"at": now_datetime(), "user": frappe.session.user, "action": "Disease changed",
		"note": f"{old_name} \u2192 {new_name}. Questions and steps now follow the {new_name} protocol; "
			"answers to the same questions were kept."})
	doc.save(ignore_permissions=True)
	recompute_event(event)
	from surveillance import notifications
	notifications.on_disease_changed(event, old_name, new_name)


def _close_if_empty(event, note):
	"""Returns True when the event was closed."""
	doc = frappe.get_doc("Surveillance Event", event)
	if doc.status not in OPEN or doc.get("from_alert") or frappe.db.count("Surveillance Signal", {"event": event}):
		return False
	discarded = doc.status in ("New", "Verified")
	doc.status, doc.outcome = "Closed", "Discarded" if discarded else "Responded"
	if discarded:   # so the Review Queue shows why, who and when (e.g. "Reclassified as malaria")
		doc.decision, doc.decision_reason, doc.decided_by, doc.decided_on = "Discarded", note, frappe.session.user, now_datetime()
	doc.append("actions", {"at": now_datetime(), "user": frappe.session.user, "action": "Discarded" if discarded else "Closed", "note": note})
	doc.save(ignore_permissions=True)
	return True


def _group_key(sig):
	area = "" if sig.source == "Field" else (sig.area or "")
	return "|".join([sig.disease or "", sig.county or "", sig.sub_county or "", area])


def _assign(sig):
	"""Start a new event for this signal. Related open events (same disease and sub-county, within
	WINDOW_DAYS) are not merged automatically; officers see them and can merge (merge_events)."""
	if not sig.disease:
		return
	meta = frappe.db.get_value("Alert Threshold Config", sig.disease, ["disease_name", "priority"], as_dict=True) or {}
	ev = frappe.get_doc({
		"doctype": "Surveillance Event", "status": "New", "disease": sig.disease,
		"disease_name": meta.get("disease_name") or sig.disease, "priority": meta.get("priority") or "",
		"county": sig.county, "sub_county": sig.sub_county or "", "area": "" if sig.source == "Field" else sig.area,
		"group_key": f"{_group_key(sig)}|{sig.name}", "region": sig.region,
		"first_reported": sig.signal_date, "last_reported": sig.signal_date, "severity": "standard",
	})
	related = related_events(sig.disease, sig.sub_county, sig.signal_date)
	note = f"Event started from {sig.source} report {sig.ref}."
	if related:
		note += " Related open event(s): " + ", ".join(r["id"] for r in related) + "."
	ev.append("actions", {"at": now_datetime(), "user": "Administrator", "action": "Created", "note": note})
	ev.insert(ignore_permissions=True)
	frappe.db.set_value("Surveillance Signal", sig.name, "event", ev.name, update_modified=False)
	recompute_event(ev.name)
	from surveillance import notifications
	notifications.on_new_event(ev.name, _received_at(sig))


def _received_at(sig):
	"""When the report reached us. A field report queued offline for days still alerts when it finally syncs:
	the new-event alert looks at arrival time, not the report's own date. CBS uses its report date."""
	if sig.source == "Field" and frappe.db.exists("Case Report", sig.ref):
		return frappe.db.get_value("Case Report", sig.ref, "creation")
	return sig.signal_date


def related_events(disease, sub_county, when=None, exclude=None):
	"""Open events of the same disease in the same sub-county reported within WINDOW_DAYS of `when`.
	Unclassified reports are never grouped (KRCS 20 Nov 2026): each stays its own event, so none are suggested."""
	if not disease or not sub_county or disease == UNCLASSIFIED:
		return []
	when = get_datetime(when) if when else now_datetime()
	filters = {"disease": disease, "sub_county": sub_county, "status": ["in", OPEN],
		"last_reported": [">=", add_days(when, -WINDOW_DAYS)], "first_reported": ["<=", add_days(when, WINDOW_DAYS)]}
	if exclude:
		filters["name"] = ["!=", exclude]
	return [{"id": r.name, "title": r.title, "status": r.status, "severity": r.severity, "reports": r.reports or 0,
		"people": r.people or 0, "lastSeen": str(r.last_reported or ""), "firstSeen": str(r.first_reported or "")}
		for r in frappe.get_all("Surveillance Event", filters=filters,
			fields=["name", "title", "status", "severity", "reports", "people", "last_reported", "first_reported"], order_by="last_reported desc")]


def _merged_refs(d):
	"""Reports that moved out of this event when it was merged into another (from its 'Merged' timeline line)."""
	for a in d.actions or []:
		if a.action == "Merged":
			m = re.match(r"Merged into \S+ \((.*?)\)\.", a.note or "")
			if m:
				return [r.strip() for r in m.group(1).split(",") if r.strip() and r.strip() != "no reports"]
	return []


def _moved_in(d):
	"""Reports that came in from a merged event and have not been verified yet: [{from, count}]."""
	groups = {}
	for a in d.actions or []:
		if a.action == "Merged in":
			m = re.match(r"Merged from (\S+) \((.*?)\)\.", a.note or "")
			if m:
				groups.setdefault(m.group(1), set()).update(r.strip() for r in m.group(2).split(",") if r.strip())
	if not groups:
		return []
	status = {s.ref: s.check_status for s in frappe.get_all("Surveillance Signal", filters={"event": d.name}, fields=["ref", "check_status"], limit_page_length=0)}
	out = []
	for src, refs in groups.items():
		pending = [r for r in refs if r in status and status[r] not in ("Verified", "Not a case")]
		if pending:
			out.append({"from": src, "count": len(pending)})
	return out


def _apart(a, b):
	"""'3 hours', '2 days': how far apart two times are, in words."""
	if not a or not b:
		return ""
	hours = abs((get_datetime(a) - get_datetime(b)).total_seconds()) / 3600
	if hours < 1:
		return "less than an hour"
	if hours < 48:
		n = round(hours)
		return f"{n} hour{'' if n == 1 else 's'}"
	n = round(hours / 24)
	return f"{n} days"


def _split_signs(text):
	"""Signs from a report's 'reported' text ('Fever; Diarrhea; Animal exposure: Bite') -> (signs, exposure)."""
	signs, exposure = [], None
	for part in str(text or "").replace("\n", ";").replace(",", ";").split(";"):
		part = part.strip()
		if not part:
			continue
		if part.lower().startswith("animal exposure"):
			exposure = part.split(":", 1)[-1].strip()
		elif part not in signs:
			signs.append(part)
	return signs, exposure


def _facts(d):
	"""What an officer compares when deciding whether two events are one outbreak. De-identified."""
	from surveillance.health_units import unit_name, units_for_reports
	sigs = frappe.get_all("Surveillance Signal", filters={"event": d.name}, fields=["source", "ref", "area", "reported", "signal_date"],
		order_by="signal_date asc", limit_page_length=0)
	field = [s.ref for s in sigs if s.source == "Field" and s.ref]
	signs, areas, exposure = [], [], None
	for s in sigs:
		if s.source == "Field":
			sg, ex = _split_signs(s.reported)
			signs += [x for x in sg if x not in signs]
			exposure = exposure or ex
		if s.area and s.area not in areas:
			areas.append(s.area)
	ages = []
	if field:
		for cr in frappe.get_all("Case Report", filters={"name": ["in", field]}, fields=["age_groups", "age_group"], limit_page_length=0):
			for a in str(cr.age_groups or cr.age_group or "").replace("\n", ",").split(","):
				if a.strip() and a.strip() not in ages:
					ages.append(a.strip())
	unit_of = units_for_reports(field)
	return {"id": d.name, "status": d.status, "outcome": d.outcome or "", "disease": d.disease_name or d.disease, "subCounty": d.sub_county or "",
		"areas": areas or ([d.area] if d.area else []), "firstReported": str(d.first_reported or ""), "lastReported": str(d.last_reported or ""),
		"reports": cint(d.reports), "people": cint(d.people), "deaths": cint(d.deaths),
		"channels": _channels_for([d.name]).get(d.name, []), "signs": signs, "exposure": exposure, "ages": ages,
		"units": list(dict.fromkeys(unit_name(u) for u in unit_of.values() if u))}


def _why_related(a, b):
	"""Plain reasons two events may be one outbreak, and what differs: [{kind: 'match' | 'differ', text}]."""
	out = []
	if a["disease"] and a["disease"] == b["disease"]:
		out.append({"kind": "match", "text": f"Same disease: {a['disease']}."})
	if a["subCounty"] and a["subCounty"] == b["subCounty"]:
		out.append({"kind": "match", "text": f"Both in {a['subCounty']}."})
	both_areas = set(a["areas"]) & set(b["areas"])
	if both_areas:
		out.append({"kind": "match", "text": f"Both mention {', '.join(sorted(both_areas))}."})
	elif a["areas"] and b["areas"]:
		out.append({"kind": "differ", "text": f"Different places: {', '.join(a['areas'])} and {', '.join(b['areas'])}."})
	gap = _apart(a["firstReported"], b["firstReported"])
	if gap:
		out.append({"kind": "match", "text": f"First reported {gap} apart."})
	shared = [x for x in a["signs"] if x in b["signs"]]
	if shared:
		out.append({"kind": "match", "text": f"Both report: {', '.join(shared)}."})
	for x, y in ((a, b), (b, a)):
		only = [t for t in x["signs"] if t not in y["signs"]]
		if only and y["signs"]:
			out.append({"kind": "differ", "text": f"Only {x['id']} reports: {', '.join(only)}."})
	shared_units = [u for u in a["units"] if u in b["units"]]
	if shared_units:
		out.append({"kind": "match", "text": f"Same community health unit: {', '.join(shared_units)}."})
	shared_ages = [x for x in a["ages"] if x in b["ages"]]
	if shared_ages:
		out.append({"kind": "match", "text": f"Both include {', '.join(shared_ages)}."})
	return out, _duplicate(a, b, shared, shared_units, both_areas)


DUPLICATE_HOURS = 24      # possible duplicate: reported within this many hours of each other
DUPLICATE_SIGNS = 2       # ... sharing at least this many reported signs
# ... and in the same place (same community health unit, or the same block or area)


def _duplicate(a, b, shared, shared_units, both_areas):
	"""Could these be the same cases reported twice? All three measures must be met. Returns None, or the measures so the
	officer sees exactly why it is flagged. It cannot know whether the same person reported twice: it compares only
	timing, signs and place."""
	if not (a["firstReported"] and b["firstReported"]):
		return None
	hours = abs((get_datetime(a["firstReported"]) - get_datetime(b["firstReported"])).total_seconds()) / 3600
	place = shared_units or sorted(both_areas)
	if not (hours <= DUPLICATE_HOURS and len(shared) >= DUPLICATE_SIGNS and place):
		return None
	return {"measures": [
		f"Reported {_apart(a['firstReported'], b['firstReported'])} apart (flagged when within {DUPLICATE_HOURS} hours).",
		f"Both report {len(shared)} of the same signs: {', '.join(shared)} (flagged when {DUPLICATE_SIGNS} or more match).",
		f"Same place: {', '.join(place)} (flagged when the community health unit or block is the same).",
	], "advice": "If these are the same cases, check the number of people with the reporters so they are not counted twice. "
		"Merging keeps every report and adds up the people affected."}


@frappe.whitelist()
def compare_events(event, other):
	"""Two events side by side, and why they may be one outbreak (for Review and merge)."""
	require_capability(VIEW)
	a, b = frappe.get_doc("Surveillance Event", event), frappe.get_doc("Surveillance Event", other)
	_check_access(a)
	_check_access(b)
	fa, fb = _facts(a), _facts(b)
	why, duplicate = _why_related(fa, fb)
	return {"a": fa, "b": fb, "why": why, "duplicate": duplicate}


@frappe.whitelist(methods=["POST"])
def merge_events(event, into, note=None):
	"""Move every report of `event` into `into` (same disease), then close `event` as merged.
	For when an officer decides two related events are the same outbreak."""
	require_capability(ACT)
	if event == into:
		frappe.throw(_("Choose a different event to merge into."))
	src, dst = frappe.get_doc("Surveillance Event", event), frappe.get_doc("Surveillance Event", into)
	_check_access(src)
	_check_access(dst)
	if src.status not in OPEN or dst.status not in OPEN:
		frappe.throw(_("Only open events can be merged."))
	if src.disease != dst.disease:
		frappe.throw(_("Only events of the same disease can be merged."))
	if src.disease == UNCLASSIFIED:
		frappe.throw(_("Unclassified reports stay one per event. Choose the disease in AI triage first, then merge."))
	note = (note or "").strip()
	if not note:
		frappe.throw(_("Please say why these are the same outbreak."))

	refs = []
	for s in frappe.get_all("Surveillance Signal", filters={"event": src.name}, fields=["name", "ref"]):
		frappe.db.set_value("Surveillance Signal", s.name, "event", dst.name, update_modified=False)
		refs.append(s.ref)
	moved = ", ".join(refs) or "no reports"

	dst.reload()
	dst.append("actions", {"at": now_datetime(), "user": frappe.session.user, "action": "Merged in",
		"note": f"Merged from {src.name} ({moved}). {note}"})
	dst.save(ignore_permissions=True)
	recompute_event(dst.name)

	src.reload()
	src.status = "Closed"
	src.append("actions", {"at": now_datetime(), "user": frappe.session.user, "action": "Merged",
		"note": f"Merged into {dst.name} ({moved}). {note}"})
	src.reports = 0
	src.data_warning = f"Merged into {dst.name}."
	src.save(ignore_permissions=True)

	from surveillance.alerts import sync_alert_for_event
	sync_alert_for_event(src)
	sync_alert_for_event(frappe.get_doc("Surveillance Event", dst.name))
	frappe.db.commit()
	return _shape(frappe.get_doc("Surveillance Event", dst.name), detail=True)


def recompute_event(event):
	"""Refresh an event's totals, title, severity and warnings from its signals."""
	if not frappe.db.exists("Surveillance Event", event):
		return
	sigs = frappe.get_all("Surveillance Signal", filters={"event": event},
		fields=["source", "ref", "signal_date", "area", "people", "deaths", "reason", "reported", "latitude", "longitude",
			"check_status"], order_by="signal_date asc")
	doc = frappe.get_doc("Surveillance Event", event)
	if not sigs:
		if doc.get("from_alert"):
			return   # opened from an Epi Trends alert: no individual reports, keep its own totals
		if doc.status == "New" and len(doc.actions or []) <= 1:
			frappe.delete_doc("Surveillance Event", event, ignore_permissions=True, force=True)
		return

	areas = sorted({s.area for s in sigs if s.area})
	place = areas[0] if len(areas) == 1 else (f"{len(areas)} areas" if areas else "")
	place = ", ".join(p for p in [place, doc.sub_county] if p)
	sources = sorted({s.source for s in sigs}, key=SOURCE_ORDER.index)

	meta = frappe.db.get_value("Alert Threshold Config", doc.disease, ["threshold", "priority", "disease_name"], as_dict=True) or {}
	counted = [s for s in sigs if s.check_status != "Not a case"]   # reports checked as "Not a case" stay listed but are not counted
	people = sum(s.people or 0 for s in counted)
	computed = PRIORITY_SEVERITY.get((meta.get("priority") or "").lower(), "standard")
	threshold = cint(meta.get("threshold"))
	if (threshold > 1 and people >= threshold) or len(counted) >= 3:
		computed = LEVELS[min(LEVELS.index(computed) + 1, len(LEVELS) - 1)]
	severity = max([doc.severity if doc.severity in LEVELS else "standard", computed], key=LEVELS.index)  # never lowered automatically

	big = [s for s in sigs if (s.people or 0) >= BIG_REPORT]
	warnings = []
	if big:
		warnings.append(f"Report {big[0].ref} lists {big[0].people} people. Confirm the number with the reporter before acting.")
	if not doc.sub_county:
		warnings.append("Location missing: no sub-county on the report. Shown to all regions until corrected.")
	warning = " ".join(warnings)

	label = meta.get("disease_name") or doc.disease
	if doc.disease == UNCLASSIFIED:   # name the priority disease to check, so officers see it in the queue
		hint = next((h for h in (_possible_hint(x.reason) for x in reversed(sigs)) if h), None)
		if hint:
			label = f"Unclassified illness – possible {hint}"
	doc.update({
		"title": f"{label} · {place or 'location unknown'}",
		"disease_name": meta.get("disease_name") or doc.disease_name,
		"priority": meta.get("priority") or doc.priority,
		"area": areas[0] if len(areas) == 1 else ("" if not areas else f"{len(areas)} areas"),
		"people": people, "deaths": sum(s.deaths or 0 for s in counted), "reports": len(sigs),
		"sources": ", ".join(sources),
		"first_reported": sigs[0].signal_date, "last_reported": sigs[-1].signal_date,
		"severity": severity, "reason": _reason(sigs), "data_warning": warning,
		"linked_alert": doc.get("from_alert") or _linked_alert(doc.disease, doc.sub_county),
		**_event_point(sigs, doc),
	})
	doc.save(ignore_permissions=True)


def _event_point(sigs, doc):
	"""Map position: average of the signals that have coordinates (usually one CHU or one GPS point).
	Changed only when the position really moves (KRCS 3 Dec 2026): an event with no position is left as it is, and the
	average is rounded to the 6 places the field keeps. Before, every hourly and midnight refresh wrote 0.0 -> empty and
	logged a change nobody made."""
	pts = [(s.latitude, s.longitude) for s in sigs if s.latitude and s.longitude]
	if not pts:
		return {"latitude": None, "longitude": None} if (doc.get("latitude") or doc.get("longitude")) else {}
	return {"latitude": round(sum(p[0] for p in pts) / len(pts), 6), "longitude": round(sum(p[1] for p in pts) / len(pts), 6)}


def _possible_hint(reason):
	"""'... Possible: Suspected Viral Haemorrhagic Fever (Ebola/...) (reported ...); ...' -> 'Suspected Viral Haemorrhagic Fever'"""
	if not reason or " Possible: " not in reason:
		return None
	first = reason.split(" Possible: ", 1)[1].split(" (", 1)[0].strip()
	return first or None


def _reason(sigs):
	"""Strongest reason: EMR (doctor / case definition) > field case definition > CBS report."""
	for source in SOURCE_ORDER:
		hits = [s for s in sigs if s.source == source and s.reason]
		if hits:
			return hits[-1].reason
	return f"Reported through CBS as {sigs[-1].reported}" if sigs[-1].reported else ""


def _linked_alert(disease, sub_county):
	if not sub_county:
		return None
	rows = frappe.get_all("Risk Alert", filters={"disease": disease, "sub_county": sub_county,
		"status": ["not in", ["Resolved", "Rejected"]]}, pluck="name", order_by="last_detected desc", limit=1)
	return rows[0] if rows else None


# ---------- field Case Reports (doc_events) ----------

def _field_report_time(doc):
	"""Submission time when the report is dated the day it was submitted; otherwise the report's date."""
	created = get_datetime(doc.creation)
	if not doc.report_date or str(doc.report_date) == str(created.date()):
		return created
	return get_datetime(doc.report_date)


def on_case_report(doc, method=None):
	"""Keep the Field signal for a Case Report in step with the report."""
	from surveillance.triage import held_by_triage
	if held_by_triage(doc):
		return   # AI triage is updating the report, or its event is on the referral pathway: the event stays as it is
	if doc.review_outcome == NOT_OF_CONCERN and not doc.suspected_disease:
		event = frappe.db.get_value("Surveillance Signal", f"Field-{doc.name}", "event")
		if not (event and frappe.db.get_value("Surveillance Event", event, "status") in CLOSED):
			remove_signal("Field", doc.name)  # keep it on an event that was already discarded or closed
		_set_report_status(doc, "Closed")   # officer: not a disease of concern
		return
	county = sub = None
	if doc.sub_county:
		county, sub = frappe.db.get_value("Sub County", doc.sub_county, ["county", "sub_county_name"]) or (None, None)
	disease = doc.suspected_disease or UNCLASSIFIED
	doubt = None
	if not in_scope(disease, sub, "Field"):
		# a disease outside the queue goes straight to Epi Trends only when it is clear-cut, or an officer decided
		if doc.classified_by != "Officer" and in_scope(UNCLASSIFIED, sub, "Field"):
			doubt = review_doubt(doc)
		if not doubt and doc.get("force_review") and doc.classified_by != "Officer":
			doubt = "an officer sent it to the Review Queue for a closer look"
		if not doubt:
			name = frappe.db.get_value("Alert Threshold Config", disease, "disease_name") or disease
			remove_signal("Field", doc.name, note=f"Report {doc.name} set to {name}: not a Review Queue disease, "
				"so it is followed in Epi Trends.", new_disease_name=name)  # e.g. disease changed to one outside the queue
			# a common illness counted in Epi Trends, whether the rules or an officer decided
			_set_report_status(doc, "Recorded")
			return
	_set_report_status(doc, "Submitted", only_from=("Recorded", "Not for review", "Reviewed"))   # back in the queue
	exposure = doc.get("animal_exposure")
	upsert_signal({
		"source": "Field", "ref": doc.name, "disease": disease,
		"reported": "; ".join(x for x in [doc.symptom_tags,
			f"Animal exposure: {exposure}" if exposure and exposure != "None" else ""] if x) or doc.signal_type,
		"signal_date": _field_report_time(doc),
		"county": county, "sub_county": sub, "area": doc.location_name,
		"people": doc.affected_count, "deaths": doc.deaths_count,
		"reason": (f"Needs an officer's check: {doubt}. " if doubt else "")
			+ (doc.classification_reason or (f"Field report: {doc.signal_type}" if doc.signal_type else "")),
		"latitude": doc.get("latitude"), "longitude": doc.get("longitude"),
	})
	try:
		from surveillance.alerts import detect_soon
		detect_soon(disease)
	except Exception:
		frappe.log_error(title="Queue alert detection failed", message=frappe.get_traceback())


def review_doubt(doc):
	"""Why a report the case definitions matched to a disease outside the Review Queue (e.g. malaria) should still
	be seen by an officer, or None when it is clear-cut. Agreed Nov 2026: only clear-cut common illnesses go
	straight to Epi Trends; if a priority disease is in play, an officer decides first."""
	from surveillance.case_definitions import (_labels, absent_of, classify_detailed, get_definitions, possible_matches,
		with_outbreak_ages)
	queue = _scope()[1]
	labels = _labels()
	nm = lambda k: labels["disease"].get(k, k)
	symptoms = [r.symptom for r in doc.symptoms if r.symptom]
	age, exposure = doc.get("age_groups") or doc.get("age_group"), doc.get("animal_exposure")
	defs, _widened = with_outbreak_ages(get_definitions(), doc.get("sub_county"))
	for d in classify_detailed(symptoms, age, exposure, defs):
		if d["disease"] in queue:
			return f"it also meets the {nm(d['disease'])} case definition"
	for p in possible_matches(symptoms, age, exposure, defs, labels, absent_of(doc), include_ruled_out=True):
		key = p["defn"]["disease"]
		if key not in queue:
			continue
		if p["ruled_out"]:
			return f"{nm(key)} is less likely, as the reporter said no to {', '.join(x.lower() for x in p['ruled_out'])}"
		asks = ", ".join(str(a).lower() for a in p["ask"][:3])
		return f"{nm(key)} is still possible" + (f" (ask about {asks})" if asks else "")
	try:
		from surveillance.ai_classifier import model_priority_guess
		return model_priority_guess(doc, queue, labels)
	except Exception:
		frappe.log_error(title="Review check: AI model guess failed", message=frappe.get_traceback())
		return None


def on_case_report_trash(doc, method=None):
	remove_signal("Field", doc.name)


# ---------- CBS (called from cbs_feed.sync) ----------

def sync_cbs_signals(signals):
	"""Upsert recent CBS signals; remove recent ones no longer in CBS (dismissed, test or deleted)."""
	since = add_days(now_datetime(), -SIGNAL_DAYS)
	seen = set()
	for s in signals:
		if get_datetime(s["signal_date"]) < since or not in_scope(s.get("disease"), s.get("sub_county"), "CBS"):
			continue
		seen.add(s["ref"])
		upsert_signal({**s, "source": "CBS"})
	# gone from CBS (dismissed, test or deleted): removed. A signal from a sub-county that was turned off is kept:
	# past data stays (KRCS 30 Nov 2026)
	stale = frappe.get_all("Surveillance Signal", filters={"source": "CBS", "signal_date": [">=", since]},
		fields=["ref", "disease", "sub_county"])
	on = active_sub_counties()
	for s in stale:
		turned_off = bool((s.sub_county or "").strip()) and s.sub_county.strip().lower() not in on
		if s.ref not in seen and not turned_off:
			remove_signal("CBS", s.ref)
	frappe.db.commit()
	return len(seen)


def backfill_field_reports(days=SIGNAL_DAYS):
	"""One-off: create signals for recent Case Reports.
	bench --site <site> execute surveillance.events.backfill_field_reports"""
	n = 0
	for name in frappe.get_all("Case Report", filters={"creation": [">=", add_days(now_datetime(), -int(days))]}, pluck="name"):
		on_case_report(frappe.get_doc("Case Report", name))
		n += 1
	frappe.db.commit()
	print(f"Field reports processed: {n}")
	return n


def purge_out_of_scope():
	"""One-off after narrowing the scope: remove signals outside it, and drop events left empty.
	Events an officer already acted on are kept (their timeline is history), even if out of scope.
	bench --site <site> execute surveillance.events.purge_out_of_scope"""
	removed = 0
	for s in frappe.get_all("Surveillance Signal", fields=["source", "ref", "disease", "sub_county", "event"]):
		if in_scope(s.disease, s.sub_county, s.source):
			continue
		if s.source == "Field" and frappe.db.exists("Case Report", s.ref):
			cr = frappe.get_doc("Case Report", s.ref)
			if cr.classified_by != "Officer" and review_doubt(cr):
				continue   # a priority disease is in play: kept for an officer
		if s.event and frappe.db.get_value("Surveillance Event", s.event, "status") != "New":
			continue
		remove_signal(s.source, s.ref)
		removed += 1
	frappe.db.commit()
	left = frappe.db.count("Surveillance Event")
	print(f"Signals removed: {removed} | events left: {left}")
	return removed


def refresh_links():
	"""Daily, after alert detection: refresh outbreak-alert links on open events."""
	for name in frappe.get_all("Surveillance Event", filters={"status": ["in", OPEN]}, pluck="name"):
		try:
			recompute_event(name)
		except Exception:   # one broken event must not stop the others
			frappe.db.rollback()
			frappe.log_error(title=f"Refresh links failed for {name}", message=frappe.get_traceback())
	frappe.db.commit()


# ---------- access ----------

def _user_region():
	"""The region this user is limited to, or None to see every region.
	Users with View All Regions (or no region assigned) see everything."""
	if has_capability("view_all_regions"):
		return None
	if frappe.get_meta("User").has_field("assigned_region"):
		return frappe.db.get_value("User", frappe.session.user, "assigned_region")
	return None


def _scope_filters(check=True):
	"""Officers see their own region plus events with no location at all (location missing).
	Events in places outside our Sub County list (e.g. other CBS counties) are for national users only.
	check=False: the caller has checked its own permission (Data Quality, which Data & AI Admins see without the queue)."""
	if check:
		require_capability(VIEW)
	from surveillance.health_units import visible_events
	vis = visible_events()   # CHAs: their sub-county, reports from their CHU(s) or from no CHU (KRCS 17 Nov 2026)
	if vis is not None:
		return {"name": ["in", list(vis) or [""]]}
	from surveillance.user_scope import locked_area
	area = locked_area()   # officers and FHWs: their sub-county or sub-counties, not the whole region (KRCS 19 Nov 2026)
	if area:
		names = frappe.db.sql_list("""select name from `tabSurveillance Event`
			where lower(trim(ifnull(sub_county, ''))) in %(subs)s or ifnull(sub_county, '') = ''""",
			{"subs": tuple({n.strip().lower() for n in area.sub_counties} | {i.strip().lower() for i in area.ids})})
		return {"name": ["in", names or [""]]}
	region = _user_region()
	if not region:
		return {}
	names = frappe.get_all("Surveillance Event", filters={"region": region}, pluck="name")
	names += frappe.get_all("Surveillance Event", filters={"sub_county": ["in", ["", None]]}, pluck="name")
	names += frappe.get_all("Surveillance Event", filters={"sub_county": ["is", "not set"]}, pluck="name")
	return {"name": ["in", list(set(names)) or [""]]}


def _region_name(region):
	if not region:
		return ""
	title = frappe.get_meta("Region").title_field
	return (frappe.get_cached_value("Region", region, title) if title else None) or region


def _check_access(doc):
	from surveillance.health_units import visible_events
	vis = visible_events()
	if vis is not None and doc.name not in vis:
		frappe.throw(_("This event is not in your Community Health Unit."), frappe.PermissionError)
	from surveillance.user_scope import in_area, locked_area
	area = locked_area()
	if area:   # officers and FHWs: their sub-county or sub-counties (KRCS 19 Nov 2026)
		if doc.sub_county and not in_area(area, doc.sub_county):
			frappe.throw(_("This event is outside your sub-county."), frappe.PermissionError)
		return
	region = _user_region()
	if region and doc.sub_county and doc.region != region:
		frappe.throw(_("This event is outside your region."), frappe.PermissionError)


# ---------- API ----------

def _signal_shape(s, can_act):
	"""One report in an event. Field reports show their reporter's name and phone to officers who can act,
	so they can call to verify. These come from the Case Report (our own CHP users); they are not copied onto
	the signal. CBS reporters' contacts are never stored, so officers use the CBS case number in CBS."""
	out = {"id": s.name, "source": s.source, "ref": s.ref, "date": str(s.signal_date), "area": s.area, "disease": s.get("disease"),
		"people": s.people or 0, "deaths": s.deaths or 0, "reported": s.reported, "reason": s.reason,
		"lat": s.latitude, "lng": s.longitude,
		"check": {"reached": s.check_reached or None, "meetsCaseDefinition": s.check_case_definition or None,
			"status": s.check_status or "Not checked",
			"by": frappe.utils.get_fullname(s.checked_by) if s.checked_by else None,
			"on": str(s.checked_on) if s.checked_on else None},
		"reporter": None}
	if s.source == "Field" and s.ref:
		out["media"] = _report_media(s.ref)
		out["details"] = _report_details(s.ref)
	if s.source == "Field" and can_act and frappe.db.exists("Case Report", s.ref):
		cr = frappe.db.get_value("Case Report", s.ref, ["reporter_name", "phone_number", "reported_by"], as_dict=True)
		phone = cr.phone_number or (frappe.db.get_value("User", cr.reported_by, "mobile_no") if cr.reported_by else None)
		out["reporter"] = {"name": cr.reporter_name or (frappe.utils.get_fullname(cr.reported_by) if cr.reported_by else None),
			"phone": phone or None}
	return out


def _report_details(report):
	"""What the Signal captured step shows for a field report, from its View report page (KRCS 18 Nov 2026)."""
	cr = frappe.db.get_value("Case Report", report, ["category", "signal_type", "onset_date", "age_group", "age_groups",
		"animal_exposure", "additional_notes", "location_name", "channel"], as_dict=True)
	if not cr:
		return None
	return {"category": cr.category or None, "type": cr.signal_type or None,
		"onset": str(cr.onset_date) if cr.onset_date else None, "ages": cr.age_groups or cr.age_group or None,
		"animal": cr.animal_exposure if cr.animal_exposure and cr.animal_exposure != "None" else None,
		"notes": cr.additional_notes or None, "location": cr.location_name or None, "channel": cr.channel or None}


def _report_media(report):
	"""Photos, voice notes and videos on a field report (and its updates), with the voice-note text, for the Signal step."""
	rows = frappe.get_all("Case Report Attachment", filters={"parent": report, "parenttype": "Case Report",
		"attachment_type": ["in", ["Photo", "Voice Note", "Video"]], "file": ["is", "set"]},
		fields=["name", "attachment_type", "file", "transcript", "transcript_status", "transcript_language", "spoken_language", "creation"],
		order_by="idx asc")
	from surveillance.voice_extract import for_rows
	picked = for_rows(report, rows)   # symptoms, age, people, deaths, animal contact, places: a suggestion to check
	return [{"id": r.name, "type": r.attachment_type, "url": r.file, "transcript": r.transcript,
		"transcriptStatus": r.transcript_status or None, "language": r.transcript_language,
		"spokenLanguage": r.get("spoken_language"), "added": str(r.creation), "picked": picked.get(r.name)}
		for r in rows]


FIELDS = ["name", "title", "disease", "disease_name", "priority", "severity", "status", "outcome", "county", "sub_county",
	"area", "region", "people", "deaths", "reports", "sources", "reason", "first_reported", "last_reported",
	"linked_alert", "data_warning", "latitude", "longitude", "from_alert", "risk_score", "risk_breakdown", "pathway",
	"decision", "decided_by", "decided_on", "decision_reason", "nearest_facility", "modified"]


def _discard(d):
	if d.get("outcome") != "Discarded":
		return None
	by = d.get("decided_by")
	return {"reason": d.get("decision_reason") or "", "by": frappe.utils.get_fullname(by) if by else None,
		"on": str(d.get("decided_on") or "")}


def _escalation(d):
	if d.get("status") != "Escalated" and d.get("decision") != "Escalated":
		return None
	by = d.get("decided_by")
	role = frappe.db.get_value("User", by, "primary_role") if by else None
	return {"by": frappe.utils.get_fullname(by) if by else None, "role": role or None,
		"phone": frappe.db.get_value("User", by, "mobile_no") if by else None,
		"on": str(d.get("decided_on") or ""), "reason": d.get("decision_reason") or "",
		"facility": d.get("nearest_facility") or None}


def _risk(d, detail):
	from surveillance.risk import shape
	r = shape(d)
	if r and not detail:   # list views only need the number and its reasons in one line
		r = {"score": r["score"], "level": r["level"],
			"top": [p["label"] for p in sorted(r.get("parts") or [], key=lambda p: -p["points"])[:2] if p["points"]],
			# share of the maximum for the factors the queue explains in words (red flags, unusual for the area)
			"flags": {p["key"]: round(p["points"] / p["max"], 2) for p in (r.get("parts") or []) if p["key"] in ("redflags", "unusual") and p.get("max")}}
	return r


def _linked_alert_shape(name):
	a = frappe.db.get_value("Risk Alert", name, ["severity", "sub_county", "last_week", "week_start"], as_dict=True)
	if not a:
		return None
	from surveillance.alerts import epi_week
	w = getdate(a.last_week or a.week_start)
	end = add_days(w, 6)   # the dates of the week, not only its number (KRCS 30 Nov 2026)
	span = f"{w.day}–{end.strftime('%-d %b')}" if w.month == end.month else f"{w.strftime('%-d %b')}–{end.strftime('%-d %b')}"
	return {"id": name, "severity": a.severity, "place": a.sub_county,
		"week": f"week {epi_week(w)[1]} ({span})"}


def _channels_for(events):
	"""{event: ['WhatsApp', 'Mobile', 'CBS', ...]}: where each event's reports came from (Field reports use the report's own channel)."""
	if not events:
		return {}
	sigs = frappe.get_all("Surveillance Signal", filters={"event": ["in", list(events)]}, fields=["event", "source", "ref"], order_by="signal_date asc")
	refs = [s.ref for s in sigs if s.source == "Field" and s.ref]
	chan = {r.name: r.channel for r in frappe.get_all("Case Report", filters={"name": ["in", refs]}, fields=["name", "channel"])} if refs else {}
	out = {}
	for s in sigs:
		label = (chan.get(s.ref) or "Field report") if s.source == "Field" else s.source
		if label and label not in out.setdefault(s.event, []):
			out[s.event].append(label)
	return out


def _signal_channel(sig):
	if sig.get("source") != "Field":
		return sig.get("source")
	return frappe.db.get_value("Case Report", sig.get("ref"), "channel") or "Field report" if sig.get("ref") else "Field report"


def _shape(d, detail=False):
	first = get_datetime(d.first_reported) if d.first_reported else None
	out = {
		"id": d.name, "title": d.title, "disease": d.disease, "diseaseName": d.disease_name,
		"priority": d.priority, "severity": d.severity, "status": d.status, "outcome": d.get("outcome") or None,
		"county": d.county, "subCounty": d.sub_county, "area": d.area, "region": d.region, "regionName": _region_name(d.region),
		"people": d.people or 0, "deaths": d.deaths or 0, "reports": d.reports or 0,
		"sources": [s.strip() for s in (d.sources or "").split(",") if s.strip()],
		"reason": d.reason, "firstSeen": str(d.first_reported or ""), "lastSeen": str(d.last_reported or ""),
		# when it was closed or discarded (used by "Closed this week" / "Discarded this week" in the Review Queue)
		"closedAt": str(d.get("decided_on") or d.get("modified") or "") if d.status == "Closed" else None,
		"openHours": int((now_datetime() - first).total_seconds() // 3600) if first else 0,
		"linkedAlert": _linked_alert_shape(d.linked_alert) if d.linked_alert else None,
		"dataWarning": d.data_warning or None,
		"fromAlert": d.get("from_alert") or None,
		"risk": _risk(d, detail),
		"lat": d.latitude, "lng": d.longitude,
		"pathway": d.get("pathway") or None,   # Referral: non-priority disease confirmed in AI triage (triage.py)
		"discard": _discard(d),   # why a discarded signal was discarded, by whom and when (KRCS UAT 8 Dec 2026)
		"escalation": _escalation(d),   # who escalated to the county MOH, when and why (County MOH / PHEOC Review Queue)
	}
	if detail:
		can_act = has_capability(ACT) or 2 in allowed_steps()   # whoever verifies calls the reporter
		# reporter names and phones: officers who act, and everyone on an escalated event (the county MOH calls them)
		out["signals"] = [_signal_shape(s, can_act or d.status == "Escalated") for s in frappe.get_all("Surveillance Signal", filters={"event": d.name},
			fields=["name", "source", "ref", "signal_date", "area", "disease", "people", "deaths", "reported", "reason",
				"latitude", "longitude", "check_reached", "check_case_definition", "check_status", "checked_by", "checked_on"],
			order_by="signal_date desc")]
		from surveillance.health_units import filter_signals, unit_name, units_for_reports, visible_events
		out["signals"] = filter_signals(out["signals"])   # a CHA does not see other CHUs' reports
		unit_of = units_for_reports([s["ref"] for s in out["signals"] if s["source"] == "Field"])
		for s in out["signals"]:
			s["unit"] = unit_name(unit_of.get(s["ref"])) if s["source"] == "Field" else None
		out["units"] = list(dict.fromkeys(s["unit"] for s in out["signals"] if s.get("unit")))
		out["timeline"] = [{"at": str(a.at), "user": a.user, "action": a.action, "note": a.note}
			for a in sorted(d.actions or [], key=lambda a: a.at or now_datetime(), reverse=True)]
		for sg in out["signals"]:
			sg["channel"] = _signal_channel(sg)
		out["channels"] = _channels_for([d.name]).get(d.name, [])
		out["canAct"] = has_capability(ACT)
		out["steps"] = allowed_steps()   # the event steps this user sees and works on (Roles & Permissions)
		out["related"] = related_events(d.disease, d.sub_county, d.last_reported, exclude=d.name) if d.status in OPEN else []
		vis = visible_events()
		if vis is not None:
			out["related"] = [r for r in out["related"] if r.get("id") in vis]
		for r in out["related"]:
			r["apart"] = _apart(d.first_reported, r.get("firstSeen"))
		merged = next((a.note for a in (d.actions or []) if a.action == "Merged"), None)
		out["mergedInto"] = merged.split(" ")[2] if merged and merged.startswith("Merged into ") else None
		out["mergedRefs"] = _merged_refs(d) if out["mergedInto"] else []
		out["movedIn"] = _moved_in(d) if d.status in OPEN else []
	from surveillance.investigation import viewer_is_cha
	if viewer_is_cha():
		_for_cha(out, detail)
	return out


CHA_TIMELINE = {"Call: reached", "Call: no answer", "Verification started", "Verification answer", "Verification confirmed",
	"Verification updated", "Note", "Note added"}


@frappe.whitelist()
def get_report_event(report):
	"""Signals Captured: the Review Queue event a report is on, for the link on the report page. Shown to anyone who may
	open that event, CHAs included (KRCS 20 Nov 2026); otherwise nothing."""
	frappe.get_doc("Case Report", report).check_permission("read")
	event = frappe.db.get_value("Surveillance Signal", f"Field-{report}", "event")
	if not event or not frappe.db.exists("Surveillance Event", event):
		return {"event": None}
	doc = frappe.get_doc("Surveillance Event", event)
	try:
		require_capability(VIEW)
		_check_access(doc)
	except frappe.PermissionError:
		frappe.clear_messages()
		return {"event": None}
	return {"event": {"id": doc.name, "status": doc.status}}


def _for_cha(out, detail=True):
	"""A CHA sees the suspected disease. The risk score shows in their Review Queue (KRCS 23 Nov 2026), so they
	verify the most urgent first; the event page keeps it out (KRCS 20 Nov 2026, Allan). The timeline keeps to the
	verification entries."""
	if detail:
		out.update({"risk": None})
	if "timeline" in out:
		out["timeline"] = [t for t in out["timeline"] if t["action"] in CHA_TIMELINE]
	return out


@frappe.whitelist()
def get_events(status=None, disease=None, region=None, source=None, search=None, limit=200):
	"""List events for the Review Queue. status: New|Verified|Investigating|Confirmed|Escalated|Closed|All."""
	scope = _scope_filters()
	base = dict(scope)
	if region and not scope:
		base["region"] = region
	if source:
		wanted = [x.strip() for x in source.split(",") if x.strip()]
		events = frappe.get_all("Surveillance Signal", filters={"source": ["in", wanted], "event": ["is", "set"]},
			pluck="event", distinct=True)
		keep = set(events) if "name" not in base else set(events) & set(base["name"][1])
		base["name"] = ["in", list(keep) or [""]]
	if disease:
		base["disease"] = disease

	counts = {s.lower(): 0 for s in OPEN + CLOSED}
	for r in frappe.get_all("Surveillance Event", filters=base, fields=["status", "count(name) as n"], group_by="status"):
		counts[(r.status or "").lower()] = r.n

	filters = dict(base)
	if status and status != "All":
		filters["status"] = status
	elif not status:
		filters["status"] = "New"
	or_filters = None
	if search:
		like = f"%{search}%"
		or_filters = {"title": ["like", like], "area": ["like", like], "sub_county": ["like", like]}

	rows = frappe.get_all("Surveillance Event", filters=filters, or_filters=or_filters, fields=FIELDS,
		order_by="last_reported desc", limit_page_length=cint(limit) or 200)
	rows.sort(key=lambda d: (-LEVELS.index(d.severity if d.severity in LEVELS else "standard"), -(get_datetime(d.last_reported).timestamp() if d.last_reported else 0)))

	# how many other open events of the same disease + sub-county each event has (for the "related" badge)
	open_rows = frappe.get_all("Surveillance Event", filters={"status": ["in", OPEN], "sub_county": ["is", "set"]},
		fields=["name", "disease", "sub_county", "first_reported", "last_reported"])
	events = []
	for d in rows:
		shaped = _shape(d)
		if d.status in OPEN and d.sub_county and d.last_reported:
			last = get_datetime(d.last_reported)
			shaped["relatedCount"] = sum(1 for o in open_rows if o.name != d.name and o.disease == d.disease
				and o.sub_county == d.sub_county and o.last_reported and o.first_reported
				and get_datetime(o.last_reported) >= add_days(last, -WINDOW_DAYS)
				and get_datetime(o.first_reported) <= add_days(last, WINDOW_DAYS))
		else:
			shaped["relatedCount"] = 0
		events.append(shaped)
	chans = _channels_for([e["id"] for e in events])
	from surveillance.health_units import units_for_events
	units = units_for_events([e["id"] for e in events])   # Health unit column and filter (KRCS 17 Nov 2026)
	for e in events:
		e["channels"] = chans.get(e["id"], [])
		e["units"] = units.get(e["id"], [])
	from surveillance.event_tasks import counts_for_events
	task_counts = counts_for_events([e["id"] for e in events])
	for e in events:
		c = task_counts.get(e["id"]) or {}
		e["openTasks"], e["overdueTasks"] = c.get("open", 0), c.get("overdue", 0)
	return {"counts": counts, "events": events, "canAct": has_capability(ACT)}


@frappe.whitelist()
def get_event(event):
	require_capability(VIEW)
	doc = frappe.get_doc("Surveillance Event", event)
	_check_access(doc)
	return _shape(doc, detail=True)


@frappe.whitelist(methods=["POST"])
def set_status(event, action, note=None, facility=None):
	"""Officer action on an event: start, investigate, confirm, escalate, discard, close, reopen.
	confirm / escalate / discard need a reason and close needs a closing summary (kept for audit)."""
	from surveillance import investigation
	if action not in ACTIONS:
		frappe.throw(_("Unknown action: {0}").format(action))
	require_step(*ACTION_STEPS[action])
	allowed, new_status, needs_note = ACTIONS[action]
	doc = frappe.get_doc("Surveillance Event", event)
	_check_access(doc)
	if doc.status not in allowed:
		frappe.throw(_("Cannot {0} an event that is {1}.").format(action, doc.status))
	note = (note or "").strip()
	if needs_note and not note:
		frappe.throw(_("Please add a closing summary.") if action == "close" else _("Please give a reason."))
	investigation.check_gate(doc, action)
	if action == "escalate":
		facility = (facility or "").strip()
		if not facility:
			frappe.throw(_("Enter the nearest health facility. County and National MOH need it."))
		doc.nearest_facility = facility

	doc.status = new_status
	if action in OUTCOMES:
		doc.outcome = OUTCOMES[action]
	elif action == "reopen":
		doc.outcome = None
	investigation.after_status(doc, action, note)
	doc.append("actions", {"at": now_datetime(), "user": frappe.session.user,
		"action": ACTION_LABEL[action], "note": note})
	if action in ("close", "close_unconfirmed"):
		from surveillance.event_tasks import open_tasks_note
		still_open = open_tasks_note(doc.name)
		if still_open:
			doc.append("actions", {"at": now_datetime(), "user": frappe.session.user, "action": "Tasks continue", "note": still_open})
	doc.save(ignore_permissions=True)
	if action in ("discard", "escalate", "investigate", "confirm"):   # the officer acted on the AI output (AUD-01, AUD-08)
		from surveillance import ai_review
		if 3 in allowed_steps():
			ai_review.reviewed(doc, f"{ACTION_LABEL[action]}" + (f": {note}" if note else ""))
		elif action == "discard":
			ai_review.closed_without_review(doc, f"Discarded at verification: {note}")
	investigation.sync_reports(doc, action, note)
	from surveillance.alerts import sync_alert_for_event
	sync_alert_for_event(doc)   # Epi Trends status follows the event (confirm, escalate, close, discard)
	if action == "escalate":
		from surveillance import notifications
		notifications.on_escalation(doc, note)

	if action == "discard" and doc.disease == UNCLASSIFIED:
		_dismiss_unclassified(doc.name, note)
	return _shape(doc, detail=True)


def _dismiss_unclassified(event, note):
	"""Discarding an unclassified-illness event marks its field reports 'Not a disease of concern',
	so they also leave the unclassified review list and the unclassified-illness counts."""
	for ref in frappe.get_all("Surveillance Signal", filters={"event": event, "source": "Field"}, pluck="ref"):
		if not frappe.db.exists("Case Report", ref):
			continue
		cr = frappe.get_doc("Case Report", ref)
		if not cr.suspected_disease and cr.review_outcome != NOT_OF_CONCERN:
			cr.review_outcome = NOT_OF_CONCERN
			cr.reviewed_by = frappe.session.user
			cr.reviewed_on = now_datetime()
			cr.add_comment("Comment", f"Discarded in Review Queue ({event}): {note}")
			cr.save(ignore_permissions=True)


@frappe.whitelist()
def get_map_events(status="open", disease=None, days=30):
	"""Review Queue events for the Surveillance Map (same region rules as the queue).
	status: "open" (New, Verified, Investigating, Confirmed, Escalated) | "all" | one status name.
	Officers, FHWs and CHAs without the Review Queue permission see their own sub-county (their dashboard Maps tab)."""
	from surveillance.user_scope import locked_area
	area = locked_area()
	if area and not has_capability(VIEW):
		require_capability("view_surveillance_map")   # their dashboard Maps tab: their sub-county only
	filters = dict(_scope_filters()) if has_capability(VIEW) or not area else {}
	if status == "open":
		filters["status"] = ["in", OPEN]
	elif status and status != "all":
		filters["status"] = status
	if disease:
		filters["disease"] = disease
	if cint(days):
		filters["last_reported"] = [">=", add_days(now_datetime(), -cint(days))]
	rows = frappe.get_all("Surveillance Event", filters=filters, fields=FIELDS, order_by="last_reported desc",
		limit_page_length=1000)
	from surveillance.alert_thresholds import active_diseases
	from surveillance.user_scope import locked_area
	active = active_diseases()   # active diseases only, plus unmatched reports (as in the Review Queue)
	rows = [d for d in rows if not d.disease or d.disease in active or d.disease == "unclassified-illness"]
	area = locked_area()   # officers, FHWs and CHAs: their sub-county or sub-counties
	if area:
		from surveillance.user_scope import in_area
		rows = [d for d in rows if in_area(area, d.sub_county)]
	from surveillance.health_units import visible_events
	vis = visible_events()   # CHAs: their CHU(s)
	if vis is not None:
		rows = [d for d in rows if d.name in vis]
	events = [_shape(d) for d in rows]
	mapped = [e for e in events if e["lat"] is not None and e["lng"] is not None]
	counts = {"open": sum(1 for e in events if e["status"] in OPEN),
		"critical": sum(1 for e in events if e["severity"] == "critical" and e["status"] in OPEN),
		"waiting": sum(1 for e in events if e["status"] == "New" and e["openHours"] > 24),
		"escalated": sum(1 for e in events if e["status"] == "Escalated")}
	return {"events": mapped, "unmapped": len(events) - len(mapped), "stats": counts}


@frappe.whitelist(methods=["POST"])
def add_note(event, note, client_ref=None):
	"""Add an investigation note to an event without changing its status.
	client_ref (optional, from the app): a retry with the same reference does not add the note twice."""
	require_step(*STEP_CAPS)
	note = (note or "").strip()
	if not note:
		frappe.throw(_("Please write a note."))
	doc = frappe.get_doc("Surveillance Event", event)
	_check_access(doc)
	ref = (client_ref or "").strip()[:64] or None
	if ref and any(a.get("client_ref") == ref for a in (doc.actions or [])):
		return _shape(doc, detail=True)
	doc.append("actions", {"at": now_datetime(), "user": frappe.session.user, "action": "Note", "note": note,
		"client_ref": ref})
	doc.save(ignore_permissions=True)
	return _shape(doc, detail=True)


def _set_report_status(doc, status, only_from=("Submitted",)):
	"""Report status for the Signals Captured page, so 'Awaiting review' counts only reports waiting in the Review Queue.
	Investigating / Closed after an investigation are set from the event (investigation.sync_reports)."""
	if doc.status in only_from and doc.status != status:
		frappe.db.set_value("Case Report", doc.name, "status", status, update_modified=False)
		doc.status = status
