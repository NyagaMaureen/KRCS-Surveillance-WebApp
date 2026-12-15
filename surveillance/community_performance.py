"""Community surveillance performance (KRCS UAT, 8 Dec 2026): how well the community reporting network performs, not only
how many signals came in. Shown as its own tab on the dashboard.

Indicators come from the KRCS UAT list, Allan's EBS visualization guide, the NoRC / IFRC CBS indicators and the CBS
"data for decision making" training. Definitions used here (agreed defaults, to be validated by KRCS / MOH):

  Community signal   a Community Signal report (mobile, web, WhatsApp) or a signal from the CBS platform (USSD).
                     Facility signals are left out of the performance indicators and only used to tell who detected first.
  True signal        its event passed verification and was not discarded (Verified, Investigating, Confirmed, Escalated or Closed).
  False signal       its event was discarded at verification.
  Pending            its event is still New, or it is not in an event yet. Neither true nor false, so left out of accuracy.
  Accuracy           true / (true + false)                                      target 80%
  Verified in 24 h   events whose verification started within 24 h of the event being created; events not started and
                     already past 24 h count as late; events still inside 24 h are not counted yet.     target 80%
  Escalated          events escalated to the health authorities; "in 24 h" is from the event being created.
  Confirmation rate  signals whose event was confirmed / true signals
  Investigation      events with a decision (Confirmed, Escalated or Closed, not discarded) / events past verification
  Referral and follow-up completion   event tasks of that type that are Done / all of that type, for these events

Signals are reports, not cases. Nothing here is added to facility case counts.
Not measured yet (shown as such on the tab): reporting completeness and active-CHV coverage with zero reports,
villages reporting, reporting errors.
All filters, scope and active-disease rules are those of the other dashboard tabs (hq_dashboard).
"""
import frappe
from frappe.utils import add_days, get_datetime, getdate, now_datetime

from surveillance import hq_dashboard as hq

TARGET_PCT = 80      # accuracy and timeliness targets (CBS default; no global standard)
TARGET_HOURS = 24
PAST_VERIFICATION = ["Verified", "Investigating", "Confirmed", "Escalated", "Closed"]
DECIDED = ["Confirmed", "Escalated", "Closed"]
CHANNEL_LABEL = {"CBS": "USSD (CBS)", "Mobile": "Mobile app", "Web": "Web", "WhatsApp": "WhatsApp", "EMR": "EMR (facility)"}


def _pct(n, d):
	return round(n * 100.0 / d, 1) if d else None


def _is_community(r):
	return r["type"] == "Community Signal"


def _verdict(ev):
	"""true / false / pending, from the signal's event."""
	if not ev:
		return "pending"
	if ev.status == "Closed" and ev.outcome == "Discarded":
		return "false"
	if ev.status in PAST_VERIFICATION:
		return "true"
	return "pending"


def _confirmed(ev):
	return bool(ev) and (ev.status == "Confirmed" or (ev.status == "Closed" and ev.outcome == "Responded"))


def _events(names):
	if not names:
		return {}
	rows = frappe.get_all("Surveillance Event", filters={"name": ["in", list(names)]}, limit_page_length=0,
		fields=["name", "creation", "status", "outcome", "decision", "decided_on"])
	return {e.name: e for e in rows}


def _week_start(d):
	d = getdate(d)
	return add_days(d, -d.weekday())


def _week_label(d):
	return getdate(d).strftime("%d %b").lstrip("0")


def _chps(f):
	"""Active CHP and CHV accounts in scope: the denominator for reporting coverage. Inactive and suspended accounts are left out
	(CBS deck: resigned volunteers must not be in the denominator). With a region or sub-county filter, only CHPs working there."""
	from surveillance.health_units import CHP_ROLES   # CHPs and CHVs
	users = frappe.get_all("Has Role", filters={"role": ["in", list(CHP_ROLES)], "parenttype": "User"}, pluck="parent")
	if not users:
		return []
	meta = frappe.get_meta("User")
	fields = ["name"] + (["account_status"] if meta.has_field("account_status") else [])
	rows = frappe.get_all("User", filters={"name": ["in", list(set(users))], "enabled": 1}, fields=fields, limit_page_length=0)
	rows = [u for u in rows if (u.get("account_status") or "Active") == "Active"]
	if f.sub_county or f.region:
		from surveillance.user_scope import user_sub_counties
		subs = hq._sub_names()
		keep = []
		for u in rows:
			areas = [subs[i] for i in user_sub_counties(u.name) if i in subs]
			if any((not f.sub_county or (a.sub_county_name or "").strip().lower() == f.sub_county)
					and (not f.region or a.region == f.region) for a in areas):
				keep.append(u.name)
		return keep
	return [u.name for u in rows]


PERMISSION = "view_community_performance"   # ticked per role in Roles & Permissions (KRCS, 14 Dec 2026)


@frappe.whitelist()
def get_community_performance(region=None, sub_county=None, from_date=None, to_date=None, channel=None, status=None, category=None):
	from surveillance.capabilities import require_capability
	hq._require_dashboard()
	require_capability(PERMISSION)
	return compute(hq._f(region, sub_county, from_date, to_date, channel, status, category))


