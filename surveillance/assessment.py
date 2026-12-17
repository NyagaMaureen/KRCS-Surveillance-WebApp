"""Is this likely to be real? (Elizabeth, 14 Dec 2026; triangulation 16 Dec 2026)

A short box at the top of the event page that helps an officer decide while verifying. Its main job is data
triangulation: is the same signal also showing up on another platform (CBS, our own reporters, facility MOH 505 counts,
and facility records / EMR once connected), and did those turn into confirmed events? Each one links to its event.
Below that, plain sentences: reports, local conditions, holidays and population. When no disease is chosen yet, it
suggests diseases from the reported signs (case definitions) and shows where each suggestion is already being seen.

Everything comes from data the system already holds; nothing is invented. Sentences are built from rules and templates,
never from free-text AI, so every line can be traced to a record. De-identified: no names or phone numbers.
"""
import frappe
from frappe import _
from frappe.utils import add_days, cint, getdate, now_datetime, nowdate

from surveillance.events import UNCLASSIFIED, _check_access

RECENT_DAYS = 14      # other reports and events in the area
HISTORY_DAYS = 90     # earlier events of the same disease in the area
FACILITY_DAYS = 28    # MOH 505 arrives weekly and late, so look back a month
CLOSED_STATUS = "Closed"
SIGNAL, EVENT, WEEKLY = "Surveillance Signal", "Surveillance Event", "Weekly Count"
SHORT = {"cbs": "CBS platform", "field": "Case Reports", "facility": "facility records"}
SHOWN_ITEMS = 6       # event links shown per line
MIN_SHARED_SIGNS = 2  # unclassified reports count as similar when they share this many reported signs


def _plural(n, one, many=None):
	return f"{n} {one if n == 1 else (many or one + 's')}"


def _kind(e):
	"""confirmed / discarded / open, for one event."""
	if e.get("status") == CLOSED_STATUS and e.get("outcome") == "Discarded":
		return "discarded"
	if e.get("status") in ("Confirmed", "Escalated") or (e.get("status") == CLOSED_STATUS and e.get("outcome") == "Responded"):
		return "confirmed"
	return "open"


def _status_words(kinds):
	bits = []
	for k, word in (("confirmed", "confirmed"), ("open", "still open"), ("discarded", "discarded")):
		n = kinds.count(k)
		if n:
			bits.append(f"{n} {word}")
	return ", ".join(bits)


def _join(parts):
	parts = [p for p in parts if p]
	return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1] if parts else ""


# ---------- where else is this signal showing up? ----------

def _event_info(names):
	if not names:
		return {}
	return {e.name: e for e in frappe.get_all(EVENT, filters={"name": ["in", list(names)]}, fields=["name", "status", "outcome", "title"])}


def _recent_signals(doc, disease):
	"""Signals of this disease in this sub-county in the last RECENT_DAYS, split into 'on this event' and 'elsewhere'."""
	if not disease or disease == UNCLASSIFIED or not doc.sub_county:
		return [], []
	rows = frappe.get_all(SIGNAL, filters={"disease": disease, "sub_county": doc.sub_county,
		"signal_date": [">=", add_days(now_datetime(), -RECENT_DAYS)]}, limit_page_length=0,
		fields=["name", "source", "ref", "event", "signal_date"])
	return [r for r in rows if r.event == doc.name], [r for r in rows if r.event != doc.name]


def _items(signals, info):
	"""One link per other event (several signals can sit on one event), newest first."""
	by_event = {}
	for s in sorted(signals, key=lambda x: str(x.signal_date), reverse=True):
		if not s.event:
			continue
		it = by_event.setdefault(s.event, {"id": s.event, "refs": [], "kind": _kind(info.get(s.event) or {}),
			"status": (info.get(s.event) or {}).get("status") or ""})
		it["refs"].append(s.ref)
	return list(by_event.values())


def _count_lane(doc, disease, days):
	"""Facility counts for this disease and sub-county from the weekly facility files (MOH 505) or, once connected, EMR:
	(cases, deaths, latest week, any data in the window, any data ever). EMR is preferred when it has data."""
	ever = bool(frappe.db.exists(WEEKLY, {"source": ["in", ["EMR", "IDSR"]]}))
	for source in ("EMR", "IDSR"):
		flt = {"source": source, "sub_county": doc.sub_county, "week_start": [">=", add_days(nowdate(), -days)]}
		if not frappe.db.count(WEEKLY, flt):
			continue
		rows = frappe.get_all(WEEKLY, filters={**flt, "disease": disease}, fields=["week_start", "signals", "deaths"], limit_page_length=0)
		cases = sum(cint(r.signals) for r in rows)
		deaths = sum(cint(r.deaths) for r in rows)
		latest = max((r.week_start for r in rows if cint(r.signals)), default=None)
		return cases, deaths, latest, True, ever
	return 0, 0, None, False, ever


