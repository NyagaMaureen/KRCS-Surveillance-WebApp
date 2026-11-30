"""Areas under surveillance (KRCS 30 Nov 2026): the regions and their sub-counties, on Settings > Alert Thresholds.

The Sub County "Active" switch decides where surveillance runs. An active sub-county appears in the mobile app,
WhatsApp, the web report form, Data Explorer, Context Data (weather) and the "under surveillance" counts. Turning one
off stops new reports from it; its past signals, reports and events stay in the history and in the reports.
A region is on when any of its sub-counties is on; turning a region off or on does it for all its sub-counties.
Sub-counties are never deleted from here (past data points to them).

Read: settings_alert_thresholds. Change: manage_alert_thresholds.
"""
import frappe
from frappe import _
from frappe.utils import cint, flt

from surveillance.capabilities import has_capability, require_capability

READ, EDIT = "settings_alert_thresholds", "manage_alert_thresholds"
# Kenya, with a little room: a location outside this is almost surely a typing mistake (for example lat and long swapped)
LAT, LNG = (-5.0, 5.5), (33.5, 42.5)


def _changed():
	"""A switch or a new sub-county: forget the list of places read earlier in this request (events.active_sub_counties)."""
	if hasattr(frappe.local, "krcs_active_subs"):
		del frappe.local.krcs_active_subs


CATCH_UP_JOB = "krcs-areas-catch-up"


def _catch_up():
	"""A sub-county was added or turned on: fetch CBS and look for rising cases now, in the background, instead of
	waiting for the hourly CBS fetch and the daily Epi Trends check (KRCS 30 Nov 2026). One job at a time."""
	frappe.enqueue("surveillance.areas.catch_up", queue="long", timeout=1800, enqueue_after_commit=True,
		job_id=CATCH_UP_JOB, deduplicate=True)


def catch_up():
	"""Background job: CBS fetch (recent CBS reports into the Review Queue), then the Epi Trends check. Each step is
	logged on its own, so a CBS problem (for example no CBS login on a test site) does not stop the Epi Trends check."""
	from surveillance import cbs_feed
	try:
		cbs_feed.sync()
		frappe.db.commit()
	except Exception:
		frappe.db.rollback()
		frappe.log_error(title="CBS sync after adding a sub-county failed", message=frappe.get_traceback())
	try:
		cbs_feed.daily()
		frappe.db.commit()
	except Exception:
		frappe.db.rollback()
		frappe.log_error(title="Epi Trends check after adding a sub-county failed", message=frappe.get_traceback())


def _clean(text):
	return " ".join(str(text or "").split())


@frappe.whitelist()
def get_areas():
	require_capability(READ)
	chus = {}
	if frappe.db.table_exists("Community Health Unit"):
		for sc, n in frappe.db.sql("select sub_county, count(*) from `tabCommunity Health Unit` where is_active=1 group by sub_county"):
			chus[sc] = n
	subs = frappe.get_all("Sub County", fields=["name", "sub_county_name", "county", "region", "is_active", "latitude", "longitude"],
		order_by="county asc, sub_county_name asc", limit_page_length=0)
	regions = []
	for r in frappe.get_all("Region", fields=["name", "region_name"], order_by="region_name asc"):
		mine = [s for s in subs if s.region == r.name]
		regions.append({"id": r.name, "name": r.region_name, "active": sum(1 for s in mine if s.is_active), "total": len(mine),
			"subCounties": [{"id": s.name, "name": s.sub_county_name, "county": s.county, "active": bool(s.is_active),
				"lat": s.latitude or None, "lng": s.longitude or None, "chus": chus.get(s.name, 0)} for s in mine]})
	# the places reports have already come from (CBS, MOH 505), so a new sub-county is spelled the same way: reports are
	# matched to a sub-county by its name (KRCS 30 Nov 2026)
	ours = {(s.sub_county_name or "").strip().lower() for s in subs}
	seen = {}
	for county, sub, n in frappe.db.sql("""select county, sub_county, sum(signals) from `tabWeekly Count`
			where ifnull(county, '') != '' and ifnull(sub_county, '') != '' group by county, sub_county"""):
		if sub.strip().lower() not in ours:
			seen.setdefault(county.strip(), []).append({"name": sub.strip(), "reports": int(n or 0)})
	return {"regions": regions, "canEdit": has_capability(EDIT),
		"counties": sorted({s.county for s in subs if s.county} | set(seen)),
		"reportedPlaces": {c: sorted(v, key=lambda x: x["name"]) for c, v in seen.items()}}


@frappe.whitelist(methods=["POST"])
def add_region(region_name):
	require_capability(EDIT)
	name = _clean(region_name)
	if not name:
		frappe.throw(_("Type the region name."))
	if frappe.db.exists("Region", {"region_name": name}):
		frappe.throw(_("{0} is already a region.").format(name))
	frappe.get_doc({"doctype": "Region", "region_name": name}).insert(ignore_permissions=True)
	return get_areas()


