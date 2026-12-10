"""Step 5: abuse safeguards, Frappe side. Decided 10 Dec: nothing is refused automatically. Every message is received,
read and answered, every report alerts the desk; the desk is told when something looks wrong and decides.

5a  heads_up: more than *Heads-up After (messages an hour)* messages from one community sender in an hour (WhatsApp
    Settings, default 100, 0 turns it off) tells the System Managers once for that hour, by email and Error Log.
5b  blocked: the desk's *WhatsApp Blocked Number* list (number or WhatsApp ID, reason, expiry). The only messages
    dropped, and only because a person put the sender on it.
5e  similar reports and the reporter trust score (WhatsApp Reporter Trust, mark_false).
5f  on_abuse: abusive messages, logged by pseudonym; from the third, a heads-up suggesting a block.
1k  Everything is keyed on the number and on the WhatsApp ID, so username users are covered too.

The conversation never imports frappe: it reaches these through ctx (jobs.make_context) and data.py.
"""

import time

import frappe
from frappe.utils import cint, getdate, today
from frappe.utils.caching import redis_cache
from frappe.utils.password import get_encryption_key

from surveillance.whatsapp import data
from surveillance.whatsapp.conversation import normalize_phone
from surveillance.whatsapp.conversation.core import is_number
from surveillance.whatsapp.redact import pseudonym

BLOCKED = "WhatsApp Blocked Number"
TRUST = "WhatsApp Reporter Trust"
HEADS_UP_DEFAULT = 100
FALSE_REPORTS_FOR_REVIEW = 2
SIMILAR_HOURS = 24


def key_of(sender):
	"""A number in one form (254712…), a WhatsApp ID as it is."""
	sender = str(sender or "").strip()
	if not sender:
		return None
	return normalize_phone(sender, data.country_code()) if is_number(sender) else sender


def ref_of(sender):
	"""The pseudonym used for a community sender in logs and the trust score (conversation.core.sender_ref)."""
	return pseudonym(key_of(sender), get_encryption_key())


def _keys(*senders):
	return {k for k in (key_of(x) for x in senders) if k}


def _logger():
	return frappe.logger("whatsapp", allow_site=True)


# 5b ------------------------------------------------------------------------------------------------------------------


@redis_cache(ttl=60)
def _blocked():
	if not frappe.db.table_exists(BLOCKED):
		return []
	rows = frappe.get_all(BLOCKED, fields=["number", "expires_on"])
	now = getdate(today())
	return [key_of(r.number) for r in rows if not r.expires_on or getdate(r.expires_on) >= now]


def clear_blocked_cache(doc=None, method=None):
	_blocked.clear_cache()


def blocked(sender, user_id=None):
	"""Whether the desk blocked this number or WhatsApp ID. A failed check lets the message in."""
	try:
		return bool(_keys(sender, user_id) & set(_blocked()))
	except Exception:
		frappe.log_error(title="WhatsApp blocked-number check failed")
		return False


# 5a ------------------------------------------------------------------------------------------------------------------


def heads_up_after():
	value = data.settings().get("heads_up_after")
	return HEADS_UP_DEFAULT if value in (None, "") else cint(value)


