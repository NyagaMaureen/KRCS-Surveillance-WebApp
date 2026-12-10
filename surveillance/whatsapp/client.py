"""WhatsApp Cloud API: webhook parsing and signature check, outgoing payloads, sending, media download.

Graph API reference: https://developers.facebook.com/docs/whatsapp/cloud-api
"""

import hashlib
import hmac
import re
import time

import requests

GRAPH = "https://graph.facebook.com"
TIMEOUT = 30
MAX_MEDIA_BYTES = 100 * 1024 * 1024  # 5c: only Meta's own limit (documents, the largest, are up to 100 MB)


# Meta errors worth one more try a moment later: 1 and 2 are temporary API errors, 131000 is "something went
# wrong", and 190 (Authentication Error) has been seen for a few seconds with a token that then works again.
TRANSIENT_CODES = {1, 2, 190, 131000}
RETRY_DELAY = 2  # seconds


class WhatsAppError(Exception):
	def __init__(self, message, status=None, code=None, subcode=None, trace_id=None):
		super().__init__(message)
		self.status, self.code, self.subcode, self.trace_id = status, code, subcode, trace_id

	@property
	def transient(self):
		return (self.status or 0) >= 500 or self.code in TRANSIENT_CODES

	@property
	def auth(self):
		"""Meta refused the access token: expired (subcode 463), invalidated (460) or wrong (467)."""
		return self.code == 190 or self.status == 401


class MediaTooLarge(WhatsAppError):
	pass


class WhatsAppClient:
	def __init__(self, access_token, phone_number_id, graph_version="v23.0"):
		self.base = f"{GRAPH}/{graph_version}"
		self.phone_number_id = phone_number_id
		self.s = requests.Session()
		self.s.headers["Authorization"] = f"Bearer {access_token}"

	def post(self, body, retry=True):
		"""One retry, RETRY_DELAY later, when Meta says the failure is temporary or the connection was never made.
		Not after a read timeout: Meta may have sent that message already."""
		try:
			return self._post(body)
		except WhatsAppError as e:
			if not (retry and e.transient):
				raise
		except requests.ConnectionError:
			if not retry:
				raise
		time.sleep(RETRY_DELAY)
		return self._post(body)

	def _post(self, body):
		r = self.s.post(f"{self.base}/{self.phone_number_id}/messages", json=body, timeout=TIMEOUT)
		if not r.ok:
			try:
				e = r.json().get("error") or {}
			except ValueError:
				e = {}
			code, subcode, trace_id = e.get("code"), e.get("error_subcode"), e.get("fbtrace_id")
			raise WhatsAppError(
				f"WhatsApp API {r.status_code} (code {code if code is not None else '?'}"
				f"{f', subcode {subcode}' if subcode else ''}): {e.get('message') or r.reason}"
				f"{f' [fbtrace_id {trace_id}]' if trace_id else ''}",
				status=r.status_code,
				code=code,
				subcode=subcode,
				trace_id=trace_id,
			)
		return r.json()

	def send(self, to, msg):
		return self.post(to_payload(to, msg))

	def mark_read(self, message_id):
		"""Blue ticks plus a typing indicator until the reply arrives. Not retried: the reply matters more."""
		return self.post(
			{
				"messaging_product": "whatsapp",
				"status": "read",
				"message_id": message_id,
				"typing_indicator": {"type": "text"},
			},
			retry=False,
		)

	def download_media(self, media_id):
		"""Media IDs from webhooks are valid for 30 days; the download URL itself only for about 5 minutes."""
		meta = self.s.get(f"{self.base}/{media_id}", timeout=TIMEOUT)
		meta.raise_for_status()
		meta = meta.json()
		if int(meta.get("file_size") or 0) > MAX_MEDIA_BYTES:
			raise MediaTooLarge(f"{meta['file_size']} bytes")
		f = self.s.get(meta["url"], timeout=120)
		f.raise_for_status()
		if len(f.content) > MAX_MEDIA_BYTES:
			raise MediaTooLarge(f"{len(f.content)} bytes")
		return f.content, meta.get("mime_type")


def is_number(value):
	"""A phone number as Meta sends it (digits, maybe a leading +), not a username user's ID such as "KE.1645…"."""
	return bool(re.fullmatch(r"\+?\d{6,15}", str(value or "").strip()))


def sender_of(m):
	"""1i: the number in "from", or, for someone with a WhatsApp username who hides it, the business-scoped user ID
	in "from_user_id" (e.g. "KE.1645…"). The session, the inbox lock and the pseudonym all use this."""
	return m.get("from") or m.get("from_user_id")