def _location(lat, lng):
	if lat in (None, "") or lng in (None, ""):
		frappe.throw(_("Add the map location (latitude and longitude). It places the sub-county on the map and brings in its weather."))
	lat, lng = flt(lat, 6), flt(lng, 6)
	if not (LAT[0] <= lat <= LAT[1] and LNG[0] <= lng <= LNG[1]):
		frappe.throw(_("That location is not in Kenya. Latitude is between -5 and 5.5, longitude between 33.5 and 42.5. Check that they are not swapped."))
	return lat, lng


GEOCODE_URL = "https://nominatim.openstreetmap.org/search"   # OpenStreetMap place search: free, no key (one search at a time)


@frappe.whitelist()
def find_location(sub_county_name, county=None):
	"""The map location of a sub-county from its name (KRCS 30 Nov 2026), so nobody has to copy numbers from a map.
	Looked up on OpenStreetMap; the person checks it and can still paste another one. {} when nothing is found."""
	require_capability(EDIT)
	import requests
	name, county = _clean(sub_county_name), _clean(county)
	if not name:
		return {}
	queries = [f"{name}, {county} County, Kenya", f"{name}, {county}, Kenya", f"{name}, Kenya"] if county else [f"{name}, Kenya"]
	headers = {"User-Agent": f"KRCS-surveillance/1.0 ({frappe.utils.get_url()})"}
	for q in queries:
		try:
			r = requests.get(GEOCODE_URL, params={"q": q, "format": "json", "limit": 1, "countrycodes": "ke"}, headers=headers, timeout=10)
			r.raise_for_status()
			hits = r.json() or []
		except Exception:
			frappe.log_error(title="Map location lookup failed", message=frappe.get_traceback())
			return {"error": "The map search could not be reached. Paste the location from Google Maps instead."}
		if hits:
			lat, lng = flt(hits[0].get("lat"), 3), flt(hits[0].get("lon"), 3)
			if LAT[0] <= lat <= LAT[1] and LNG[0] <= lng <= LNG[1]:
				return {"lat": lat, "lng": lng, "label": ", ".join((hits[0].get("display_name") or "").split(", ")[:3])}
	return {}


@frappe.whitelist(methods=["POST"])
def add_sub_county(region, sub_county_name, county, latitude=None, longitude=None):
	require_capability(EDIT)
	if not region or not frappe.db.exists("Region", region):
		frappe.throw(_("Choose the region."))
	name, county = _clean(sub_county_name), _clean(county)
	if not name or not county:
		frappe.throw(_("Type the sub-county and its county."))
	if frappe.db.exists("Sub County", {"sub_county_name": name, "county": county}):
		frappe.throw(_("{0} in {1} county is already on the list.").format(name, county))
	lat, lng = _location(latitude, longitude)
	frappe.get_doc({"doctype": "Sub County", "sub_county_name": name, "county": county, "region": region, "is_active": 1,
		"latitude": lat, "longitude": lng}).insert(ignore_permissions=True)
	_changed()
	_catch_up()
	out = get_areas()
	out["catchUp"] = True
	return out


@frappe.whitelist(methods=["POST"])
def update_sub_county(sub_county, latitude=None, longitude=None):
	"""Only the map location can change: the name and county make up the record id that past data points to."""
	require_capability(EDIT)
	if not frappe.db.exists("Sub County", sub_county):
		frappe.throw(_("That sub-county was not found."))
	lat, lng = _location(latitude, longitude)
	doc = frappe.get_doc("Sub County", sub_county)
	doc.latitude, doc.longitude = lat, lng
	doc.save(ignore_permissions=True)
	return get_areas()


@frappe.whitelist(methods=["POST"])
def set_active(active, sub_county=None, region=None):
	"""Turn one sub-county, or every sub-county of a region, on or off."""
	require_capability(EDIT)
	on = 1 if cint(active) or active in ("true", True) else 0
	if sub_county:
		names = [sub_county] if frappe.db.exists("Sub County", sub_county) else []
	elif region:
		names = frappe.get_all("Sub County", filters={"region": region}, pluck="name")
	else:
		names = []
	if not names:
		frappe.throw(_("Nothing to change."))
	turned_on = False
	for n in names:
		doc = frappe.get_doc("Sub County", n)
		if cint(doc.is_active) != on:
			doc.is_active = on
			doc.save(ignore_permissions=True)   # saved one by one so the Audit Log and caches see each change
			turned_on = turned_on or bool(on)
	_changed()
	if turned_on:
		_catch_up()
	out = get_areas()
	out["catchUp"] = turned_on
	return out
