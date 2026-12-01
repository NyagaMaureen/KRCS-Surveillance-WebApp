"""Each user's notification choices (KRCS 30 Nov 2026), replacing the Settings toggles that were never saved.

The bell (in the app) always keeps every notification, so nothing is lost. A user can turn off the email and the phone
push for each kind. Everything is on until the user turns it off. Kept per user in frappe.defaults (no new doctype):
  krcs_notify_off = JSON list of "kind:channel" that are off, e.g. ["tasks:email", "kb:push"]
Used by notifications._send, event_tasks, fhw (email) and push.on_notification (phone).
"""
import json

import frappe

KEY = "krcs_notify_off"

# kind, what the user sees, more about it, email: True (can turn off), False (never by email), "always" (cannot turn off)
KINDS = [
	("signals", "New signals and changes in my area", "A new signal to verify or triage, a signal verified, the disease changed, or a review that is late", True),
	("escalations", "Escalations to County / MOH", "When a signal in your area is escalated. Escalation emails always go out", "always"),
	("tasks", "Tasks and referrals", "A task given to you, due today or overdue, a task finished, and referrals", True),
	("my_reports", "News on my reports", "What happened to a report you sent", False),
	("kb", "Knowledge Base reviews", "A document you own or approved is due for review or expiry", False),
	("feedback", "Feedback", "New feedback from users, and replies to your feedback", False),
	("system", "System problems", "Integrations down, failed backups and similar problems", False),
]
KIND_KEYS = {k for k, *_ in KINDS}
CHANNELS = ("email", "push")
ALWAYS_EMAIL = {k for k, _l, _a, e in KINDS if e == "always"}


def _off(user):
	try:
		return set(json.loads(frappe.defaults.get_user_default(KEY, user) or "[]"))
	except Exception:
		return set()


def allowed(user, kind, channel):
	"""False only when this user turned this kind off for this channel."""
	if not user or kind not in KIND_KEYS or (channel == "email" and kind in ALWAYS_EMAIL):
		return True
	return f"{kind}:{channel}" not in _off(user)


def allowed_emails(emails, kind):
	"""The emails to send to: an address whose user turned email off for this kind is dropped; other addresses
	(County MOH contacts who are not users) stay."""
	out = []
	for e in emails or []:
		if not e:
			continue
		user = frappe.db.get_value("User", {"email": e}, "name") or (e if frappe.db.exists("User", e) else None)
		if allowed(user, kind, "email"):
			out.append(e)
	return out


def kind_of(doctype, subject):
	"""The kind of a bell notification (Notification Log), for the phone push."""
	s = (subject or "").lower()
	if doctype == "Surveillance Event":
		if s.startswith("escalat"):
			return "escalations"
		if s.startswith("task "):
			return "tasks"
		return "signals"
	return {"Event Task": "tasks", "Case Report": "my_reports", "Knowledge Document": "kb", "User Feedback": "feedback",
		"DocType": "system"}.get(doctype)


def _kinds_for(user):
	"""Only the kinds this user's role actually gets (KRCS 30 Nov 2026: a CHP saw signals and escalations, which
	CHPs are never sent). Follows who each notification is sent to in notifications.py and the other senders."""
	from surveillance.capabilities import get_user_capabilities
	from surveillance.user_scope import user_workspace
	caps, ws = get_user_capabilities(user), user_workspace(user)
	queue = "view_review_queue" in caps and ws not in ("chp", "fhw", "dataai")   # notifications.NO_EVENT_ALERTS
	return {
		"signals": queue,
		"escalations": queue and ws != "cha",   # escalations go to the officers and the County MOH, not the CHAs
		"tasks": bool(caps & {"receive_tasks", "receive_referrals", "assign_event_tasks"}),
		"my_reports": "create_reports" in caps,
		"kb": bool(caps & {"manage_knowledge_base", "approve_knowledge_base"}),
		"feedback": True,   # anyone can send feedback and get the reply
		"system": "dataai_workspace" in caps,
	}, caps


@frappe.whitelist()
def get_my_prefs():
	user = frappe.session.user
	off = _off(user)
	mine, caps = _kinds_for(user)
	out = []
	for k, label, about, by_email in KINDS:
		if not mine.get(k):
			continue
		if k == "feedback" and "view_feedback" not in caps:
			about = "Replies to feedback you sent"
		out.append({"key": k, "label": label, "about": about,
			"email": "always" if by_email == "always" else (f"{k}:email" not in off if by_email else None),
			"push": f"{k}:push" not in off})
	# the Phone switches only mean something for someone with the KRCS app signed in on a phone (KRCS 1 Dec 2026)
	return {"rows": out, "hasApp": bool(frappe.db.exists("Push Device", {"user": user}))}


@frappe.whitelist(methods=["POST"])
def set_my_pref(kind, channel, on):
	if kind not in KIND_KEYS or channel not in CHANNELS or (channel == "email" and kind in ALWAYS_EMAIL):
		frappe.throw("Unknown notification setting.")
	user = frappe.session.user
	if user == "Guest":
		frappe.throw("Sign in first.", frappe.PermissionError)
	off = _off(user)
	key = f"{kind}:{channel}"
	if frappe.utils.cint(on) or on in ("true", True):
		off.discard(key)
	else:
		off.add(key)
	frappe.defaults.set_user_default(KEY, json.dumps(sorted(off)), user)
	return get_my_prefs()