def to_payload(to, msg):
	# 1i: someone who set a WhatsApp username may have no number; their business-scoped user ID goes in "recipient".
	address = {"to": to} if is_number(to) else {"recipient": to}
	base = {"messaging_product": "whatsapp", "recipient_type": "individual", **address}
	frame = {
		**({"header": {"type": "text", "text": msg["header"]}} if msg.get("header") else {}),
		"body": {"text": msg.get("body")},
		**({"footer": {"text": msg["footer"]}} if msg.get("footer") else {}),
	}
	kind = msg["kind"]
	if kind == "text":
		return {**base, "type": "text", "text": {"body": msg["body"], "preview_url": False}}
	if kind == "image":
		return {**base, "type": "image", "image": {"link": msg["link"]}}
	if kind == "buttons":
		buttons = [{"type": "reply", "reply": {"id": b["id"], "title": b["title"]}} for b in msg["buttons"]]
		return {
			**base,
			"type": "interactive",
			"interactive": {"type": "button", **frame, "action": {"buttons": buttons}},
		}
	if kind == "list":
		return {
			**base,
			"type": "interactive",
			"interactive": {
				"type": "list",
				**frame,
				"action": {"button": msg["button"], "sections": msg["sections"]},
			},
		}
	if kind == "location_request":
		return {
			**base,
			"type": "interactive",
			"interactive": {
				"type": "location_request_message",
				"body": {"text": msg["body"]},
				"action": {"name": "send_location"},
			},
		}
	if kind == "template":
		# Meta refuses template values with line breaks, tabs or more than three spaces in a row.
		params = [
			{"type": "text", "text": re.sub(r"\s*[\r\n\t]+\s*| {4,}", " ", str(p))[:1000]}
			for p in msg.get("params") or []
		]
		return {
			**base,
			"type": "template",
			"template": {
				"name": msg["name"],
				"language": {"code": msg["lang"]},
				"components": [{"type": "body", "parameters": params}] if params else [],
			},
		}
	raise ValueError(f"Unknown message kind: {kind}")


def verify_signature(raw_body, header, app_secret):
	"""X-Hub-Signature-256 = "sha256=" + HMAC-SHA256 of the raw request body with the App Secret."""
	if not app_secret or not header or not header.startswith("sha256="):
		return False
	expected = hmac.new(app_secret.encode(), raw_body, hashlib.sha256).hexdigest()
	return hmac.compare_digest(header[7:], expected)


def parse_webhook(body, on_error=None):
	"""Incoming messages as {id, from, user_id, name, timestamp, input}. Status updates are read by parse_statuses.
	A message that can't be read goes to on_error(message, exception) and is skipped, so one bad message never fails
	the others; without on_error it raises."""
	events = []
	for entry in (body or {}).get("entry") or []:
		for change in entry.get("changes") or []:
			v = change.get("value") or {}
			if not v.get("messages"):
				continue
			names = {}
			for c in v.get("contacts") or []:
				name = (c.get("profile") or {}).get("name")
				for key in (c.get("wa_id"), c.get("user_id")):
					if key:
						names[key] = name
			for m in v["messages"]:
				try:
					events.append(to_event(m, names))
				except Exception as e:
					if on_error is None:
						raise
					on_error(m, e)
	return events


def to_event(m, names):
	sender = sender_of(m)
	if not sender or not m.get("id"):
		raise ValueError("WhatsApp message without a sender or an ID")
	return {
		"id": m["id"],
		"from": sender,
		"user_id": m.get("from_user_id"),
		"name": names.get(sender) or names.get(m.get("from_user_id")),
		"timestamp": int(m.get("timestamp") or 0),
		"input": to_input(m),
	}

def parse_statuses(body):
	"""Delivery updates for messages we sent, as {id, status, recipient, timestamp, errors}."""
	return [
		{
			"id": x.get("id"),
			"status": x.get("status"),
			"recipient": x.get("recipient_id") or x.get("recipient_user_id"),
			"timestamp": int(x.get("timestamp") or 0),
			"errors": [
				{"code": e.get("code"), "title": e.get("title") or e.get("message")}
				for e in x.get("errors") or []
			],
		}
		for entry in (body or {}).get("entry") or []
		for change in entry.get("changes") or []
		for x in (change.get("value") or {}).get("statuses") or []
	]


def to_input(m):
	inp = _to_input(m)
	ctx = m.get("context") or {}
	if ctx.get("forwarded") or ctx.get("frequently_forwarded"):
		inp["forwarded"] = True  # Step 4l: a forwarded message is someone else's words, flagged for the desk
	return inp


def _to_input(m):
	kind = m.get("type")
	if kind == "text":
		return {"type": "text", "text": (m.get("text") or {}).get("body", "")}
	if kind == "interactive":
		i = m.get("interactive") or {}
		r = i.get("button_reply") or i.get("list_reply")
		return (
			{"type": "reply", "id": r["id"], "title": r.get("title")}
			if r
			else {"type": "unsupported", "raw": i.get("type")}
		)
	if kind == "reaction":  # a long-press emoji on one of our messages: nothing to answer
		return {"type": "reaction", "emoji": (m.get("reaction") or {}).get("emoji")}
	if kind == "button":  # quick-reply button on a template message
		b = m.get("button") or {}
		return {"type": "reply", "id": b.get("payload"), "title": b.get("text")}
	if kind == "location":
		loc = m["location"]
		return {
			"type": "location",
			"lat": loc["latitude"],
			"lng": loc["longitude"],
			"name": loc.get("name"),
			"address": loc.get("address"),
		}
	if kind in ("image", "document", "audio", "video"):
		x = m.get(kind) or {}
		return {
			"type": "media",
			"kind": kind,
			"media_id": x.get("id"),
			"mime_type": x.get("mime_type"),
			"filename": x.get("filename"),
			"caption": x.get("caption"),
			"voice": x.get("voice"),
		}
	return {"type": "unsupported", "raw": kind}