def _fmt(d):
	return getdate(d).strftime("%-d %b")


def _lane_text(key, place, name, on_event, others, cases=0, deaths=0, latest=None, any_data=False, who=""):
	"""One plain sentence and a state (seen / none) for one platform."""
	if key == "facility":
		weeks = FACILITY_DAYS // 7
		if cases:
			t = f"Facilities in {place} reported {_plural(cases, 'case')} of {name} in the last {weeks} weeks (latest week from {_fmt(latest)})"
			t += f", with {_plural(deaths, 'death')}." if deaths else "."
			return "seen", t
		if any_data:
			return "none", f"Facilities in {place} reported no cases of {name} in the last {weeks} weeks."
		return "none", (f"No facility data for {place} in the last {weeks} weeks. Facility data arrives weekly and late, "
			"so this does not rule the event out.")
	bits = []
	if on_event:
		bits.append(f"{_plural(len(on_event), 'report')} on this event.")
	if others:
		words = _status_words([i["kind"] for i in others])
		bits.append(f"{_plural(len(others), 'other event')} of {name} in {place} in the last {RECENT_DAYS} days" + (f" ({words})." if words else "."))
	if bits:
		return "seen", " ".join(bits)
	return "none", f"Nothing from {who} for {name} in {place} in the last {RECENT_DAYS} days."


def _field_label(doc):
	"""'Case Report · WhatsApp': the exact channel(s) this event's reports came in on."""
	from surveillance.events import _channels_for
	chans = [c for c in _channels_for([doc.name]).get(doc.name, []) if c not in ("CBS", "Field report")]
	return "Case Report · " + (" / ".join(chans) if chans else "Web, Mobile, WhatsApp")


def _lanes(doc, disease, name):
	"""The platforms, each with a state, a sentence and links to the events behind it."""
	on_event, elsewhere = _recent_signals(doc, disease)
	info = _event_info({s.event for s in elsewhere if s.event})
	place = doc.sub_county or "this area"
	lanes = []
	for key, source, label, who in (("cbs", "CBS", "CBS platform", "the CBS platform"),
			("field", "Field", _field_label(doc), "Case Reports")):
		mine_on = [s for s in on_event if s.source == source]
		items = _items([s for s in elsewhere if s.source == source], info)
		state, text = _lane_text(key, place, name, mine_on, items, who=who)
		lanes.append({"key": key, "label": label, "short": "CBS platform" if key == "cbs" else label, "state": state, "text": text, "items": items[:SHOWN_ITEMS]})
	cases, deaths, latest, any_data, ever = _count_lane(doc, disease, FACILITY_DAYS)
	emr_items = _items([s for s in elsewhere if s.source == "EMR"], info)
	if not (ever or emr_items):
		lanes.append({"key": "facility", "label": "Facility records (EMR)", "short": SHORT["facility"], "state": "off", "items": [],
			"text": "Nothing connected yet. Weekly facility files and EMR visits will show here once they arrive."})
		return lanes
	state, text = _lane_text("facility", place, name, [], [], cases, deaths, latest, any_data)
	if emr_items:
		state, text = "seen", (text + " " if state == "seen" else "") + f"{_plural(len(emr_items), 'event')} from facility visits."
	lanes.append({"key": "facility", "label": "Facility records (EMR)", "short": SHORT["facility"], "state": state, "text": text, "items": emr_items[:SHOWN_ITEMS]})
	return lanes


def _verdict(lanes):
	connected = [l for l in lanes if l["state"] != "off"]
	seen = [l for l in connected if l["state"] == "seen"]
	if not connected:
		return None
	text = f"Seen by {len(seen)} of {len(connected)} connected sources"
	text += f": {_join([l['short'] for l in seen])}." if seen else "."
	return {"seen": len(seen), "of": len(connected), "text": text}


def _same_level(lanes):
	kinds = [i["kind"] for l in lanes for i in l["items"]]
	return 2 if "confirmed" in kinds else 1 if kinds else 0


def _history_point(doc):
	"""Earlier confirmed events of this disease in this sub-county (beyond the last RECENT_DAYS days)."""
	if not doc.disease or not doc.sub_county or doc.disease == UNCLASSIFIED:
		return None
	rows = frappe.get_all(EVENT, filters={"disease": doc.disease, "sub_county": doc.sub_county, "name": ["!=", doc.name],
		"first_reported": [">=", add_days(now_datetime(), -HISTORY_DAYS)]}, limit_page_length=0,
		fields=["name", "status", "outcome", "last_reported", "first_reported"])
	cut = add_days(now_datetime(), -RECENT_DAYS)
	older = [r for r in rows if (r.last_reported or r.first_reported) < cut and _kind(r) == "confirmed"]
	if not older:
		return None
	n = len(older)
	name = doc.disease_name or "this disease"
	return f"{_plural(n, 'earlier event')} of {name} {'was' if n == 1 else 'were'} confirmed in {doc.sub_county} in the last {HISTORY_DAYS} days."


