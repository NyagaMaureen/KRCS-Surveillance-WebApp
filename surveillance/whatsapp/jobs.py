"""Background jobs: answering messages, attaching media to reports, desk alerts, CBS write-back and escalations.

Messages from one number are answered one at a time and in order: the webhook appends each message
to that number's inbox (a Redis list) and enqueues process_inbox; whichever worker holds the number's
lock empties the inbox, so two quick taps never race on the same session. If the lock is held by a worker
that has died, it expires after LOCK_SECONDS; one job per number waits that long so the messages still get an answer.
Needs the background workers (bench worker) and Redis to be running.
"""

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from types import SimpleNamespace

import frappe
from frappe.utils import cint, now_datetime
from frappe.utils.password import get_encryption_key

from surveillance import chatbot_log
from surveillance.whatsapp import abuse, cbs, data, sessions
from surveillance.whatsapp.chatbot import ChatbotClient
from surveillance.whatsapp.client import MediaTooLarge, WhatsAppClient, WhatsAppError
from surveillance.whatsapp.content import KEYWORDS, PRIVACY_VERSION, T
from surveillance.whatsapp.conversation import MEDIA_TYPES, AttrDict, format_phone, handle
from surveillance.whatsapp.conversation.core import normalize, urgent
from surveillance.whatsapp.extract import ExtractionClient
from surveillance.whatsapp.knowledge import KnowledgeBase
from surveillance.whatsapp.messages import as_text, sendable, text
from surveillance.whatsapp.redact import pseudonym, redact
from surveillance.whatsapp.transcribe import TranscriptionClient

INBOX = "whatsapp:inbox:{}"
LOCK = "whatsapp:lock:{}"
WAITER = "whatsapp:waiter:{}"
LOCK_SECONDS = 120  # longer than one message can take (chatbot: 2 tries x timeout)
DAY = 24 * 3600
# Voice notes (PLAN.md Step 3): the person hears from us at about 2 and 5 minutes while the speech service works,
# and the job gives up after VOICE_LIMIT. It runs on the long queue, outside the number's lock.
VOICE_TICKS = ((120, "slow"), (300, "late"))
VOICE_LIMIT = 15 * 60

ATTACHMENT_TYPES = {"image": "Photo", "audio": "Voice Note", "video": "Video"}

# Meta limits a template to 1024 characters once its values are filled in, so the question leaves room for the rest.
TEMPLATE_QUESTION_CHARS = 650
ESCALATION_REASONS = {
	"not_a_report": "Message was not a health report",
	"service_unavailable": "Assistant was unavailable",
	"no_match": "No approved answer found",
	"no_results": "No approved answer found",
	"not_found": "No approved answer found",
	"below_score_floor": "No confident answer found",
	"model_not_in_sources": "No approved answer found",
	"public_safety": "Approved answer not suitable for the public",
	"conflict": "Approved documents disagree",
	"urgent": "Urgent: may be an emergency (the person was given the emergency numbers)",
	"low_confidence": "No confident answer found",
	"ambiguous": "Question could mean several things",
	"missing_capability": "Asker lacks access to this answer",
	"count_disease_unknown": "Disease in the question not recognised",
	"privacy_request": "Privacy request: pass to the Data Protection Officer",
	"voice_danger": "Deaths or danger signs in a voice note: report not finished yet",
}


def logger():
	return frappe.logger("whatsapp", allow_site=True)


def whatsapp_client(st=None):
	st = st or data.settings()
	return WhatsAppClient(
		st.get_password("access_token"), st.phone_number_id, st.graph_api_version or "v23.0"
	)


def chatbot_client(st):
	if not st.chatbot_url:
		return None
	return ChatbotClient(
		st.chatbot_url,
		st.get_password("chatbot_token", raise_exception=False),
		timeout=cint(st.chatbot_timeout) or 10,
	)


def extraction_client(st):
	"""POST /extract for free-text reports: its own URL (the NLP service, W-16) or the chatbot service.
	None: the conversation uses its keyword fallback."""
	url = st.extraction_url or st.chatbot_url
	if not url:
		return None
	token_field = "extraction_token" if st.extraction_url else "chatbot_token"
	return ExtractionClient(url, st.get_password(token_field, raise_exception=False), timeout=8)


def voice_enabled(st):
	"""Transcribe Voice Notes is on and the site has a speech service. Off until the word error rate is 25% or
	better on real CHP voice notes (PLAN.md 3t, AI/ML spec 7.2)."""
	return bool(st.voice_transcription and frappe.conf.get("stt_url"))


