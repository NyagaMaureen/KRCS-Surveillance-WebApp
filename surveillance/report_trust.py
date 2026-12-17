"""A new Case Report is only as true as the account that sent it (SRS R63, KRCS test SEC, 16 Dec 2026).

The web form and the phone send the reporter's name and phone, region, sub-county, status and channel, but a signed-in
user could post a report straight to the API with any values. So on a new report the server sets these itself:

- reported_by, reporter name and phone: the signed-in account's own;
- region and sub-county: the account's own place (officers with several sub-counties may pick one of theirs);
- status: always Submitted (the Review Queue verifies it); classification and review fields: empty, the server's rules
  and the officers fill them in;
- channel: only Mobile or Web can come from a signed-in session; WhatsApp, SMS and USSD are set by the server's own
  channel code (frappe.flags.krcs_trusted_report).

Administrator, patches, imports and the WhatsApp channel code are not changed.
"""
import frappe

SESSION_CHANNELS = ("Mobile", "Web")
SERVER_FIELDS = ("classified_by", "classification_reason", "review_outcome", "reviewed_by", "reviewed_on", "also_consistent_with",
	"extraction_details", "phone_answers", "force_review", "severity")


def _trusted():
	f = frappe.flags
	return (frappe.session.user == "Administrator" or f.get("krcs_trusted_report") or f.in_patch or f.in_import
		or f.in_install or f.in_test or f.in_migrate)


def enforce_server_fields(doc, method=None):
	"""Case Report validate (runs before the completeness rules)."""
	if not doc.is_new() or _trusted():
		return
	user = frappe.session.user
	doc.reported_by = user
	info = frappe.db.get_value("User", user, ["full_name", "mobile_no"], as_dict=True) or {}
	if info.get("full_name"):
		doc.reporter_name = info["full_name"]
	if info.get("mobile_no"):
		doc.phone_number = info["mobile_no"]
	doc.status = "Submitted"
	if doc.get("channel") not in SESSION_CHANNELS:
		doc.channel = "Web"
	for f in SERVER_FIELDS:
		if f == "force_review":
			doc.set(f, 0)
		elif doc.meta.has_field(f):
			doc.set(f, None)
	_own_place(doc, user)


def _own_place(doc, user):
	from surveillance.user_scope import user_sub_counties
	ids = user_sub_counties(user)
	if not ids:
		return   # national users (no assigned place) keep what they chose
	if doc.get("sub_county") not in ids:
		doc.sub_county = ids[0]
	doc.region = frappe.db.get_value("Sub County", doc.sub_county, "region") or doc.get("region")
