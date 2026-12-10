"""Voice notes, read in the background (PLAN.md Step 3).

The person may watch the chat or put the phone down: neither the report nor the conversation waits for the speech
service. A voice note is saved on the draft at once, answered at once ("Got your voice note..."), and sent for
transcription by ctx.queue_transcription (jobs.transcribe_note), outside this number's lock. What the job finds comes
back later through the same inbox as a message would, as one of these inputs:

	{"type": "transcript", "media_id", "text", "language"}    or {"type": "transcript", "media_id", "failed": True}
	{"type": "voice_tick", "media_id", "stage": "slow"|"late"}  at about 2 and 5 minutes, while it is still running
	{"type": "voice_abandon"}                                  follow-up questions unanswered (jobs.voice_incomplete_due)

s.voice keeps the notes: {notes: [{id, at, kind, step, status, text, language, typed, used, seen}], typed: [...],
nudged, offered, check, conflict, back}. kind: "describe" (the community member's own words), "step" (one answer
in the form) or "question" (the Ask screen).
"""

import re
from datetime import datetime

from surveillance.whatsapp.conversation import area
from surveillance.whatsapp.conversation.core import (
	EAT,
	MIN,
	STATES,
	AttrDict,
	L,
	State,
	_call,
	go,
	nairobi_date,
	normalize,
	quiet,
	region_label,
	show_date,
	stay,
	sub_county_label,
	symptom_labels,
	t,
	to_media,
)
from surveillance.whatsapp.conversation.steps import (
	BACK_TO,
	STEP_FIELD,
	after,
	choose,
	first_missing,
	missing_steps,
	set_place,
)
from surveillance.whatsapp.extract import extract_report
from surveillance.whatsapp.messages import location_request, text

EVENTS = ("transcript", "voice_tick", "voice_abandon")
BUTTONS = ("voice_type", "voice_send")

# A voice note answering one of these steps moves the form on (3f); the answer is filled in from the transcript.
# Region, sub-county and the place are picked from lists or a pin, so a voice note there is only attached.
SUB_STEPS = {"r_symptoms_more": "r_symptoms", "r_onset_date": "r_onset"}
# Typed and spoken disagree: asked once, for these (3l). Elsewhere the typed answer stands.
ASK_ON_CONFLICT = ("onset_date", "affected_count", "deaths_count")
PLACE_FIELDS = ("region", "sub_county", "location_name")
MIN_WORDS = 3  # fewer words than this are read back to be checked (3n)


def enabled(ctx):
	return bool(getattr(ctx, "queue_transcription", None))


def _voice(s):
	if not s.voice:
		s.voice = AttrDict(notes=[], typed=[], nudged=False, offered=False, check=None, conflict=None, back=None)
	return s.voice


def pending(s):
	return [n for n in (s.voice or {}).get("notes") or [] if n.status == "pending" and not n.typed]


def wanted(s, inp, ctx):
	"""A voice note read in the background: in a report's free description or one of its steps, or on Ask."""
	if inp["type"] != "media" or inp.get("kind") != "audio" or not enabled(ctx):
		return False
	if s.state == "welcome":  # a community member's first message, held through the privacy notice too (3d)
		return not s.staff and not s.draft and bool(s.lang)
	if s.state in ("r_describe", "r_voice_wait"):
		return len(normalize(inp.get("caption"))) < 3  # a typed caption is read instead, as before
	if s.state in STEP_FIELD or s.state in SUB_STEPS:
		return bool(s.draft)
	return s.state == "ask"


def clock(at):
	return datetime.fromtimestamp(at, EAT).strftime("%H:%M")


def _ack(s, key):
	return choose(s, t(s)[key], [{"id": "voice_type", "title": t(s)["voiceTypeInstead"]}])