def voice_transcriber(st, timeout=None):
	"""POST /transcribe on the speech service in the site config (`stt_url`, `stt_token`), the one
	surveillance.transcription uses. WhatsApp doesn't ask which language the note is in, so it goes as a note marked
	"Both" does there: `stt_mixed_language`, default auto. The note stays on the report, attached as usual, with this
	text on its row, so the background job doesn't transcribe it again. The clients are made here, so the returned
	function needs no database and can run in a thread."""
	if not voice_enabled(st):
		return None
	client = TranscriptionClient(frappe.conf.get("stt_url"), frappe.conf.get("stt_token"), timeout=timeout or VOICE_LIMIT)
	language = frappe.conf.get("stt_mixed_language") or "auto"
	wa = whatsapp_client(st)

	def transcribe(inp):
		content, mime = wa.download_media(inp["media_id"])
		return client.transcribe(content, mime or inp.get("mime_type"), inp.get("filename"), language)

	return transcribe


def queue_transcription(phone, note, at):
	"""ctx.queue_transcription: the voice note is read by another worker, so this number's next message is answered
	at once (PLAN.md 3b)."""
	frappe.enqueue(
		"surveillance.whatsapp.jobs.transcribe_note",
		queue="long",
		timeout=VOICE_LIMIT + 120,
		phone=phone,
		note={k: note.get(k) for k in ("media_id", "mime_type", "filename")},
		at=at,
	)


def push_voice(phone, inp):
	"""Into the number's inbox like a message, so it is handled under the lock, in order with what they send."""
	queue_message(
		{
			"id": f"voice:{inp.get('media_id') or ''}:{inp['type']}:{inp.get('stage') or ''}",
			"from": phone,
			"name": None,
			"timestamp": int(time.time()),
			"input": inp,
			"synthetic": True,
		}
	)


def transcribe_note(phone, note, at):
	"""Downloads and transcribes in a thread; meanwhile "still working" at about 2 minutes and "type it or send as
	is" at about 5, counted from when the voice note was sent (3p, 3q). The words, or a failure, go back through the
	inbox as a "transcript" message (voice.py)."""
	mid = note["media_id"]
	transcribe = voice_transcriber(data.settings())
	if not transcribe:
		push_voice(phone, {"type": "transcript", "media_id": mid, "failed": True})
		return
	pool = ThreadPoolExecutor(max_workers=1)
	future = pool.submit(transcribe, note)
	heard = error = None
	try:
		for after, stage in (*VOICE_TICKS, (VOICE_LIMIT, None)):
			try:
				heard = future.result(timeout=max(0, at + after - time.time()))
				break
			except FutureTimeout:
				if stage is None:
					error = "timed out"
				else:
					push_voice(phone, {"type": "voice_tick", "media_id": mid, "stage": stage})
			except Exception as e:
				error = str(e) or type(e).__name__
				break
	finally:
		pool.shutdown(wait=False)
	if error:
		frappe.log_error(title="WhatsApp voice note could not be transcribed", message=error)
	words, language = (heard.get("text"), heard.get("language")) if isinstance(heard, dict) else (heard, None)
	if not error and (words or "").strip():
		push_voice(phone, {"type": "transcript", "media_id": mid, "text": words, "language": language})
	else:
		push_voice(phone, {"type": "transcript", "media_id": mid, "failed": True})


def on_voice_alert(session, words, danger_signs, deaths):
	"""ctx.on_voice_alert (3s): deaths or danger signs heard in a voice note go to the desk now, before the report
	is finished. Sent the way an escalated question is (escalation numbers, else the alert numbers)."""
	staff = session.staff or {}
	who = staff.get("full_name") or session.profile_name or "Community member"
	signs = ", ".join(danger_signs or [])
	lines = [
		f"Deaths reported: {deaths}" if deaths else None,
		f"Danger signs: {signs}" if signs else None,
		f"{'Voice note transcript' if (session.draft or {}).get('transcribed') else 'Message'}: {words}",
	]
	frappe.enqueue(
		"surveillance.whatsapp.jobs.send_escalation",
		queue="short",
		question="\n".join(x for x in lines if x)[:1000],
		who=who,
		phone=session.phone,
		region=staff.get("region_label") or staff.get("region") or (session.draft or {}).get("region"),
		reason="voice_danger",
		asked_at=format_time(now_datetime()),
	)


def voice_incomplete_due():
	"""Every 15 minutes (hooks.py). 3r: a report whose questions after a voice note have gone unanswered for
	WhatsApp Settings > Voice Incomplete After (hours) is sent to the desk as "incomplete, voice note attached".
	0, the default, leaves them waiting: KRCS decides. The check itself is made under the number's lock (voice.py)."""
	hours = cint(data.settings().voice_incomplete_hours)
	if hours <= 0 or not frappe.db.table_exists(sessions.DOCTYPE):
		return
	cutoff = frappe.utils.add_to_date(now_datetime(), hours=-hours)
	phones = frappe.get_all(
		sessions.DOCTYPE,
		filters={"has_draft": 1, "modified": ["<", cutoff], "session_json": ["like", '%"voice": {%']},
		pluck="name",
		limit=500,
	)
	for phone in phones:
		push_voice(phone, {"type": "voice_abandon", "hours": hours})


