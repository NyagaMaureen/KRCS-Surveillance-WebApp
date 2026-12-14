"""Is this likely to be real? (Elizabeth, 14 Dec 2026)

A short box at the top of the event page that helps an officer decide while verifying: how risky it looks and why,
the local context and population, and whether there have been other cases in the area. Everything comes from data the
system already holds (risk score, Context Data, other events and signals); nothing is invented. The paragraph is built
from rules and templates, never from free-text AI, so every sentence can be traced to a record.
"""
import frappe
from frappe import _
from frappe.utils import add_days, cint, get_datetime, now_datetime

from surveillance.events import UNCLASSIFIED, _check_access

RECENT_DAYS = 14      # other events and signals in the area
HISTORY_DAYS = 90     # earlier events of the same disease in the area
CLOSED_STATUS = "Closed"


def _plural(n, one, many=None):
	return f"{n} {one if n == 1 else (many or one + 's')}"


def _earlier_events(doc):
	"""Other events of the same disease in the same sub-county: this fortnight, and earlier this quarter."""
	if not doc.disease or not doc.sub_county or doc.disease == UNCLASSIFIED:
		return [], []
	rows = frappe.get_all("Surveillance Event", filters={"disease": doc.disease, "sub_county": doc.sub_county, "name": ["!=", doc.name],
		"first_reported": [">=", add_days(now_datetime(), -HISTORY_DAYS)]}, limit_page_length=0,
		fields=["name", "status", "outcome", "first_reported", "last_reported", "reports", "people"])
	cut = add_days(now_datetime(), -RECENT_DAYS)
	recent = [r for r in rows if get_datetime(r.last_reported or r.first_reported) >= cut]
	return recent, rows


def _kind(e):
	"""confirmed / discarded / open, for one other event."""
	if e.status == CLOSED_STATUS and e.outcome == "Discarded":
		return "discarded"
	if e.status == "Confirmed" or e.status == "Escalated" or (e.status == CLOSED_STATUS and e.outcome == "Responded"):
		return "confirmed"
	return "open"


def _same_area_points(doc):
	recent, quarter = _earlier_events(doc)
	place = doc.sub_county or "this area"
	points, level = [], 0
	if not doc.disease or doc.disease == UNCLASSIFIED or not doc.sub_county:
		return ["The disease is not known yet, so cases cannot be compared with other events in the area."], 0
	kinds = [_kind(e) for e in recent]
	if recent:
		bits = []
		for k, word in (("confirmed", "confirmed"), ("open", "still open"), ("discarded", "discarded")):
			n = kinds.count(k)
			if n:
				bits.append(f"{n} {word}")
		points.append(f"{_plural(len(recent), 'other event')} of the same disease in {place} in the last {RECENT_DAYS} days ({', '.join(bits)}).")
		level = 2 if "confirmed" in kinds else 1
	else:
		points.append(f"No other events of the same disease in {place} in the last {RECENT_DAYS} days.")
	older = [e for e in quarter if e not in recent]
	confirmed_before = [e for e in older if _kind(e) == "confirmed"]
	if confirmed_before:
		points.append(f"{_plural(len(confirmed_before), 'earlier event')} of this disease {'was' if len(confirmed_before) == 1 else 'were'} confirmed in {place} in the last {HISTORY_DAYS} days.")
		level = max(level, 1)
	# a different disease with the same symptoms is not counted here; only the same disease and place
	return points, level


def _reports_points(doc):
	pts = []
	n = cint(doc.reports)
	if n > 1:
		pts.append(f"{n} separate reports point to this event.")
	elif n == 1:
		pts.append("One report so far; a second independent report would make it more likely to be real.")
	if cint(doc.deaths):
		pts.append(f"{_plural(cint(doc.deaths), 'death')} reported.")
	return pts


def _context_points(doc):
	"""What the local context and population say about this disease, from Context Data."""
	from surveillance import context as ctx_mod
	if not doc.sub_county:
		return [], None
	sc = ctx_mod.resolve_sub_county(doc.sub_county, doc.county)
	if not sc:
		return [], None
	ctx = ctx_mod._context(sc, cint(doc.people) or None, doc.disease if doc.disease != UNCLASSIFIED else None)
	pts, supports = [], 0
	for r in ctx.get("rows") or []:
		if r.get("mark") == "supports":
			supports += 1
			pts.append(f"{r['factor']}: {str(r.get('headline') or '').rstrip('.')}. {str(r.get('means') or '').rstrip('.')}.")
	pop = ctx.get("population") or {}
	if pop.get("population"):
		line = f"Population of {doc.sub_county}: about {pop['population']:,} ({pop.get('source')}, as of {pop.get('asOf')})."
		if pop.get("per10k") is not None and cint(doc.people):
			line += f" {pop['proportionText']}." if pop.get("proportionText") else ""
		pts.append(line)
	if not pts:
		pts.append("No local context is recorded that relates to this disease.")
	return pts, supports


def _summary(doc, risk, same_level, supports, earlier_recent):
	level = (risk or {}).get("level")
	score = (risk or {}).get("score")
	bits = []
	if score is not None:
		bits.append(f"{level} risk (score {score}).")
	if doc.disease and doc.disease != UNCLASSIFIED:
		name = doc.disease_name or (doc.title or "this disease").split(" · ")[0]
		bits.append(f"Reported as {name}" + (f" in {doc.sub_county}." if doc.sub_county else "."))
	reasons = []
	if cint(doc.reports) > 1:
		reasons.append(f"{cint(doc.reports)} reports")
	if cint(doc.deaths):
		reasons.append(f"{_plural(cint(doc.deaths), 'death')}")
	if same_level == 2:
		reasons.append("a confirmed event of the same disease nearby")
	elif same_level == 1:
		reasons.append("other events of the same disease nearby")
	if supports:
		reasons.append("local conditions that favour this disease")
	# an Epi Trends alert is shown in the banner above, so it is not repeated here
	if reasons:
		bits.append("What makes it more likely to be real: " + ", ".join(reasons) + ".")
	elif not doc.get("linked_alert"):
		bits.append("Nothing in the data yet strongly supports or rules out this event, so verification matters.")
	action = (risk or {}).get("action")
	if action:
		bits.append(f"Suggested action: {action}.")
	return " ".join(bits)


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
	doc = frappe.get_doc("Surveillance Event", event)
	_check_access(doc)
	risk = shape(doc)
	same, same_level = _same_area_points(doc)
	context_pts, supports = _context_points(doc)
	drivers = []
	if risk:
		drivers = [{"label": p["label"], "points": p["points"], "max": p["max"], "why": str(p.get("why") or "")}
			for p in sorted(risk.get("parts") or [], key=lambda p: -p["points"]) if p["points"]][:3]
	recent, _ = _earlier_events(doc)
	return {
		"summary": _summary(doc, risk, same_level, supports, recent),
		"risk": {"score": risk["score"], "level": risk["level"], "action": risk.get("action")} if risk else None,
		"drivers": drivers,
		"sections": [
			{"title": "Reports on this event", "points": _reports_points(doc)},
			{"title": "Other cases in the area", "points": same},
			{"title": "Local context and population", "points": context_pts},
		],
		"note": "Built from the risk score, Context Data and other events in the system. It supports your decision; it does not make it.",
	}