def receive(s, inp, ctx):
	"""3b, 3c: saved on the draft and sent for transcription; answered at once, never after the service."""
	v = _voice(s)
	if any(n.id == inp.get("media_id") for n in v.notes):
		return quiet()  # WhatsApp delivered it twice
	at = getattr(ctx, "message_at", None) or ctx.now()
	if s.state == "welcome":  # it is a report: started as "Community member" would start it
		from surveillance.whatsapp.conversation.report import start_report

		s.mode, s.staff = "community", None
		start_report(s, ctx)
		s.state = "r_describe"
	if s.state == "ask":
		kind, step = "question", "ask"
	elif s.state in ("r_describe", "r_voice_wait"):
		kind, step = "describe", "r_describe"
	else:
		kind, step = "step", SUB_STEPS.get(s.state, s.state)
	waiting = [n for n in pending(s) if n.kind == kind and n.step == step]
	v.notes.append(AttrDict(id=inp["media_id"], at=at, kind=kind, step=step, status="pending", seen=s.last_active))
	if s.draft:
		m = to_media(inp)
		m.awaiting = True
		s.draft.media.append(m)
	_call(ctx, "queue_transcription", phone=s.phone, note=dict(inp), at=at)
	if waiting:  # 3i: one more for the same answer; the transcripts are joined in order
		return quiet(text(t(s)["voiceAnother"]))
	if kind == "question":
		return quiet(_ack(s, "voiceQuestionAck"))
	if kind == "describe":
		return go("r_voice_wait", _ack(s, "voiceAck"))
	field = STEP_FIELD[step]
	s.draft.voiced = {**(s.draft.voiced or {}), field: "pending"}
	return go(after(s, step, ctx), _ack(s, "voiceStepAck"))


class RVoiceWait(State):
	"""3e: while a community member's description is being read, only the pin is asked for, and a photo offered.
	Typed words are kept and read together with the transcript (3h)."""

	def prompt(self, s, ctx):
		tip = f"\n_{area.photo_tip(s, ctx)}_"  # 6g
		if s.draft.latitude is None:
			return [location_request(t(s)["voiceWaitPlace"] + tip)]
		return [text(t(s)["voiceWaitPhoto"] + tip)]

	def on(self, s, inp, choice, ctx):
		if inp["type"] == "location":
			set_place(s, inp, ctx)
			return quiet(text(f"{t(s)['voicePlaceSaved']}\n_{area.photo_tip(s, ctx)}_"))
		if inp["type"] == "media":
			s.draft.media.append(to_media(inp))
			if inp.get("caption"):
				s.draft.notes.append(inp["caption"])
			return quiet(text(t(s)["voicePhotoSaved"]))
		if inp["type"] == "text" and len(normalize(inp.get("text"))) >= 3:
			if not pending(s):  # read already (it failed): typed words are the description now
				from surveillance.whatsapp.conversation.free_text import describe

				return describe(s, inp["text"], ctx)
			_voice(s).typed.append(inp["text"].strip())
			return quiet(text(t(s)["voiceTypedAdded"]))
		return None


def button(s, bid, ctx):
	if bid == "voice_send":
		return send_as_is(s, ctx)
	return type_instead(s, ctx)


def type_instead(s, ctx):
	"""3h: what they type is used; the transcript, when it comes, is only kept with the voice note."""
	notes = pending(s)
	if not notes:
		return stay(text(t(s)["voiceAlreadyRead"]))
	for n in notes:
		n.typed = True
	_voice(s).nudged = s.voice.offered = False
	kinds = {n.kind for n in notes}
	if "question" in kinds and s.state == "ask":
		return quiet(text(t(s)["voiceTypeQuestion"]))
	if "describe" in kinds and s.draft:
		typed, s.voice.typed = s.voice.typed, []
		if typed:
			from surveillance.whatsapp.conversation.free_text import describe

			return describe(s, "\n".join(typed), ctx)
		return go("r_describe")
	step = next((n.step for n in notes if n.kind == "step"), None)
	if step and s.draft:
		s.draft.voiced = {k: v for k, v in (s.draft.voiced or {}).items() if k != STEP_FIELD[step]}
		return go(step)
	return stay()


def send_as_is(s, ctx):
	"""3q: the report goes now, with the voice note, marked as awaiting transcription. Required fields still missing
	are left empty (data.create_report lets this one report through); the desk reads the transcript on the attachment
	(surveillance.transcription transcribes it there)."""
	if not s.draft:
		return stay(text(t(s)["voiceAlreadyRead"]))
	from surveillance.whatsapp.conversation.report import needs_consent, submit

	s.draft.awaiting_transcription = True
	if not s.draft.reporter_name and s.profile_name:
		s.draft.reporter_name = s.profile_name[:140]
	for n in pending(s):
		n.typed = True  # the transcript has nowhere to go now
	if needs_consent(s):  # the attachments question still comes first; it then sends the report
		return go("r_consent")
	return submit(s, ctx)