def typed_incomplete_due():
	"""Every 15 minutes (hooks.py). 4o: a community report described in the reporter's own words and then left
	part-way for WhatsApp Settings > Typed Report Incomplete After (hours) goes to the Review Queue as it is.
	0, the default, leaves it waiting. Checked again under the number's lock (voice.abandoned)."""
	hours = cint(data.settings().get("incomplete_hours"))
	if hours <= 0 or not frappe.db.table_exists(sessions.DOCTYPE):
		return
	cutoff = frappe.utils.add_to_date(now_datetime(), hours=-hours)
	phones = frappe.get_all(
		sessions.DOCTYPE,
		filters={"has_draft": 1, "modified": ["<", cutoff], "session_json": ["like", '%"free": true%']},
		pluck="name",
		limit=500,
	)
	for phone in phones:
		push_voice(phone, {"type": "voice_abandon", "hours": hours, "typed": True})


def record_privacy(phone, event, version, language=None, message_id=None):
	"""Committed at once: the person is treated as having agreed, or having withdrawn, right after this."""
	frappe.get_doc(
		{
			"doctype": "WhatsApp Consent Log",
			"phone": phone,
			"event": event,
			"notice_version": version,
			"language": language,
			"message_id": message_id,
			"recorded_on": now_datetime(),
		}
	).insert(ignore_permissions=True)
	frappe.db.commit()  # nosemgrep


def numbers(value):
	"""One number per line (or comma-separated), digits only."""
	return [
		n
		for n in (
			"".join(ch for ch in part if ch.isdigit())
			for part in (value or "").replace(",", "\n").split("\n")
		)
		if n
	]


def queue_message(ev):
	"""Called by the webhook for each new message."""
	inbox = INBOX.format(ev["from"])
	frappe.cache.rpush(inbox, json.dumps(ev))
	frappe.cache.expire(frappe.cache.make_key(inbox), DAY)
	frappe.enqueue("surveillance.whatsapp.jobs.process_inbox", queue="short", phone=ev["from"])


def process_inbox(phone):
	inbox, lock = INBOX.format(phone), frappe.cache.make_key(LOCK.format(phone))
	while frappe.cache.llen(inbox):
		# SET NX EX is the atomic lock; `lock` is site-prefixed by make_key, so sites don't share it.
		if not frappe.cache.set(lock, 1, nx=True, ex=LOCK_SECONDS):  # nosemgrep
			if not wait_for_lock(phone, inbox, lock):
				return  # the worker holding the lock takes these messages too
			continue
		try:
			while raw := frappe.cache.lpop(inbox):
				frappe.cache.expire(lock, LOCK_SECONDS)
				ev = json.loads(raw)
				try:
					process_event(ev)
				except Exception:
					frappe.db.rollback()
					frappe.log_error(title="WhatsApp message failed")
					tell_failed(ev)
		finally:
			frappe.cache.delete(lock)


def wait_for_lock(phone, inbox, lock, poll=2):
	"""Another worker holds this number's lock. A live one empties the inbox within seconds of a message arriving;
	one that died leaves the lock until it expires, and without a job waiting the messages would sit there until
	the person wrote again. One job per number waits. True: the lock is free and messages are left."""
	waiter = frappe.cache.make_key(WAITER.format(phone))
	if not frappe.cache.set(waiter, 1, nx=True, ex=LOCK_SECONDS + 30):  # nosemgrep
		return False
	try:
		deadline = time.monotonic() + LOCK_SECONDS + 5
		while time.monotonic() < deadline:
			if not frappe.cache.llen(inbox):
				return False
			if frappe.cache.get(lock) is None:  # raw get: `lock` already carries the site prefix
				return True
			time.sleep(poll)
		logger().warning(f"inbox lock for {phone} still held after {LOCK_SECONDS}s")
		return False
	finally:
		frappe.cache.delete(waiter)


def tell_failed(ev):
	"""process_event failed outside the conversation (which answers its own errors), so nothing was sent."""
	try:
		lang = sessions.load(ev["from"]).lang
	except Exception:
		lang = None
	try:
		whatsapp_client().send(ev["from"], text((T.get(lang) or T["en"])["errorGeneric"]))
	except Exception:
		frappe.log_error(title="WhatsApp reply could not be sent")


