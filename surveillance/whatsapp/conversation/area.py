"""6e: the community service covers the sub-counties listed in WhatsApp Settings (Dadaab and Kalobeyei). A community
report from anywhere else is declined politely, with 1199 and the KRCS hotline, and its draft cleared. Staff report
from anywhere, as before. With no list set, everywhere is covered."""

from surveillance.whatsapp.conversation.core import message, normalize, setting, t
from surveillance.whatsapp.messages import text


def _plain(value):
	return normalize(str(value or "")).replace("sub county", "").replace("subcounty", "").strip()


def _label(ctx, region, sub_county):
	try:
		rows = ctx.data.sub_counties(region) if region else []
	except Exception:
		rows = []
	return next((r.get("label") for r in rows if r.get("name") == sub_county), None)


def covers(ctx, sub_county, region=None):
	"""A listed area matches the sub-county's record name ("Garissa-Dadaab") or its name as shown ("Dadaab")."""
	areas = {_plain(a) for a in setting(ctx, "service_areas") or []}
	if not areas or not sub_county:
		return True
	names = {_plain(sub_county), _plain(_label(ctx, region, sub_county))}
	return bool(names & areas)


def outside(s, ctx):
	"""True when a community member's report names a sub-county the service does not cover."""
	d = s.draft
	return bool(d) and s.mode != "staff" and not s.staff and not covers(ctx, d.get("sub_county"), d.get("region"))


def decline(s, ctx):
	"""Clears the draft and says where to get help instead. The caller shows the welcome after this."""
	s.draft = None
	s.state = "welcome"
	return [text(message(s, ctx, "out_of_area") or t(s)["outOfArea"])]


def photo_tip(s, ctx):
	"""6g: said before the bot offers to take a photo."""
	return message(s, ctx, "photo_tip") or t(s)["photoTip"]
