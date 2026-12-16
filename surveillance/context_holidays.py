"""Holidays and gatherings as context for decision support (KRCS 15 Dec 2026).

Configurable in Context Data > Holidays: public holidays, religious observances, school holidays or anything else, for
everywhere or one sub-county, once or every year. Near a holiday, fewer people visit facilities and fewer reports arrive,
and gatherings and travel can spread infections, so officers see a row in the context table next to each alert and event.
Context only: never used by the outbreak engine or any AI model.
"""
from datetime import date, timedelta

import frappe
from frappe import _
from frappe.utils import add_days, date_diff, getdate, nowdate

HOLIDAY = "Context Holiday"
BEFORE_DAYS = 14     # show a holiday this long before it starts
AFTER_DAYS = 7       # and this long after it ends (reports catch up, infections show up)

GATHER, BOTH, FEWER, NONE = "Gatherings and travel", "Gatherings, travel and fewer reports", "Fewer reports expected", "No effect noted"
GATHER_TEXT = "Crowds and travel can spread infections such as measles, cholera and respiratory illness. Look for cases among people who travelled or gathered."
FEWER_TEXT = "Fewer people visit facilities and fewer reports arrive around a holiday, so a drop in reports may not mean fewer cases."

# Fixed dates repeat every year. Good Friday and Easter Monday are worked out from Easter for any year (offset in days from
# Easter Sunday). Dates set by the moon or an announcement (Eid, Ramadan, Diwali) are added in Context Data each year.
SEED = [
	("New Year's Day", "Public holiday", "2027-01-01", True),
	("Labour Day", "Public holiday", "2027-05-01", True),
	("Madaraka Day", "Public holiday", "2027-06-01", True),
	("Mashujaa Day", "Public holiday", "2027-10-20", True),
	("Jamhuri Day", "Public holiday", "2027-12-12", True),
	("Christmas Day", "Public holiday", "2027-12-25", True),
	("Boxing Day", "Public holiday", "2027-12-26", True),
]
EASTER_SEED = [("Good Friday", -2), ("Easter Monday", 1)]
REMIND_DAYS = 90     # start reminding this long before a moving holiday is expected again


def easter_sunday(year):
	"""Gregorian Easter (Meeus/Jones/Butcher)."""
	a, b, c = year % 19, year // 100, year % 100
	d, e = b // 4, b % 4
	f = (b + 8) // 25
	g = (b - f + 1) // 3
	h = (19 * a + b - d - g + 15) % 30
	i, k = c // 4, c % 4
	l = (32 + 2 * e + 2 * i - h - k) % 7
	m = (a + 11 * h + 22 * l) // 451
	month, day = divmod(h + l - 7 * m + 114, 31)
	return date(year, month, day + 1)


def seed():
	"""after_migrate: once per site, never again, so holidays an admin deletes or edits stay that way."""
	if not frappe.db.table_exists(HOLIDAY):
		return
	if not frappe.db.get_global("context_holidays_seeded"):
		for name, kind, d, yearly in SEED:
			frappe.get_doc({"doctype": HOLIDAY, "holiday_name": name, "holiday_type": kind, "from_date": d,
				"repeats_yearly": 1 if yearly else 0, "expected_effect": BOTH, "is_active": 1}).insert(ignore_permissions=True)
		frappe.db.set_global("context_holidays_seeded", "1")
	if not frappe.db.get_global("context_holidays_easter_v3"):
		# Good Friday and Easter Monday follow Easter, so they come back every year without anyone adding them
		for name, offset in EASTER_SEED:
			old = frappe.get_all(HOLIDAY, filters={"holiday_name": name, "follows_easter": 0, "repeats_yearly": 0,
				"from_date": str(easter_sunday(2027) + timedelta(days=offset))}, pluck="name")
			if old:
				for n in old:
					frappe.db.set_value(HOLIDAY, n, {"follows_easter": 1, "easter_offset": offset}, update_modified=False)
			elif not frappe.db.exists(HOLIDAY, {"holiday_name": name, "follows_easter": 1}):
				frappe.get_doc({"doctype": HOLIDAY, "holiday_name": name, "holiday_type": "Public holiday",
					"from_date": easter_sunday(2027) + timedelta(days=offset), "follows_easter": 1,
					"easter_offset": offset, "expected_effect": BOTH, "is_active": 1}).insert(ignore_permissions=True)
		frappe.db.set_global("context_holidays_easter_v3", "1")
	if not frappe.db.get_global("context_holidays_effect_v2"):
		# the first version seeded 'Fewer reports expected' and a system note; gatherings and travel lead now (KRCS 15 Dec 2026)
		frappe.db.sql("""update `tabContext Holiday` set expected_effect=%s where expected_effect=%s and ifnull(notes,'') like 'Added by the system%%'""",
			(BOTH, FEWER))
		frappe.db.sql("""update `tabContext Holiday` set notes=NULL where ifnull(notes,'') like 'Added by the system%%'""")
		frappe.db.set_global("context_holidays_effect_v2", "1")
	frappe.db.commit()