# ---------- sentences ----------

def _related_open(doc):
	"""Open events of the same disease and sub-county close in time: the ones the Review and merge box compares."""
	from surveillance.events import OPEN, related_events
	from surveillance.health_units import visible_events
	if doc.status not in OPEN:
		return []
	rel = related_events(doc.disease, doc.sub_county, doc.last_reported, exclude=doc.name)
	vis = visible_events()
	return [r for r in rel if vis is None or r.get("id") in vis]


def _reports_points(doc, related=()):
	pts = []
	n = cint(doc.reports)
	if n > 1:
		pts.append({"lead": "Reports", "text": f"{n} separate reports point to this event."})
	elif n == 1:
		pts.append({"lead": "Reports", "text": "One report so far; a second independent report would make it more likely to be real."})
	if related:
		note = (f"{_plural(len(related), 'other event')} nearby ({', '.join(r['id'] for r in related)}) may be the same outbreak: "
			f"use Review and merge above to compare {'it' if len(related) == 1 else 'them'}.")
		line = {"lead": "Reports", "text": (pts[0]["text"] + " " if pts else "") + note,
			"items": [{"id": r["id"], "kind": "open", "status": r["status"]} for r in related][:SHOWN_ITEMS]}
		pts[0:1] = [line]
	if cint(doc.deaths):
		pts.append({"lead": "Deaths", "text": f"{_plural(cint(doc.deaths), 'death')} reported."})
	return pts


def _context_points(doc, disease=None):
	"""What the local context and population say about this disease, from Context Data."""
	from surveillance import context as ctx_mod
	if not doc.sub_county:
		return [], 0
	sc = ctx_mod.resolve_sub_county(doc.sub_county, doc.county)
	if not sc:
		return [], 0
	disease = disease if disease is not None else (doc.disease if doc.disease != UNCLASSIFIED else None)
	ctx = ctx_mod._context(sc, cint(doc.people) or None, disease)
	pts, supports = [], 0
	rows = ctx.get("rows") or []
	for r in rows:
		if r.get("mark") == "supports":
			supports += 1
			pts.append({"lead": r["factor"], "text": f"{str(r.get('headline') or '').rstrip('.')}. {str(r.get('means') or '').rstrip('.')}."})
	for r in rows:
		# a holiday near this date is shown but is not evidence the event is real, so it never counts as "supports"
		if r.get("key") == "holidays" and r.get("mark") == "check":
			pts.append({"lead": r["factor"], "text": f"{str(r.get('headline') or '').rstrip('.')}. {str(r.get('means') or '').rstrip('.')}."})
	pop = ctx.get("population") or {}
	if pop.get("population"):
		line = f"About {pop['population']:,} people ({pop.get('source')}, as of {pop.get('asOf')})."
		if pop.get("per10k") is not None and cint(doc.people) and pop.get("proportionText"):
			line += f" {pop['proportionText']}."
		pts.append({"lead": f"Population of {doc.sub_county}", "text": line})
	return pts, supports


def _drivers_sentence(risk):
	parts = [p for p in sorted((risk or {}).get("parts") or [], key=lambda p: -p["points"]) if p["points"]][:3]
	if not parts:
		return ""
	fmt = lambda v: f"{v:.1f}" if v % 1 else f"{int(v)}"
	return "Biggest reasons for the score: " + _join([f"{p['label'].lower()} ({fmt(p['points'])} of {fmt(p['max'])})" for p in parts]) + "."


def _summary(doc, risk, lanes, level, supports, disease_unknown):
	r_level, score = (risk or {}).get("level"), (risk or {}).get("score")
	bits = []
	if score is not None:
		bits.append(f"{r_level} risk (score {score}).")
	if not disease_unknown:
		name = doc.disease_name or (doc.title or "this disease").split(" · ")[0]
		bits.append(f"Reported as {name}" + (f" in {doc.sub_county}." if doc.sub_county else "."))
	else:
		bits.append("The disease has not been chosen yet, so these are suggestions from the reported signs.")
	reasons = []
	if cint(doc.reports) > 1:
		reasons.append(f"{cint(doc.reports)} reports")
	if cint(doc.deaths):
		reasons.append(_plural(cint(doc.deaths), "death"))
	others = [l for l in lanes if l["state"] == "seen" and (l["items"] or l["key"] == "facility")]
	if others:
		reasons.append(f"the same disease also showing in {_join([l['short'] for l in others])}")
	if level == 2:
		reasons.append("a confirmed event of the same disease nearby")
	if reasons:
		bits.append("What makes it more likely to be real: " + ", ".join(reasons) + ".")
	elif not doc.get("linked_alert") and not disease_unknown:
		bits.append("Nothing in the data yet strongly supports or rules out this event, so verification matters.")
	action = (risk or {}).get("action")
	if action:
		bits.append(f"Suggested action: {action}.")
	return " ".join(bits)