def event(s, inp, ctx):
	"""A transcript, a tick or an abandoned report, from the background. Never touches last_active: these are not
	the person writing."""
	from surveillance.whatsapp.conversation.privacy import needs_notice

	if needs_notice(s, ctx):
		return []
	if inp["type"] == "voice_abandon":
		return abandoned(s, inp, ctx)
	note = next((n for n in (s.voice or {}).get("notes") or [] if n.id == inp.get("media_id")), None)
	if not note or note.status != "pending":
		return []  # unknown, read already, or a tick after the transcript
	if inp["type"] == "voice_tick":
		return tick(s, note, inp.get("stage"))
	return arrived(s, note, inp, ctx)


def tick(s, note, stage):
	v = s.voice
	if note.typed:
		return []
	if stage == "slow" and not v.nudged:  # 3p
		v.nudged = True
		return [text(t(s)["voiceSlow"])]
	if stage == "late" and not v.offered:  # 3q
		v.offered = True
		if note.kind == "question" or not s.draft:
			return [_ack(s, "voiceLateQuestion")]
		opts = [
			{"id": "voice_type", "title": t(s)["voiceTypeIt"]},
			{"id": "voice_send", "title": t(s)["voiceSendAsIs"]},
		]
		return [choose(s, t(s)["voiceLate"], opts)]
	return []


def arrived(s, note, inp, ctx):
	note.status = "failed" if inp.get("failed") else "done"
	note.text = re.sub(r"\s+", " ", str(inp.get("text") or "")).strip()
	note.language = inp.get("language")
	if s.draft:
		for m in s.draft.media or []:
			if m.get("media_id") == note.id and note.text:
				m["transcript"], m["transcript_language"] = note.text, note.language
				m["awaiting"] = False
	if note.typed:
		return []  # they typed it instead: the transcript stays with the voice note only
	batch = [n for n in s.voice.notes if n.kind == note.kind and n.step == note.step and not n.typed and not n.used]
	if any(n.status == "pending" for n in batch):
		return []  # 3i: answered once the last of them is read
	for n in batch:
		n.used = True
	s.voice.nudged = s.voice.offered = False
	words = " ".join(n.text for n in sorted(batch, key=lambda n: n.at) if n.status == "done" and n.text)
	first = min(batch, key=lambda n: n.at)
	if note.kind != "question" and not s.draft:
		return []  # cancelled or sent meanwhile
	if len(normalize(words)) < 3:
		return failed(s, first, ctx)
	if len(words.split()) < MIN_WORDS:  # 3n
		s.voice.check = AttrDict(words=words, note=first.id, back=s.state)
		return run_result(s, go("voice_check", *_about(s, first)), ctx)
	return run_result(s, use(s, first, words, ctx), ctx)


def run_result(s, res, ctx):
	from surveillance.whatsapp.conversation.core import run

	return run(s, res, ctx)


def _moved_on(s, note):
	"""They wrote since the voice note, or it is no longer the step it answered."""
	if note.kind == "describe":  # a pin or photo sent while waiting is what was asked for (3e)
		return s.state != "r_voice_wait"
	return s.last_active != note.seen or s.state != note.step


def _about(s, note):
	"""3o: a message arriving after they moved on says which voice note it is about."""
	return [text(t(s)["voiceAbout"](clock(note.at)))] if _moved_on(s, note) or note.kind == "step" else []


def failed(s, note, ctx):
	if note.kind == "question":
		return run_result(s, quiet(text(t(s)["voiceFailedQuestion"])), ctx)
	if note.kind == "step":
		field = STEP_FIELD[note.step]
		s.draft.voiced = {**(s.draft.voiced or {}), field: "missing"}
		return run_result(s, stay(*_about(s, note), text(t(s)["voiceFailedStep"])), ctx)
	typed, s.voice.typed = s.voice.typed, []
	if typed:  # 3h: what they typed meanwhile is the description
		from surveillance.whatsapp.conversation.free_text import describe

		return run_result(s, describe(s, "\n".join(typed), ctx), ctx)
	if s.state == "r_voice_wait":
		return run_result(s, go("r_describe", text(t(s)["voiceFailed"])), ctx)
	return run_result(s, stay(*_about(s, note), text(t(s)["voiceFailedSaved"])), ctx)