def count_message(sender, user_id=None):
	"""Counts the message for the hour; past the threshold, the desk is told once that hour. Never blocks."""
	try:
		limit = heads_up_after()
		if limit <= 0:
			return
		who = key_of(user_id) if user_id and not is_number(sender) else key_of(sender)
		hour = int(time.time() // 3600)
		key = frappe.cache.make_key(f"whatsapp:rate:{who}:{hour}")
		n = frappe.cache.incr(key)
		if n == 1:
			frappe.cache.expire(key, 3600)
		if n <= limit:
			return
		if data.find_staff(sender):  # staff are known people; the heads-up is about community senders
			return
		if not frappe.cache.set(frappe.cache.make_key(f"whatsapp:heads_up:{who}:{hour}"), 1, nx=True, ex=3600):
			return
		tell_desk(
			f"WhatsApp heads-up: {who} sent more than {limit} messages in an hour",
			f"<p>{frappe.utils.escape_html(who)} has sent more than {limit} WhatsApp messages in the last hour. "
			"Every message is still being received and answered, and every report still alerts the desk.</p>"
			"<p>If this is abuse, add the number or WhatsApp ID to <b>WhatsApp Blocked Number</b>, with a reason and an "
			"expiry date. The threshold is <i>Heads-up After (messages an hour)</i> in WhatsApp Settings.</p>",
		)
	except Exception:
		frappe.log_error(title="WhatsApp message count failed")


def tell_desk(subject, html):
	"""An Error Log the desk can find, and an email to the System Managers."""
	frappe.log_error(title=subject[:140], message=frappe.utils.strip_html(html))
	try:
		from frappe.utils.user import get_users_with_role

		recipients = [u for u in get_users_with_role("System Manager") if u not in ("Administrator", "Guest")]
		if recipients:
			frappe.sendmail(recipients=recipients, subject=subject, message=html)
	except Exception:
		frappe.log_error(title="WhatsApp heads-up email could not be sent")


# 5f ------------------------------------------------------------------------------------------------------------------


def on_abuse(session, ref, count, heads_up):
	"""ctx.on_abuse. The message text is not kept: the pseudonym and the count are enough for the desk to act."""
	_logger().info(f"[abuse] {ref} incident {count}")
	if not heads_up:
		return
	hour = int(time.time() // 3600)
	if not frappe.cache.set(frappe.cache.make_key(f"whatsapp:abuse_alert:{ref}:{hour}"), 1, nx=True, ex=3600):
		return
	sender = session.phone
	tell_desk(
		f"WhatsApp heads-up: abusive messages from {sender}",
		f"<p>{frappe.utils.escape_html(sender)} has sent {count} abusive messages (reference {ref}). Each got a calm "
		"reply and nothing was taken from it.</p><p>If it goes on, add the number or WhatsApp ID to <b>WhatsApp Blocked "
		"Number</b> with a reason and an expiry date.</p>",
	)


# 5e ------------------------------------------------------------------------------------------------------------------


def reporter_trust(ref):
	if not ref or not frappe.db.table_exists(TRUST):
		return None
	return frappe.db.get_value(TRUST, {"sender_ref": ref}, ["false_reports", "manual_review"], as_dict=True)


def similar_reports(fingerprint, ref):
	"""Reports with the same fingerprint from other senders in the last 24 hours (conduct.fingerprint)."""
	seen = frappe.cache.hgetall(f"whatsapp:similar:{fingerprint}") or {}
	cutoff = time.time() - SIMILAR_HOURS * 3600
	out = []
	for name, value in seen.items():
		other, at = (value or ("", 0))[:2]
		if other != ref and at >= cutoff:
			out.append(name.decode() if isinstance(name, bytes) else name)
	return sorted(out)


def remember_report(fingerprint, ref, report):
	key = f"whatsapp:similar:{fingerprint}"
	frappe.cache.hset(key, report, (ref, time.time()))
	frappe.cache.expire(frappe.cache.make_key(key), SIMILAR_HOURS * 3600)


def sender_ref_of_report(report):
	"""The pseudonym of whoever sent a WhatsApp community report: from its number, or the reference number_note
	wrote for a username user."""
	row = frappe.db.get_value("Case Report", report, ["phone_number", "extraction_details", "channel"], as_dict=True)
	if not row or row.channel != "WhatsApp":
		return None
	import re

	found = re.search(r"Reporter reference: (whatsapp:[0-9a-f]+)", row.extraction_details or "")
	if found:
		return found.group(1)
	return ref_of(row.phone_number) if row.phone_number else None


@frappe.whitelist()
def mark_false(report, reason=None):
	"""The desk marks a WhatsApp report as false. From the second, that sender's reports go to the Review Queue."""
	frappe.has_permission("Case Report", "write", report, throw=True)  # whoever can review the report
	ref = sender_ref_of_report(report)
	if not ref:
		frappe.throw("This is not a WhatsApp community report, or its sender can't be told.")
	name = frappe.db.get_value(TRUST, {"sender_ref": ref})
	doc = frappe.get_doc(TRUST, name) if name else frappe.new_doc(TRUST)
	doc.sender_ref = ref
	marked = [x for x in (doc.false_report_list or "").split("\n") if x]
	if report not in marked:
		marked.append(report)
	doc.false_report_list = "\n".join(marked)
	doc.false_reports = len(marked)
	doc.manual_review = 1 if doc.false_reports >= FALSE_REPORTS_FOR_REVIEW else doc.manual_review
	if reason:
		doc.notes = "\n".join(x for x in (doc.notes, f"{report}: {reason}") if x)
	doc.save(ignore_permissions=True)  # the trust record itself is System Manager only
	frappe.get_doc("Case Report", report).add_comment("Comment", f"Marked as a false report on WhatsApp ({ref}).")
	return {"sender_ref": ref, "false_reports": doc.false_reports, "manual_review": doc.manual_review}