def process_event(ev):
	st = data.settings()
	wa = whatsapp_client(st)
	synthetic = ev.get("synthetic")  # from a background job (voice notes), not from WhatsApp
	if not synthetic:
		try:
			wa.mark_read(ev["id"])  # before the reply, so the typing indicator can't linger after it
		except Exception:
			pass
	session = sessions.load(ev["from"])
	before = snapshot(session)
	if ev.get("name"):
		session.profile_name = ev["name"]
	ctx = make_context(st)
	# becomes the report's client_ref, so a redelivered message never creates a second report
	ctx.message_id = None if synthetic else ev.get("id")
	ctx.message_at = ev.get("timestamp") or None  # "yesterday" in a voice note counts from when it was sent
	inp, missed = ev["input"], (None if synthetic else session.undelivered)
	if not synthetic:
		session.undelivered = None
	strings = T.get(session.lang) or T["en"]
	if missed and time.time() - (missed.get("at") or 0) > DAY:
		missed = None  # too old to make sense now
	if missed and resend_instead(inp):
		# Their last reply never arrived, so this message ("hello?", "hi") answers nothing they saw: show it again.
		session.last_active = ctx.now()
		replies = [text(strings["missedReply"]), *missed["replies"]]
		logger().info(f"[resend] {len(missed['replies'])} undelivered message(s) to {pseudonym(ev['from'], ctx.pseudonym_key)}")
	else:
		replies = handle(session, inp, ctx)
		if missed and inp["type"] in ("media", "location"):
			replies = [text(strings["missedReply"]), *missed["replies"], *replies]
	who = pseudonym(ev["from"], ctx.pseudonym_key)
	try:
		sessions.save(session)
	except sessions.StaleSession:
		# A worker that took this number after our lock expired saved newer answers. Keep what this message did
		# (a report is in the database already) but not the session or its replies, which answer an older step.
		frappe.db.commit()  # nosemgrep
		logger().warning("[stale] " + json.dumps({"user": who, "msg": ev.get("id"), "version": session.version}))
		frappe.log_error(title="WhatsApp session changed by another worker; reply dropped")
		return
	log_state_change(who, before, session, inp, ev.get("id"))
	unsent = send_replies(wa, ev["from"], replies, strings["typeNumber"])
	if unsent:
		# The session has already moved on to a question they never saw; send it again with their next message.
		session.undelivered = {"at": (missed or {}).get("at") or time.time(), "replies": unsent}
		try:
			sessions.save(session)
		except sessions.StaleSession:
			logger().warning("[stale] " + json.dumps({"user": who, "msg": ev.get("id"), "undelivered": len(unsent)}))


def snapshot(session):
	return {
		"state": session.state,
		"mode": session.mode,
		"draft": bool(session.draft),
		"staff": (session.staff or {}).get("user"),
		"lang": session.lang,
	}


def log_state_change(who, before, session, inp, message_id):
	"""1h: one line in logs/whatsapp.log for each message that changes the step, the mode, the draft or the language,
	so a conversation can be followed later. The number is a pseudonym (redact.pseudonym, as in the Chatbot Query
	Log); no message text is logged, only its type."""
	after = snapshot(session)
	if after == before:
		return
	logger().info(
		"[state] "
		+ json.dumps(
			{
				"user": who,
				"msg": message_id,
				"input": inp.get("type"),
				"from": before["state"],
				"to": after["state"],
				"version": session.version,
				**{
					k: [before[k], after[k]]
					for k in ("mode", "draft", "lang")
					if before[k] != after[k]
				},
				**({"staff": "changed" if after["staff"] else "dropped"} if before["staff"] != after["staff"] else {}),
			}
		)
	)


def resend_instead(inp):
	"""Typed text that isn't a command. Commands (privacy, cancel, help, language) and emergencies are handled as
	usual; a button tap is from a message they did get; media and location are kept and the reply sent after."""
	if inp["type"] != "text" or urgent(inp):
		return False
	kw = normalize(inp.get("text"))
	return not any(kw in KEYWORDS[k] for k in ("privacy", "cancel", "help", "language"))


def send_replies(wa, to, replies, hint):
	"""In order. A menu Meta refuses goes again as numbered text; if a message can't be sent at all the rest
	are not sent either, since they would make no sense without it. Returns the messages not sent, from the one
	that failed on (empty when all went)."""
	for i, msg in enumerate(replies):
		for part in sendable(msg, hint=hint):
			try:
				wa.send(to, part)
			except WhatsAppError as e:
				# A refused token refuses the numbered text too.
				if part["kind"] not in ("buttons", "list") or e.auth:
					reply_failed(e)
					return list(replies[i:])
				frappe.log_error(title="WhatsApp menu refused, sent as text")
				try:
					for t in as_text(part, hint=hint):
						wa.send(to, t)
				except Exception as e2:
					reply_failed(e2)
					return list(replies[i:])
			except Exception as e:
				reply_failed(e)
				return list(replies[i:])
	return []