def _occurrences(h, today):
	"""(start, end) of this holiday in the years around today."""
	start, end = getdate(h.from_date), getdate(h.to_date or h.from_date)
	length = date_diff(end, start)
	if h.get("follows_easter"):
		return [(add_days(easter_sunday(y), h.get("easter_offset") or 0), add_days(easter_sunday(y), (h.get("easter_offset") or 0) + length))
			for y in (today.year - 1, today.year, today.year + 1)]
	if not h.repeats_yearly:
		return [(start, end)]
	out = []
	for y in (today.year - 1, today.year, today.year + 1):
		try:
			s = date(y, start.month, start.day)
		except ValueError:   # 29 Feb in a year without one
			s = date(y, 2, 28)
		out.append((s, add_days(s, length)))
	return out


def near(sub_county, today=None):
	"""Holidays starting within the next BEFORE_DAYS or ended within the last AFTER_DAYS, for this sub-county or everywhere."""
	if not frappe.db.table_exists(HOLIDAY):
		return []
	today = getdate(today or nowdate())
	out = []
	for h in frappe.get_all(HOLIDAY, filters={"is_active": 1}, fields=["name", "holiday_name", "holiday_type", "from_date", "to_date",
			"repeats_yearly", "follows_easter", "easter_offset", "sub_county", "expected_effect", "notes"]):
		if h.sub_county and h.sub_county != sub_county:
			continue
		for s, e in _occurrences(h, today):
			if add_days(s, -BEFORE_DAYS) <= today <= add_days(e, AFTER_DAYS):
				state = "now" if s <= today <= e else ("soon" if s > today else "recent")
				out.append({"name": h.holiday_name, "type": h.holiday_type, "start": str(s), "end": str(e), "state": state,
					"days": date_diff(s, today) if state == "soon" else date_diff(today, e) if state == "recent" else 0,
					"effect": h.expected_effect, "notes": h.notes or ""})
	out.sort(key=lambda x: x["start"])
	return out


def between(start, end, sub_county_ids=None):
	"""Holidays overlapping the dates start..end, for marking charts: [{name, start, end, type}]. A holiday for one sub-county
	is included only when that sub-county is in view."""
	if not frappe.db.table_exists(HOLIDAY):
		return []
	today, start, end = getdate(nowdate()), getdate(start), getdate(end)
	out = []
	for h in frappe.get_all(HOLIDAY, filters={"is_active": 1}, fields=["holiday_name", "holiday_type", "from_date", "to_date",
			"repeats_yearly", "follows_easter", "easter_offset", "sub_county"], limit_page_length=0):
		if h.sub_county and sub_county_ids is not None and h.sub_county not in sub_county_ids:
			continue
		for s, e in _occurrences(h, today):
			if s <= end and e >= start:
				out.append({"name": h.holiday_name, "start": str(s), "end": str(e), "type": h.holiday_type})
	out.sort(key=lambda x: x["start"])
	return out


def _span(h):
	s, e = getdate(h["start"]), getdate(h["end"])
	fmt = lambda d: d.strftime("%-d %b")
	return fmt(s) if s == e else f"{fmt(s)} to {fmt(e)}"


def _when(h):
	if h["state"] == "now":
		return f"{h['name']} is on now ({_span(h)})"
	if h["state"] == "soon":
		return f"{h['name']} in {h['days']} day{'' if h['days'] == 1 else 's'} ({_span(h)})"
	return f"{h['name']} ended {h['days']} day{'' if h['days'] == 1 else 's'} ago ({_span(h)})"