# ---------- no disease chosen yet ----------

def _report_signs(doc):
	"""Signs, age group and animal exposure from the field report(s) behind this event."""
	refs = frappe.get_all(SIGNAL, filters={"event": doc.name, "source": "Field"}, pluck="ref", limit_page_length=0)
	have, absent, age, exposure = set(), set(), None, None
	for ref in refs:
		if not frappe.db.exists("Case Report", ref):
			continue
		cr = frappe.get_doc("Case Report", ref)
		from surveillance.case_definitions import absent_of
		have |= {r.symptom for r in cr.symptoms if r.symptom}
		absent |= set(absent_of(cr))
		age = age or cr.get("age_groups") or cr.get("age_group")
		exposure = exposure or cr.get("animal_exposure")
	return have, absent, age, exposure


def _suggestions(doc):
	"""Diseases to consider from the reported signs (case definitions, never AI), each with where it is already being seen."""
	from surveillance.case_definitions import _labels, classify_detailed, get_definitions, possible_matches, with_outbreak_ages
	have, absent, age, exposure = _report_signs(doc)
	if not have:
		return [], "No signs are recorded on this report yet, so no disease can be suggested."
	labels = _labels()
	defs, _widened = with_outbreak_ages(get_definitions(), doc.get("sub_county"))
	sym = lambda ids: _join(sorted(labels["symptom"].get(i, i) for i in ids))
	out = []
	for d in classify_detailed(have, age, exposure, defs):
		out.append((d["disease"], "matches", f"The reported signs ({sym(have & (d['required_symptoms'] | d['any_of_symptoms'])) or 'see the report'}) meet the case definition."))
	for p in possible_matches(have, age, exposure, defs, labels, absent, include_ruled_out=True):
		text = f"Possible: reported {_join(p['found'])}." + (f" Ask about {_join(p['ask'][:3])}." if p["ask"] else "")
		if p["ruled_out"]:
			text += f" Less likely: {_join(p['ruled_out'])} answered No."
		out.append((p["defn"]["disease"], "possible", text))
	result = []
	for disease, kind, text in out[:4]:
		name = labels["disease"].get(disease, disease)
		lanes = _lanes(doc, disease, name)
		seen = [l for l in lanes if l["state"] == "seen"]
		where = (f"Already being seen in {_join([l['short'] for l in seen])}." if seen
			else f"Not seen elsewhere in {doc.sub_county or 'this area'} yet.")
		result.append({"disease": disease, "name": name, "kind": kind, "text": text, "where": where,
			"items": [i for l in lanes for i in l["items"]][:SHOWN_ITEMS],
			"caseDefinition": frappe.db.get_value("Case Definition", {"disease": disease, "enabled": 1}, "name") or ""})
	return result, ""


@frappe.whitelist()
def get_event_assessment(event):
	"""The 'Is this likely to be real?' box for one event. Not for CHAs (no risk score or disease on their event page)."""
	from surveillance.capabilities import require_capability
	from surveillance.events import VIEW
	from surveillance.investigation import viewer_is_cha
	from surveillance.risk import shape
	require_capability(VIEW)
	if viewer_is_cha():
		return None
	doc = frappe.get_doc(EVENT, event)
	_check_access(doc)
	risk = shape(doc)
	unknown = not doc.disease or doc.disease == UNCLASSIFIED
	name = doc.disease_name or doc.disease
	suggestions, no_suggestion = ([], "")
	lanes = [] if unknown else _lanes(doc, doc.disease, name)
	if unknown:
		suggestions, no_suggestion = _suggestions(doc)
	level = _same_level(lanes)
	top = suggestions[0]["disease"] if len(suggestions) == 1 or (suggestions and suggestions[0]["kind"] == "matches") else None
	context_pts, supports = _context_points(doc, top if unknown else None)
	points = _reports_points(doc, _related_open(doc))
	hist = _history_point(doc)
	if hist:
		points.append({"lead": "History", "text": hist})
	points += context_pts
	drivers = _drivers_sentence(risk)
	return {
		"summary": _summary(doc, risk, lanes, level, supports, unknown),
		"risk": {"score": risk["score"], "level": risk["level"], "action": risk.get("action")} if risk else None,
		"driverText": drivers,
		"verdict": _verdict(lanes) if lanes else None,
		"lanes": lanes,
		"points": points,
		"suggestions": suggestions,
		"noSuggestion": no_suggestion,
		"note": "Built from the risk score, other platforms, Context Data and other events in the system. It supports your decision; it does not make it.",
	}