def reply_failed(error):
	"""Called inside the except block, so the Error Log keeps the traceback."""
	if isinstance(error, WhatsAppError) and error.auth:
		frappe.log_error(title="WhatsApp access token refused by Meta")
		alert_token_refused(error)
	else:
		frappe.log_error(title="WhatsApp reply could not be sent")


def alert_token_refused(error):
	"""Meta refused the token even on the retry, so nothing reaches anyone on WhatsApp, the desk included: email the
	System Managers, at most once an hour."""
	key = frappe.cache.make_key("whatsapp:token_alert")
	if not frappe.cache.set(key, 1, nx=True, ex=3600):  # nosemgrep
		return
	try:
		from frappe.utils.user import get_users_with_role

		recipients = [u for u in get_users_with_role("System Manager") if u not in ("Administrator", "Guest")]
		if not recipients:
			return
		frappe.sendmail(
			recipients=recipients,
			subject="WhatsApp replies are failing: Meta refused the access token",
			message=(
				"<p>Meta refused the access token in <b>WhatsApp Settings</b> when the bot tried to reply, and again "
				"on a retry. People writing to the WhatsApp number are not getting answers.</p>"
				f"<p>Meta said: <code>{frappe.utils.escape_html(str(error))}</code></p>"
				"<p>It can clear by itself within minutes. If it doesn't, check the token in Meta's Access Token "
				"Debugger and replace it with a permanent System User token (META_SETUP.md). Replies that failed are "
				"sent again when each person next writes.</p>"
			),
		)
	except Exception:
		frappe.log_error(title="WhatsApp token alert email could not be sent")


def make_context(st):
	return SimpleNamespace(
		data=data,
		settings=AttrDict(
			idle_minutes=cint(st.idle_minutes) or 15,
			welcome_image_url=st.welcome_image_url or None,
			privacy_version=privacy_version(),  # 6b
			privacy_policy_url=(st.get("privacy_policy_url") or "").strip() or None,  # 6h
			service_areas=[x.strip() for x in (st.get("service_areas") or "").splitlines() if x.strip()],  # 6e
		),
		now=time.time,
		knowledge=KnowledgeBase() if cint(st.answer_questions) else None,
		chatbot=chatbot_client(st),
		extractor=extraction_client(st),
		queue_transcription=queue_transcription if voice_enabled(st) else None,
		on_voice_alert=on_voice_alert,
		pseudonym_key=get_encryption_key(),
		on_privacy=record_privacy,
		on_submit=on_submit,
		on_extract=log_extraction,
		on_report_stats=log_report_stats,
		on_chatbot=log_chatbot,
		on_escalate=on_escalate,
		on_staff_session=on_staff_session,  # 6i
		on_abuse=abuse.on_abuse,  # 5f
		log_error=lambda title: frappe.log_error(title=title),
	)


def privacy_version():
	"""6b: the version people agreed to. Editing the notice in the desk (WhatsApp Message) changes it, so everyone is
	asked again; with the built-in wording it is content.PRIVACY_VERSION."""
	import hashlib

	custom = data.messages()
	words = "\n".join(
		(custom.get(k) or {}).get(lang) or "" for k in ("privacy_notice", "privacy_full") for lang in ("en", "sw")
	)
	if not words.strip():
		return PRIVACY_VERSION
	return f"{PRIVACY_VERSION}+{hashlib.sha1(words.encode()).hexdigest()[:8]}"


def on_staff_session(session, staff, event, reason=None):
	"""6i: a staff session opened by typing the number on a KRCS account. Logged, and the staff member emailed each
	time, since the check shows the number is theirs, not that they hold the phone. Returns the log's name."""
	log = "WhatsApp Staff Session"
	if event == "ended":
		name = (session.typed_staff or {}).get("log")
		if name and frappe.db.exists(log, name):
			frappe.db.set_value(log, name, {
				"status": "Ended", "ended_on": now_datetime(),
				"end_reason": {"end": "Typed end", "idle": "10 minutes without a message", "desk": "Ended by the desk"}.get(
					reason, reason or "Ended"),
			})  # fmt: skip
			frappe.db.commit()  # nosemgrep
		return name
	doc = frappe.get_doc(
		{
			"doctype": log,
			"user": staff["user"],
			"staff_number": "+" + str(session.typed_staff.number),
			"whatsapp_id": session.phone,
			"status": "Open",
			"started_on": now_datetime(),
		}
	).insert(ignore_permissions=True)
	frappe.db.commit()  # nosemgrep
	try:
		frappe.sendmail(
			recipients=[staff["user"]],
			subject="Your KRCS number was used to start a WhatsApp staff session",
			message=(
				f"<p>A staff session was started on the KRCS WhatsApp service with the number on your account "
				f"({frappe.utils.escape_html(format_phone(session.typed_staff.number))}), from another WhatsApp "
				f"account ({frappe.utils.escape_html(session.phone)}), at {now_datetime():%d %b %Y %H:%M}.</p>"
				"<p>If this wasn't you, contact the surveillance desk straight away: they can end the session "
				f"({log} {doc.name}).</p>"
			),
		)
	except Exception:
		frappe.log_error(title="WhatsApp staff session email could not be sent")
	return doc.name