def finding(holidays, disease=None):
	"""One row for the context table: what is near, what it means, what to do."""
	row = {"key": "holidays", "factor": "Holidays and gatherings", "source": "Context Data: Holidays"}
	if not holidays:
		return {**row, "mark": "background", "headline": "No holiday near this date" if holidays is not None else "Shown when a holiday is near",
			"detail": "", "means": "Around holidays fewer reports arrive and crowds can spread infections.", "next": "No action from this."}
	effects = {h["effect"] for h in holidays}
	gather, fewer = bool(effects & {GATHER, BOTH}), bool(effects & {FEWER, BOTH})
	head = "; ".join(_when(h) for h in holidays[:3]) + (f"; and {len(holidays) - 3} more" if len(holidays) > 3 else "")
	notes = " ".join(h["notes"] for h in holidays[:2] if h["notes"])
	if not (gather or fewer):
		return {**row, "mark": "background", "headline": head, "detail": notes, "means": "No effect noted for this holiday.", "next": "No action from this."}
	means = " ".join(t for t, on in ((GATHER_TEXT, gather), (FEWER_TEXT if not gather else "Fewer reports can also arrive, so a drop may not mean fewer cases.", fewer)) if on)
	nxt = " ".join(t for t, on in (("Ask whether cases travelled or attended gatherings, and look for clusters among them.", gather),
		("Read a drop in reports with care.", fewer)) if on)
	return {**row, "mark": "check", "headline": head, "detail": notes, "means": means, "next": nxt}


# ---------- Context Data: Holidays tab ----------

def _next_date(h, today):
	"""Start of the next (or current) occurrence, for the Holidays tab."""
	if not (h.get("repeats_yearly") or h.get("follows_easter")):
		return ""
	length = date_diff(getdate(h.to_date or h.from_date), getdate(h.from_date))
	for s, e in _occurrences(h, today) + _occurrences(h, add_days(today, 366)):
		if e >= today:
			return str(s)
	return ""


def reminders(today=None):
	"""Holidays that move each year and are not set for their next time yet, so nobody forgets (Eid, Ramadan, Diwali...)."""
	if not frappe.db.table_exists(HOLIDAY):
		return []
	today = getdate(today or nowdate())
	rows = frappe.get_all(HOLIDAY, filters={"is_active": 1, "repeats_yearly": 0, "follows_easter": 0},
		fields=["holiday_name", "holiday_type", "from_date", "to_date", "sub_county", "expected_effect"], limit_page_length=0)
	groups = {}
	for h in rows:
		groups.setdefault((h.holiday_name.strip().lower(), h.sub_county or ""), []).append(h)
	out = []
	for hs in groups.values():
		last = max(hs, key=lambda x: getdate(x.from_date))
		if any(getdate(x.to_date or x.from_date) >= today for x in hs):
			continue   # one is still to come or on now
		expected = add_days(getdate(last.from_date), 365)
		if today < add_days(expected, -REMIND_DAYS):
			continue   # too early: dates are announced shortly before
		out.append({"holiday_name": last.holiday_name, "holiday_type": last.holiday_type, "expected_effect": last.expected_effect,
			"sub_county": last.sub_county or "", "year": expected.year, "last_date": str(last.from_date)})
	out.sort(key=lambda x: x["last_date"])
	return out


def list_holidays():
	today = getdate(nowdate())
	return [{"name": h.name, "holiday_name": h.holiday_name, "holiday_type": h.holiday_type, "from_date": str(h.from_date),
		"to_date": str(h.to_date or ""), "repeats_yearly": h.repeats_yearly, "follows_easter": h.follows_easter,
		"easter_offset": h.easter_offset or 0, "next_date": _next_date(h, today), "sub_county": h.sub_county,
		"sub_county_name": frappe.db.get_value("Sub County", h.sub_county, "sub_county_name") if h.sub_county else "",
		"expected_effect": h.expected_effect, "is_active": h.is_active,
		"notes": "" if (h.notes or "").startswith("Added by the system") else (h.notes or "")}
		for h in frappe.get_all(HOLIDAY, fields=["*"], order_by="from_date asc", limit_page_length=0)]