def compute(f):
	"""All the numbers of the tab, for filters f (hq_dashboard._f). Also used by Monitoring Report R41."""
	dis = hq._diseases()
	rows = hq._signals(f, dis, ignore_channel=True)   # the channel chart shows every channel; the filter narrows the rest
	all_rows = rows
	if f.channel:
		rows = [r for r in rows if r["channel"] == f.channel]
	community = [r for r in rows if _is_community(r)]
	events = _events({r["event"] for r in all_rows if r.get("event")})

	# ---- signals: true, false, pending ----
	verdicts = [_verdict(events.get(r["event"])) for r in community]
	n_total = len(community)
	n_true, n_false = verdicts.count("true"), verdicts.count("false")
	n_pending = verdicts.count("pending")
	accuracy = _pct(n_true, n_true + n_false)
	n_confirmed = sum(1 for r, v in zip(community, verdicts) if v == "true" and _confirmed(events.get(r["event"])))
	confirm_rate = _pct(n_confirmed, n_true)

	# ---- events made by these community signals ----
	ev_ids = {r["event"] for r in community if r.get("event")}
	evs = [events[i] for i in ev_ids if i in events]
	past = [e for e in evs if e.status in PAST_VERIFICATION and not (e.status == "Closed" and e.outcome == "Discarded")]
	decided = [e for e in past if e.status in DECIDED]
	investigation = _pct(len(decided), len(past))
	escalated = [e for e in evs if e.status == "Escalated" or e.decision == "Escalated"]

	# ---- timeliness: verification started within 24 hours ----
	from surveillance import analytics
	acts = analytics._actions(evs)
	now = now_datetime()
	on_time, late, per_week = 0, 0, {}
	for e in evs:
		h = analytics._hours_to_verify(e, acts)
		if h is None:
			if (now - get_datetime(e.creation)).total_seconds() / 3600 <= TARGET_HOURS or e.status != "New":
				continue   # still inside the 24 hours, or no verification step to time
			ok = False
		else:
			ok = h <= TARGET_HOURS
		on_time += ok
		late += not ok
		w = per_week.setdefault(_week_start(e.creation), [0, 0])
		w[0] += ok
		w[1] += 1
	verified_24 = _pct(on_time, on_time + late)
	esc_24 = _pct(sum(1 for e in escalated if e.decided_on and
		(get_datetime(e.decided_on) - get_datetime(e.creation)).total_seconds() <= TARGET_HOURS * 3600), len(escalated))

	# ---- tasks: referral and follow-up completion ----
	def done_rate(task_type):
		if not ev_ids:
			return None, 0
		t = frappe.get_all("Event Task", filters={"event": ["in", list(ev_ids)], "task_type": task_type}, fields=["status"], limit_page_length=0)
		return _pct(sum(1 for x in t if x.status == "Done"), len(t)), len(t)
	referral, n_ref = done_rate("Referral")
	follow, n_fol = done_rate("Follow-up")

	# ---- reporting network (signals only until zero reporting exists) ----
	chps = _chps(f)
	reporters = set()
	if chps:
		reporters = set(frappe.get_all("Case Report", filters={"creation": ["between", [f.start, f.end]], "reported_by": ["in", chps],
			"signal_type": "Community Signal"}, pluck="reported_by"))
	reporters_pct = _pct(len(reporters), len(chps))
	from surveillance import zero_reports
	zr = zero_reports.reporting(f, chps)   # case or zero reports on our channels, plus the CBS (USSD) numbers

	# ---- who detected first, community or facility (all signals of those events) ----
	first = {}
	for r in sorted(all_rows, key=lambda x: str(x["at"])):
		if r.get("event") and r["event"] not in first:
			first[r["event"]] = r["type"]
	community_first = sum(1 for t in first.values() if t == "Community Signal")
	facility_first = sum(1 for t in first.values() if t == "Facility Signal")
	first_wk = {}
	for ev_id, t in first.items():
		if ev_id in events:
			w = first_wk.setdefault(_week_start(events[ev_id].creation), [0, 0])
			w[0 if t == "Community Signal" else 1] += 1
	first_weeks = sorted(first_wk)

	# ---- charts ----
	weeks = sorted({_week_start(r["at"]) for r in community} | set(per_week))
	wk_true, wk_false, wk_pend = {}, {}, {}
	for r, v in zip(community, verdicts):
		w = _week_start(r["at"])
		bucket = {"true": wk_true, "false": wk_false, "pending": wk_pend}[v]
		bucket[w] = bucket.get(w, 0) + 1
	by_channel = {}
	for r in all_rows:
		if _is_community(r):
			by_channel[r["channel"]] = by_channel.get(r["channel"], 0) + 1
	order = [c for c in ["CBS", "WhatsApp", "Mobile", "Web"] if c in by_channel] + [c for c in by_channel if c not in ("CBS", "WhatsApp", "Mobile", "Web")]

	areas = {}
	for r, v in zip(community, verdicts):
		a = areas.setdefault(r["subCounty"] or "Not recorded", {"signals": 0, "true": 0, "false": 0, "pending": 0})
		a["signals"] += 1
		a[v] += 1
	by_area = [{"area": k, "signals": v["signals"], "true": v["true"], "false": v["false"], "pending": v["pending"],
		"accuracy": _pct(v["true"], v["true"] + v["false"])} for k, v in areas.items()]
	by_area.sort(key=lambda x: (-x["signals"], x["area"]))

	# ---- reports from community members on WhatsApp (people who are not registered health workers) ----
	from surveillance.reporter_type import community_account
	account = community_account()
	n_wa_community = sum(1 for r in rows if account and r["channel"] == "WhatsApp" and r.get("by") == account)
	n_wa = sum(1 for r in rows if r["channel"] == "WhatsApp")
	wa_note = (f"{_pct(n_wa_community, n_wa)}% of {n_wa} WhatsApp reports" if n_wa else "No WhatsApp reports in this period") \
		if account else "Set the Community Reporter Account in WhatsApp Settings"

	# eight headline cards; the rest are listed in "More measures" lower on the page (KRCS 15 Dec 2026)
	cards = [
		hq._card("signals", "Community signals", n_total, "Reports, not cases"),
		hq._card("wa_community", "WhatsApp reports from community members", n_wa_community, wa_note),
		hq._card("accuracy", "Accuracy", f"{accuracy}%" if accuracy is not None else "—", f"{n_true} true, {n_false} false. Target {TARGET_PCT}%"),
		hq._card("verified24", "Verified in 24 hours", f"{verified_24}%" if verified_24 is not None else "—", f"Target {TARGET_PCT}%"),
		hq._card("confirm", "Confirmation rate", f"{confirm_rate}%" if confirm_rate is not None else "—", f"{n_confirmed} of {n_true} true signals"),
		hq._card("investigation", "Investigation completion", f"{investigation}%" if investigation is not None else "—", f"{len(decided)} of {len(past)} events decided"),
	]
	details = [
		{"label": "True signals", "value": n_true, "note": "Verified, not discarded"},
		{"label": "False signals", "value": n_false, "note": "Discarded at verification"},
		{"label": "CHPs and CHVs who sent a case signal", "value": f"{len(reporters)} of {len(chps)}", "note": "In this period, case signals only"},
	]
	if zr:
		cards.append(hq._card("reported_week", "CHPs and CHVs reported this week", f"{zr['reported']} of {zr['total']}",
			f"Case or zero report, week of {zr['weekLabel']}"))
		if zr["units"]:
			cards.append(hq._card("chu_week", "Units reporting this week", f"{zr['units']['reporting']} of {zr['units']['total']}",
				"Community health units with a reporting worker"))
		cbs = zr["cbs"]
		details.append({"label": "USSD reporters (CBS)", "value": cbs["ussdReporters"] if cbs and cbs["ussdReporters"] is not None else "—",
			"note": f"Counted from CBS reports, week of {zr['weekLabel']}" if cbs else "Not pulled from CBS yet"})
	else:
		cards.append(hq._card("chps", "CHPs and CHVs who sent signals", f"{len(reporters)} of {len(chps)}", "Case signals only"))
	return {
		"waCommunity": {"count": n_wa_community, "whatsapp": n_wa},
		"cards": cards,
		"targets": {"percent": TARGET_PCT, "hours": TARGET_HOURS},
		"accuracyWeekly": {"labels": [_week_label(w) for w in weeks], "true": [wk_true.get(w, 0) for w in weeks],
			"false": [wk_false.get(w, 0) for w in weeks], "pending": [wk_pend.get(w, 0) for w in weeks]},
		"timelinessWeekly": {"labels": [_week_label(w) for w in weeks],
			"percent": [_pct(per_week[w][0], per_week[w][1]) if w in per_week else None for w in weeks],
			"target": TARGET_PCT, "onTime": on_time, "late": late},
		"channels": {"labels": [CHANNEL_LABEL.get(c, c) for c in order], "data": [by_channel[c] for c in order]},
		"detectedFirst": {"labels": ["Community", "Facility"], "data": [community_first, facility_first]},
		"detectedFirstWeekly": {"labels": [_week_label(w) for w in first_weeks], "community": [first_wk[w][0] for w in first_weeks],
			"facility": [first_wk[w][1] for w in first_weeks]},
		"byArea": by_area[:12],
		"actions": [
			{"label": "Signals escalated to the health authorities", "value": len(escalated),
				"note": f"{esc_24}% within 24 hours of the event being created" if esc_24 is not None else "None escalated in this period"},
			{"label": "Referral completion", "value": f"{referral}%" if referral is not None else "—", "note": f"{n_ref} referral tasks"},
			{"label": "Follow-up completion", "value": f"{follow}%" if follow is not None else "—", "note": f"{n_fol} follow-up tasks"},
		],
		"reportingCoverage": {"reporters": len(reporters), "chps": len(chps), "percent": reporters_pct},
		"zeroReporting": zr,
		"details": details,
	}