def on_submit(report, session, media, extraction=None, transcript=None):
	if session.typed_staff and session.typed_staff.get("log"):  # 6i: what was done in the session
		log = session.typed_staff["log"]
		done = frappe.db.get_value("WhatsApp Staff Session", log, "activity") or ""
		frappe.db.set_value("WhatsApp Staff Session", log, "activity", f"{done}\nSent {report['name']}".strip())
	frappe.enqueue(
		"surveillance.whatsapp.jobs.after_submit",
		queue="default",
		report=report["name"],
		media=[dict(m) for m in media],
		phone=session.phone,
		reporter_role=(session.staff or {}).get("role"),
		danger_signs=list((extraction or {}).get("danger_signs") or []),
		lang=session.lang,
		transcript=transcript_text(report["name"], session, transcript),
	)


def transcript_text(report, session, transcript):
	"""6j: the conversation that produced the report, redacted. A community member appears by pseudonym."""
	if not transcript:
		return None
	if session.staff:
		who = f"{session.staff.get('full_name') or session.staff.get('user')} (staff)"
	else:
		who = abuse.ref_of(session.phone)  # the same reference as in the logs and the trust score
	lines = [f"WhatsApp conversation for {report}", f"Reporter: {who}", ""]
	for row in transcript:
		at, side, words = row[0], row[1], row[2]
		when = time.strftime("%d %b %Y %H:%M", time.gmtime((at or 0) + 3 * 3600))  # Nairobi time
		lines.append(f"[{when}] {'Reporter' if side == 'in' else 'KRCS bot'}: {redact(words)}")
	return "\n".join(lines)


def attach_transcript(report, transcript):
	"""A private text file on the report, with an Attachments row, so media retention removes it with the rest."""
	try:
		f = frappe.get_doc(
			{
				"doctype": "File",
				"file_name": f"whatsapp-conversation-{report}.txt",
				"content": transcript.encode(),
				"is_private": 1,
				"attached_to_doctype": "Case Report",
				"attached_to_name": report,
			}
		).insert(ignore_permissions=True)
		doc = frappe.get_doc("Case Report", report)
		doc.append("attachments", {"attachment_type": "Attachment", "file": f.file_url,
			"text_content": "WhatsApp conversation (redacted)"})  # fmt: skip
		doc.save(ignore_permissions=True)
		frappe.db.commit()  # nosemgrep
	except Exception:
		frappe.log_error(title=f"WhatsApp conversation could not be attached to {report}")


def after_submit(report, media, phone, reporter_role=None, danger_signs=None, lang=None, transcript=None):
	failed = attach_media(report, media) if media else 0
	if transcript:
		attach_transcript(report, transcript)
	if failed:
		tell_reporter_media_failed(report, phone, failed, lang)
	if cbs.writes_back(report):  # a community report: CBS escalates it (cbs.py)
		cbs.queue(report, danger_signs)
	else:
		notify_desk(report, phone, reporter_role, danger_signs)


def tell_reporter_media_failed(report, phone, failed, lang=None):
	"""They were told the report was received, and they wrote moments ago, so a plain message reaches them."""
	strings = T.get(lang) or T["en"]
	try:
		whatsapp_client().send(phone, text(strings["mediaNotSaved"](report, failed)))
	except Exception:
		frappe.log_error(title=f"WhatsApp reporter not told about media on {report}")


def log_extraction(report, session, draft):
	"""One line per free-text report in logs/whatsapp.log: what was extracted and what the reporter kept. The
	share changed by reporters is the correction rate the AI/ML spec tracks per extractor version (§7.1)."""
	x = draft.extraction

	def final(k):
		return draft.symptoms if k == "symptoms" else draft.get(k)

	fields = {
		k: {"extracted": v, "kept": final(k) == v, "confidence": x.confidence.get(k)}
		for k, v in x.filled.items()
	}
	logger().info(
		"[extract] "
		+ json.dumps(
			{
				"report": report["name"],
				"extractor": x.extractor,
				"threat": x.threat,
				"danger_signs": x.danger_signs,
				"fields": fields,
				"asked": draft.followups,
			}
		)
	)