def use(s, note, words, ctx):
	"""Words read from the note(s) whose first is `note`: a question is answered; report words are used as typed
	words would be when nothing has moved on (3j), otherwise merged into the draft (3k)."""
	if note.kind == "question":
		from surveillance.whatsapp.conversation.ask import ask_question

		res = ask_question(s, words, ctx, stay=s.state != "ask")
		return {**res, "say": [*_about(s, note), *res.get("say", [])]}
	typed, s.voice.typed = s.voice.typed, []
	words_all = "\n".join([words, *typed])
	x = extract_report(words_all, ctx, nairobi_date(note.at), s.lang)  # 3m: "yesterday" from when it was sent
	alert(s, words_all, x, ctx)
	if note.kind == "describe" and not _moved_on(s, note):  # 3j
		from surveillance.whatsapp.conversation.free_text import _clip, describe

		if s.draft.latitude is not None:  # the pin sent while waiting says where, not the words
			x = {**x, "fill": {k: v for k, v in x["fill"].items() if k not in PLACE_FIELDS}}
		s.draft.transcribed = True
		res = describe(s, words_all, ctx, x)
		res["say"].insert(0, text(t(s)["heard"](_clip(words, 800))))
		return res
	return merge(s, note, words_all, x, ctx)


def merge(s, note, words, x, ctx):
	"""3k, 3l: only empty fields are filled. A typed answer the voice note confirms is kept without asking; a vague
	voice note (below the autofill threshold, so only "offered") never overrides one; a clear disagreement is asked
	about once."""
	d = s.draft
	focus = STEP_FIELD.get(note.step)
	values = dict(x["fill"])
	if focus and focus not in values and focus in x["offered"]:
		values[focus] = x["offered"][focus]  # the answer to the question it was sent for
	if note.kind == "describe" and not d.description:
		d.description = words
		d.transcribed = True
		d.free = True
		d.extraction = AttrDict(
			extractor=x["extractor"], threat=x["threat"], danger_signs=x["danger_signs"], diseases=x["diseases"],
			notes=x["notes"], confidence=x["confidence"], evidence=x["evidence"], filled={},
		)  # fmt: skip
	added, conflict = [], None
	for field, value in values.items():
		if field == "symptoms":
			new = [v for v in value if v not in d.symptoms]
			if new:
				d.symptoms = [*d.symptoms, *new]
				added.append(show(s, field, new, ctx))
			continue
		now = d[field]
		if now is None or now == "":
			d[field] = value
			added.append(show(s, field, value, ctx))
			if d.extraction and d.extraction.filled is not None:
				d.extraction.filled[field] = value
		elif now != value and field in ASK_ON_CONFLICT and not conflict and not (d.voiced or {}).get(field):
			conflict = AttrDict(field=field, value=value, typed=now)
	if focus:
		d.voiced = {**(d.voiced or {}), focus: "done" if d[focus] not in (None, "", []) else "missing"}
	if d.free:
		d.followups = missing_steps(s, ctx)
	say = [*_about(s, note), text(t(s)["voiceAdded"](", ".join(added)) if added else t(s)["voiceNothingNew"])]
	if focus and d.voiced[focus] == "missing":
		say.append(text(t(s)["voiceNotFound"]))
	if conflict:
		s.voice.conflict = conflict
		s.voice.back = s.state
		return go("voice_conflict", *say)
	return go(next_state(s, ctx), *say)


def next_state(s, ctx):
	"""Where to go after the draft changed underneath: on, if the step they are on was just answered (3k)."""
	here = BACK_TO.get(s.state, False)
	if here is False:
		return s.state
	step = here or s.state
	field = STEP_FIELD.get(step)
	if field and s.draft[field] not in (None, "", []):
		return first_missing(s, ctx) if s.draft.free else after(s, step, ctx)
	return s.state


def show(s, field, value, ctx):
	"""How a value reads in "From your voice note I added: ...": fever, 4 affected, started 08/12/2026."""
	symptoms = ctx.data.catalog()["symptoms"]
	ph = t(s)["voicePhrases"]
	if field == "symptoms":
		return symptom_labels(value, symptoms).lower()
	if field in ph:
		return ph[field](show_date(value) if field == "onset_date" else value)
	if field == "region":
		return region_label(value, ctx)
	if field == "sub_county":
		return sub_county_label(s.draft.region, value, ctx)
	if field in ("category", "age_group", "animal_exposure"):
		return L(s, field, value)
	return str(value)


