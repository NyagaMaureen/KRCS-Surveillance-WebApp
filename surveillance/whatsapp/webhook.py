"""The endpoint Meta calls: https://<site>/api/method/surveillance.whatsapp.webhook.webhook

GET   Meta's verification handshake: hub.challenge back as plain text if hub.verify_token matches.
POST  Signed with X-Hub-Signature-256 (HMAC-SHA256 of the raw body, App Secret). Answered with 200 at once;
      each new message is queued for a background job (jobs.process_inbox). Meta retries deliveries,
      so a message ID is processed only once (Redis key kept for 24 hours). Delivery updates for messages
      we sent are logged (jobs.record_statuses).
      One message that can't be read or queued is written to the Error Log (committed) and the rest still go
      through: the answer is 200 either way, because a 500 makes Meta resend the whole batch and, repeated, can
      get the webhook slowed down or turned off for everyone (1i).
      A number or WhatsApp ID on the WhatsApp Blocked Number list is dropped here (5b); every other sender is
      counted for the desk's heads-up (5a). Nothing else is refused.
When WhatsApp Settings is not Enabled, the handshake still works but messages are ignored.
"""

import hmac
import json

import frappe
from frappe.utils import cint
from werkzeug.wrappers import Response

from surveillance.whatsapp import abuse
from surveillance.whatsapp.client import parse_statuses, parse_webhook, verify_signature
from surveillance.whatsapp.data import settings
from surveillance.whatsapp.jobs import DAY, queue_message, record_statuses

SEEN = "whatsapp:seen:{}"


def _plain(body, status=200):
	return Response(body, status=status, mimetype="text/plain")


# Guest access is required: Meta calls this without a Frappe login. Every POST must carry Meta's signature;
# the endpoint only queues message IDs and returns "OK" (see the security notes in the review write-up).
@frappe.whitelist(allow_guest=True, methods=["GET", "POST"])  # nosemgrep
def webhook(**kwargs):
	st = settings()
	if frappe.request.method == "GET":
		args = frappe.request.args
		token = st.get_password("verify_token", raise_exception=False) or ""
		ok = (
			args.get("hub.mode") == "subscribe"
			and token
			and hmac.compare_digest(args.get("hub.verify_token") or "", token)
		)
		return _plain(args.get("hub.challenge") or "", 200) if ok else _plain("Forbidden", 403)

	raw = frappe.request.get_data()
	app_secret = st.get_password("app_secret", raise_exception=False)
	if not verify_signature(raw, frappe.get_request_header("X-Hub-Signature-256"), app_secret):
		return _plain("Bad signature", 401)
	if not cint(st.enabled):
		return _plain("OK")
	body = json.loads(raw)
	for ev in parse_webhook(body, on_error=_unreadable):
		try:
			take(ev)
		except Exception:
			_log(f"WhatsApp message could not be queued: {ev.get('id')}")
	try:
		record_statuses(parse_statuses(body))
	except Exception:
		_log("WhatsApp delivery updates could not be read")
	return _plain("OK")


def take(ev):
	if ev["input"]["type"] == "reaction":  # ignored silently: no job, no session change, no reply
		return
	if abuse.blocked(ev["from"], ev.get("user_id")):
		return
	# SET NX: true only the first time this message ID is seen. make_key adds the site prefix.
	if frappe.cache.set(frappe.cache.make_key(SEEN.format(ev["id"])), 1, nx=True, ex=DAY):  # nosemgrep
		abuse.count_message(ev["from"], ev.get("user_id"))
		queue_message(ev)


def _unreadable(message, error):
	_log("WhatsApp message could not be read", json.dumps({"error": str(error), "keys": sorted(message or {})}))


def _log(title, message=None):
	"""Committed on its own, so the Error Log keeps it even if the request is rolled back afterwards."""
	try:
		frappe.log_error(title=title, message=message)
		frappe.db.commit()  # nosemgrep
	except Exception:
		pass