def log_report_stats(report, session, draft, seconds):
	"""One line per report in logs/whatsapp.log: how long it took and how many messages the reporter sent,
	to measure the time to submit a report (community and staff, free text and step by step)."""
	logger().info(
		"[report] "
		+ json.dumps(
			{
				"report": report["name"],
				"mode": session.mode,
				"free_text": bool(draft.free),
				"messages": draft.messages or 0,
				"seconds": seconds,
				"asked": draft.followups if draft.free else None,
			}
		)
	)


def attach_media(report, media):
	"""Photos, voice notes, videos and documents become private Files on the report, plus an Attachments row
	each. A file that fails is skipped, logged and noted on the report; the report stays.
	Returns how many failed."""
	wa = whatsapp_client()
	rows = []
	failed = 0
	for i, m in enumerate(media, 1):
		try:
			content, mime = wa.download_media(m["media_id"])
			mime = (mime or m.get("mime_type") or "").split(";")[0].strip().lower()
			if mime not in MEDIA_TYPES:  # the conversation checked what WhatsApp declared; this is what arrived
				raise ValueError(f"File type not accepted: {mime}")
			ext = MEDIA_TYPES[mime]
			f = frappe.get_doc(
				{
					"doctype": "File",
					"file_name": m.get("filename") or f"whatsapp-{report}-{i}.{ext}",
					"content": content,
					"is_private": 1,
					"attached_to_doctype": "Case Report",
					"attached_to_name": report,
				}
			).insert(ignore_permissions=True)
			kind = ATTACHMENT_TYPES.get(m.get("kind"), "Attachment")
			row = {"attachment_type": kind, "file": f.file_url, "text_content": m.get("caption")}
			if m.get("transcript"):  # read in the conversation: surveillance.transcription skips rows with a status
				row.update({"transcript": m["transcript"], "transcript_status": "Done",
					"transcript_language": m.get("transcript_language"), "transcribed_on": frappe.utils.now_datetime()})
			if m.get("consent"):  # answered in the bot (RConsent)
				row.update({"people_shown": m.get("people_shown") or 0, "consent": m["consent"],
					"consent_recorded_on": frappe.utils.now_datetime()})
			rows.append(row)
		except MediaTooLarge as e:
			failed += 1
			logger().warning(f"media over the size limit on {report}: {e}")
		except Exception:
			failed += 1
			frappe.log_error(title=f"WhatsApp media could not be attached to {report}")
	if failed:
		rows.append(
			{
				"attachment_type": "Text Note",
				"text_content": f"{failed} of {len(media)} WhatsApp attachment(s) could not be saved.",
			}
		)
	if rows:
		doc = frappe.get_doc("Case Report", report)
		for row in rows:
			doc.append("attachments", row)
		doc.save(ignore_permissions=True)
		# Keep the attachments even if the desk alert that follows fails.
		frappe.db.commit()  # nosemgrep
	return failed


def notify_desk(report, phone, reporter_role=None, danger_signs=None):
	"""One alert per new report to the desk numbers in WhatsApp Settings.
	A number that hasn't written to the bot in the last 24 hours can only receive an approved template."""
	st = data.settings()
	to_numbers = numbers(st.notify_numbers)
	if not to_numbers:
		return
	r = frappe.db.get_value(
		"Case Report",
		report,
		[
			"name",
			"symptom_tags",
			"location_name",
			"region",
			"latitude",
			"longitude",
			"affected_count",
			"reporter_name",
			"phone_number",
		],
		as_dict=True,
	)
	region = frappe.db.get_value("Region", r.region, "region_name") or r.region
	where = ", ".join(x for x in (r.location_name, region) if x)
	pin = f" https://maps.google.com/?q={r.latitude},{r.longitude}" if r.latitude is not None else ""
	# The number on the report: for a WhatsApp username user, the one they typed (1j), or none.
	number = format_phone(r.phone_number.lstrip("+")) if r.phone_number else "(no number: WhatsApp username)"
	who = f"{r.reporter_name}{f' ({reporter_role})' if reporter_role else ''} {number}"
	params = [
		r.name,
		(r.symptom_tags or "—")[:200],
		f"{where or '—'}{pin}",
		str(r.affected_count or "—"),
		who,
		", ".join(danger_signs or [])[:200] or "None noted",
	]
	if st.notify_template:
		msg = {
			"kind": "template",
			"name": st.notify_template,
			"lang": st.notify_template_language or "en",
			"params": params,
		}
	else:
		msg = text(
			f"*New surveillance report {params[0]}*\n\n• What: {params[1]}\n• Where: {params[2]}\n"
			f"• Affected: {params[3]}\n• Reporter: {params[4]}"
			+ (f"\n• *Danger signs:* {', '.join(danger_signs)}" if danger_signs else "")
		)
	_send_all(to_numbers, msg, "WhatsApp desk alert failed", purpose="desk_alert", ref=r.name)