def alert(s, words, x, ctx):
	"""3s: deaths or danger signs in a voice note reach the desk at once, not when the report is finished."""
	d = s.draft
	deaths = (x["fill"].get("deaths_count") or 0) if d else 0
	if not d or d.voice_alerted or not (x["danger_signs"] or deaths):
		return
	d.voice_alerted = True
	_call(ctx, "on_voice_alert", session=s, words=words, danger_signs=list(x["danger_signs"]), deaths=deaths)


class VoiceCheck(State):
	"""3n: a short transcript is read back before it is used."""

	def options(self, s, ctx):
		return [
			{"id": "yes", "title": t(s)["voiceYes"], "aliases": ["yes", "ndiyo", "sawa", "correct"]},
			{"id": "type", "title": t(s)["voiceTypeInstead"], "aliases": ["no", "hapana", "type"]},
		]

	def prompt(self, s, ctx):
		return [choose(s, t(s)["voiceHeard"](s.voice.check.words), self.options(s, ctx))]

	def on(self, s, inp, choice, ctx):
		c = s.voice.check
		note = next(n for n in s.voice.notes if n.id == c.note)
		s.voice.check = None
		s.state = c.back  # where they were when it arrived
		if choice == "yes":
			if note.kind != "question" and not s.draft:
				return go(c.back)
			return use(s, note, c.words, ctx)
		if choice == "type":
			if note.kind == "question":
				return quiet(text(t(s)["voiceTypeQuestion"]))
			if note.kind == "describe":
				return go("r_describe")
			s.draft.voiced = {k: v for k, v in (s.draft.voiced or {}).items() if k != STEP_FIELD[note.step]}
			return go(note.step)
		s.voice.check = c
		s.state = "voice_check"
		return None


class VoiceConflict(State):
	"""3l: "Your voice note says it started Monday. Use that?" (Yes / Keep ...), asked once."""

	def options(self, s, ctx):
		c = s.voice.conflict
		keep = show(s, c.field, c.typed, ctx).split(" ")[0] if c.field != "onset_date" else show_date(c.typed)
		return [
			{"id": "yes", "title": t(s)["voiceYes"], "aliases": ["yes", "ndiyo", "sawa"]},
			{"id": "keep", "title": t(s)["voiceKeep"](keep)[:20], "aliases": ["keep", "no", "hapana", "baki"]},
		]

	def prompt(self, s, ctx):
		c = s.voice.conflict
		return [choose(s, t(s)["voiceConflict"](show(s, c.field, c.value, ctx)), self.options(s, ctx))]

	def on(self, s, inp, choice, ctx):
		if choice not in ("yes", "keep"):
			return None
		c, back = s.voice.conflict, s.voice.back
		s.voice.conflict = s.voice.back = None
		if choice == "yes" and s.draft:
			s.draft[c.field] = c.value
			s.draft.voiced = {**(s.draft.voiced or {}), c.field: "done"}
		s.state = back
		return go(next_state(s, ctx) if s.draft else back)


def abandoned(s, inp, ctx):
	"""3r: the questions after a voice note went unanswered for `hours`: the report goes to the desk as it is,
	"incomplete, voice note attached". Only when KRCS turns it on (WhatsApp Settings, Voice Incomplete After)."""
	hours = inp.get("hours") or 0
	d = s.draft
	notes = [n for n in (s.voice or {}).get("notes") or [] if n.kind != "question" and not n.typed]
	# 4o, typed reports (jobs.typed_incomplete_due): a community report described in words, with no voice note.
	started = (not notes and d and d.free and d.description) if inp.get("typed") else notes
	if not hours or not d or not started or s.state in ("r_done", "r_review", "r_consent", "r_duplicate", "r_same_event"):
		return []
	if ctx.now() - (s.last_active or 0) < hours * 60 * MIN:
		return []
	from surveillance.whatsapp.conversation.core import run
	from surveillance.whatsapp.conversation.report import submit

	d.awaiting_transcription = any(n.status == "pending" for n in notes)
	d.incomplete = True
	if inp.get("typed"):
		d.flags = [*(d.flags or []), "abandoned"]
	if not d.reporter_name and s.profile_name:
		d.reporter_name = s.profile_name[:140]
	return run(s, submit(s, ctx), ctx)


STATES.update({"r_voice_wait": RVoiceWait(), "voice_check": VoiceCheck(), "voice_conflict": VoiceConflict()})