def log_chatbot(request, response, session):
	"""A question answered without the Knowledge Base (refused, a report, a count question, a greeting) still gets
	its Chatbot Query Log record, the source of the SRS acceptance metrics; knowledge_base.ask writes the others.
	The question is redacted and a community member's number is a pseudonym. Read access needs view_chatbot_logs."""
	chatbot_log.log_conversation(
		request,
		response,
		channel="WhatsApp",
		user=(session.staff or {}).get("user"),
		escalated_to=_escalation_target(),
	)


def _escalation_target():
	st = data.settings()
	to = numbers(st.escalation_numbers) or numbers(st.notify_numbers)
	return ", ".join(to) if to else "WhatsApp escalation desk (no number set)"


def on_escalate(question, session, request, reason, error=None, response=None):
	staff = session.staff or {}
	logged = chatbot_log.find_by_correlation(request.get("request_id"))
	if error and not logged:  # failed before knowledge_base.ask wrote its record
		chatbot_log.log_conversation(
			request, None, channel="WhatsApp", user=staff.get("user"), error=error, escalated_to=_escalation_target()
		)
	else:
		chatbot_log.update(
			logged,
			escalated_to_human=1,
			escalated_to=_escalation_target(),
		)
	if staff:
		who = staff.get("full_name") + (f" ({staff['role']})" if staff.get("role") else "")
	else:
		who = session.profile_name or "Community member"
	logger().info(
		"[escalate] "
		+ json.dumps(
			{
				"request_id": request["request_id"],
				"user": request["user_ref"],
				"reason": reason,
				"error": error,
				"question": redact(question),
			}
		)
	)
	frappe.enqueue(
		"surveillance.whatsapp.jobs.send_escalation",
		queue="short",
		question=question,
		who=who,
		phone=session.phone,
		region=staff.get("region_label") or staff.get("region"),
		reason=reason,
		asked_at=format_time(now_datetime()),
	)


def format_time(when):
	return when.strftime("%d %b %Y %H:%M")


def reason_label(reason):
	"""Unknown reasons still read as words: the Knowledge Base can add new ones. Its details after ":" or "|"
	(document names, trusted sources) stay in the Chatbot Query Log."""
	reason = re.split(r"[:|]", reason or "")[0]
	return ESCALATION_REASONS.get(reason) or (reason or "—").replace("_", " ")


def send_escalation(question, who, phone, region, reason, asked_at=None):
	"""With an approved template it reaches anyone (AI/ML §6.2). Without one it is plain text, which only
	reaches numbers that messaged the bot in the last 24 hours.
	asked_at is when the person asked, because a late delivery would otherwise look like a new question."""
	st = data.settings()
	to_numbers = numbers(st.escalation_numbers) or numbers(st.notify_numbers)
	if not to_numbers:
		return
	sender = f"{who} {format_phone(phone)}"
	why = reason_label(reason)
	asked_at = asked_at or format_time(now_datetime())
	if st.escalation_template:
		msg = {
			"kind": "template",
			"name": st.escalation_template,
			"lang": st.notify_template_language or "en",
			"params": [sender, region or "—", why, (question or "—")[:TEMPLATE_QUESTION_CHARS], asked_at],
		}
	else:
		msg = text(
			f"*Question needs a reply*\n\n• From: {sender}\n• Region: {region or '—'}\n"
			f"• Why: {why}\n• Asked: {asked_at}\n\n{question[:1000]}"
		)
	_send_all(to_numbers, msg, "WhatsApp escalation failed", purpose="escalation")


def _send_all(to_numbers, msg, error_title, purpose=None, ref=None):
	"""The [sent] line gives the message ID that record_statuses later reports on."""
	wa = whatsapp_client()
	for to in to_numbers:
		try:
			sent = wa.send(to, msg) or {}
			message_id = ((sent.get("messages") or [{}])[0]).get("id")
			logger().info(
				"[sent] " + json.dumps({"id": message_id, "to": to, "purpose": purpose, "ref": ref})
			)
		except Exception:
			frappe.log_error(title=f"{error_title}: {to}")


def record_statuses(statuses):
	"""One line per delivery update in logs/whatsapp.log (SRS R71). A failed message also goes to the Error Log:
	131047 means the number has not written in 24 hours and needs a template."""
	for st in statuses:
		logger().info("[delivery] " + json.dumps(st))
		if st["status"] == "failed":
			codes = ", ".join(str(e["code"]) for e in st["errors"]) or "no code"
			frappe.log_error(
				title=f"WhatsApp message not delivered ({codes})", message=json.dumps(st, indent=1)
			)
