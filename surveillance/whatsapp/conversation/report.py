"""Starting a report, the review, the duplicate check, editing, saving it and what the reporter sees afterwards."""

import json
import re

from surveillance.whatsapp import content as C
from surveillance.whatsapp.conversation.core import (
	AttrDict,
	L,
	State,
	_call,
	go,
	home,
	nairobi_date,
	is_number,
	lookup_staff,
	nav,
	normalize,
	paging,
	reporter_number,
	sender_ref,
	quiet,
	ref_from,
	region_label,
	show_date,
	split_text,
	stay,
	sub_county_label,
	symptom_labels,
	t,
	to_media,
)
from surveillance.whatsapp.conversation import conduct, questions, transcript, understand
from surveillance.whatsapp.conversation.free_text import _clip, advice_for, describe, extraction_note
from surveillance.whatsapp.conversation.status import one_report, verified_number
from surveillance.whatsapp.conversation.voice import pending as voice_pending
from surveillance.whatsapp.conversation.steps import (
	active_steps,
	area_locked,
	ask,
	choose,
	first_step,
	missing_steps,
	new_draft,
	set_place,
	step_name,
)
from surveillance.whatsapp.extract import extract_report
from surveillance.whatsapp.messages import text


class RDescribe(State):
	"""Community members first describe what is happening in their own words (AI/ML §1.4, SRS H.12)."""

	def options(self, s, ctx):
		return [
			{
				"id": "guided",
				"title": t(s)["describeGuided"],
				"aliases": ["step by step", "steps", "hatua kwa hatua", "hatua"],
			}
		]

	def prompt(self, s, ctx):
		return [choose(s, t(s)["describe"], self.options(s, ctx))]

	def on(self, s, inp, choice, ctx):
		if choice == "guided":
			s.draft.free = False
			return go(first_step(s, ctx))
		if inp["type"] == "media":
			s.draft.media.append(to_media(inp))
			if len(normalize(inp.get("caption"))) >= 3:
				return describe(s, inp["caption"], ctx)
			# Voice notes are read in the background when that is on (voice.py), before this step sees them.
			body = t(s)["describeVoice"] if inp.get("kind") == "audio" else t(s)["describeMedia"]
			return quiet(choose(s, body, self.options(s, ctx)))
		if inp["type"] == "location":
			set_place(s, inp, ctx)
			return quiet(choose(s, t(s)["describeLocation"], self.options(s, ctx)))
		if inp["type"] == "text" and len(normalize(inp.get("text"))) >= 3:
			return described(s, inp, ctx)
		return None


def described(s, inp, ctx):
	"""The first message, read as a whole (4d, 4l): flags for the desk, another language passed to a person, and a
	question asked with the report answered before the report goes on."""
	from surveillance.whatsapp.conversation import understand

	value = inp["text"]
	d = s.draft
	understand.said(s, value)
	if understand.flags_for(s, inp, value):
		d.description = value.strip()
		d.other_language_told = True
		offer = [{"id": "u_handoff", "title": t(s)["handoffButton"]}, *RDescribe().options(s, ctx)]
		return quiet(text(t(s)["otherLanguage"]), choose(s, t(s)["otherLanguageOffer"], offer))
	_, question = understand.split_question(value) if ctx.knowledge else (value, None)
	res = describe(s, value, ctx)
	if not question or res.get("go") == "r_not_report":
		return res
	from surveillance.whatsapp.conversation.ask import ask_question

	answer = ask_question(s, question, ctx, stay=True)
	return {**res, "say": [*(answer.get("say") or []), text(t(s)["backToReport"]), *res["say"]]}


class RReview(State):
	def options(self, s, ctx):
		return [
			{
				"id": "submit",
				"title": t(s)["submit"],
				"aliases": ["submit", "confirm", "send", "yes", "tuma", "thibitisha", "ndiyo"],
			},
			{"id": "edit", "title": t(s)["edit"], "aliases": ["edit", "back", "change", "badilisha"]},
			{"id": "cancel", "title": t(s)["cancel"], "aliases": ["discard", "futa"]},
		]

	def prompt(self, s, ctx):
		s.editing = False
		return [choose(s, t(s)["review"](summary(s, ctx)), self.options(s, ctx))]

	def on(self, s, inp, choice, ctx):
		if choice == "edit":
			return go("r_edit")
		if choice == "cancel":
			s.draft = None
			return go("r_done", text(t(s)["cancelled"]))
		if choice != "submit":
			return None
		if voice_pending(s):  # a voice note still being read: wait for it, type it, or send as it is
			opts = [
				{"id": "voice_type", "title": t(s)["voiceTypeIt"]},
				{"id": "voice_send", "title": t(s)["voiceSendAsIs"]},
			]
			return quiet(choose(s, t(s)["voiceReviewWaiting"], opts))
		missing = missing_steps(s, ctx)
		if missing:
			s.editing = True
			return go(missing[0], text(t(s)["incomplete"](", ".join(step_name(s, m) for m in missing))))
		if needs_consent(s):
			return go("r_consent")
		return duplicate_check(s, ctx) or submit(s, ctx)


CONSENT_CHOICES = {
	"none": (0, "No one"),
	"person": (1, "Person agreed"),
	"guardian": (1, "Parent or guardian agreed"),
}


def needs_consent(s):
	"""Anything attached that has no consent answer yet (Kenya Data Protection Act 2019). Videos and files can
	show a person as much as photos can."""
	return any(not m.get("consent") for m in (s.draft.media or []))


class RConsent(State):
	"""Asked before sending, when the report has attachments without an answer."""

	def options(self, s, ctx):
		return [
			{
				"id": "none",
				"title": t(s)["consentNone"],
				"aliases": ["no", "none", "no one", "hapana", "hakuna"],
			},
			{
				"id": "person",
				"title": t(s)["consentPerson"],
				"aliases": ["yes", "agreed", "ndiyo", "alikubali"],
			},
			{
				"id": "guardian",
				"title": t(s)["consentGuardian"],
				"aliases": ["parent", "guardian", "mzazi", "mlezi"],
			},
			{
				"id": "remove",
				"title": t(s)["consentRemove"],
				"aliases": ["remove", "delete", "ondoa", "futa"],
			},
		]

	def prompt(self, s, ctx):
		return [choose(s, t(s)["consentAsk"], self.options(s, ctx))]

	def on(self, s, inp, choice, ctx):
		if choice == "remove":
			s.draft.media = []
			note = [text(t(s)["consentRemoved"])]
		elif choice in CONSENT_CHOICES:
			shown, consent = CONSENT_CHOICES[choice]
			for m in s.draft.media:
				m["people_shown"], m["consent"] = shown, consent
			note = []
		else:
			return None
		return duplicate_check(s, ctx, *note) or submit(s, ctx)


def duplicate_check(s, ctx, *say):
	"""Staff are asked: same sub-county, last 3 days, same suspected disease or two symptoms in common
	(data.find_duplicate). A community member can't know what others reported, so they are not asked (4m): the
	report is marked "possible duplicate" for the desk. Their own report of the same event from the last day is
	offered to be added to instead."""
	d = s.draft
	if d.skip_duplicate_check:
		return None
	if s.mode != "staff" or not s.staff:
		return community_duplicate(s, ctx, *say)
	dup = ctx.data.find_duplicate(d.sub_county, d.symptoms, d.age_group, d.animal_exposure)
	if not dup:
		return None
	d.duplicate_of = dup
	return go("r_duplicate", *say)


def community_duplicate(s, ctx, *say):
	d = s.draft
	d.skip_duplicate_check = True
	mine = getattr(ctx.data, "recent_report_by", None)
	number = verified_number(s)
	own = mine(number, d.symptoms) if mine and d.symptoms and number else None
	if own and not d.media:
		d.same_as = own
		return go("r_same_event", *say)
	try:
		dup = ctx.data.find_duplicate(d.sub_county, d.symptoms, d.age_group, d.animal_exposure)
	except Exception:
		dup = None
	if dup:
		d.duplicate_note = f"Possible duplicate of {dup['name']} (found automatically; the reporter was not asked)."
	return None


class RSameEvent(State):
	"""4m: "Is this the same as RPT-012, which you sent earlier?" Add to it, or send a new report."""

	def options(self, s, ctx):
		return [
			{"id": "add", "title": t(s)["sameEventAdd"], "aliases": ["add", "same", "yes", "ongeza", "ndiyo"]},
			{"id": "new", "title": t(s)["sameEventNew"], "aliases": ["new", "no", "jipya", "hapana"]},
		]

	def prompt(self, s, ctx):
		return [choose(s, t(s)["sameEventAsk"](s.draft.same_as["name"]), self.options(s, ctx))]

	def on(self, s, inp, choice, ctx):
		d = s.draft
		if choice == "new":
			d.duplicate_note = f"The same reporter sent {d.same_as['name']} recently and said this is a new event."
			return go("r_consent") if needs_consent(s) else submit(s, ctx)
		if choice != "add":
			return None
		name = d.same_as["name"]
		try:
			ctx.data.add_to_report(name, summary_text(s, ctx))
		except Exception:
			if getattr(ctx, "log_error", None):
				ctx.log_error("WhatsApp report could not be added to")
			return quiet(text(t(s)["saveFailed"]))
		s.draft = None
		return go("r_done", text(t(s)["sameEventAdded"](name)))


def summary_text(s, ctx):
	"""What is added to the earlier report, as a comment: the answers, in English, without WhatsApp formatting."""
	en = AttrDict(s)
	en.lang = "en"
	return re.sub(r"[_*]", "", "Added by the reporter on WhatsApp:\n" + summary(en, ctx))


class RDuplicate(State):
	"""The other report is never named: it is someone else's. Both answers send the report; "Same incident" tells
	the desk which report it may repeat."""

	def options(self, s, ctx):
		return [
			{
				"id": "submit",
				"title": t(s)["submitAnyway"],
				"aliases": ["submit", "yes", "new", "tuma", "ndiyo", "jipya"],
			},
			{
				"id": "same",
				"title": t(s)["sameIncident"],
				"aliases": ["same", "no", "hapana", "sawa", "lilelile"],
			},
		]

	def prompt(self, s, ctx):
		return [choose(s, t(s)["duplicate"](s.draft.duplicate_of), self.options(s, ctx))]

	def on(self, s, inp, choice, ctx):
		if choice not in ("submit", "same"):
			return None
		if choice == "same":
			s.draft.duplicate_note = (
				f"Possible duplicate of {s.draft.duplicate_of['name']}: "
				"the reporter said it is the same incident."
			)
		s.draft.skip_duplicate_check = True
		# Something may have been attached while this question was showing.
		return go("r_consent") if needs_consent(s) else submit(s, ctx)


class REdit(State):
	def options(self, s, ctx):
		return [
			*({"id": sid, "title": step_name(s, sid)} for sid in active_steps(s, ctx, editable=True)),
			{"id": "back", "title": t(s)["editBack"]},
			*nav(s),
		]

	def prompt(self, s, ctx):
		opts = self.options(s, ctx)
		sections = [o for o in opts if o["id"].startswith("r_")]
		return [ask(s, t(s)["editPrompt"], sections, extra=[next(o for o in opts if o["id"] == "back")])]

	def on(self, s, inp, choice, ctx):
		moved = paging(s, choice)
		if moved:
			return moved
		if not choice:
			return None
		if choice == "back":
			return go("r_review")
		s.editing = True
		if choice == "r_symptoms":
			s.draft.symptoms = []
			s.symptom_group = None
		return go(choice)


class RDone(State):
	def options(self, s, ctx):
		return [
			{"id": "another", "title": t(s)["another"]},
			*([] if s.mode == "staff" else [{"id": "advice", "title": t(s)["advice"]}]),
			{
				"id": "menu",
				"title": t(s)["finish"] if s.mode == "staff" else t(s)["backToMenu"],
				"aliases": ["done", "maliza"],
			},
		]

	def prompt(self, s, ctx):
		return [choose(s, t(s)["next"], self.options(s, ctx))]

	def on(self, s, inp, choice, ctx):
		if choice == "another":
			return start_report(s, ctx)
		if choice == "advice":
			return stay(text(C.HEALTH_TIPS))
		if choice == "menu":
			return go(home(s))
		ref = ref_from(inp)
		if ref:
			return stay(text(one_report(s, ctx, ref)))
		return None


def verify_staff(s, ctx):
	s.staff = AttrDict.wrap(lookup_staff(s, ctx))
	if not s.staff:
		s.mode = None
		return go("not_staff")
	s.mode = "staff"
	s.lang = s.lang or "en"
	s.greet = True
	return go("menu")


def begin_report(s, ctx):
	"""From a "Submit a report" button outside the staff portal: community members pick a language first."""
	if not s.mode:
		s.mode = "community"
	if s.mode == "community" and not s.lang:
		return go("lang")
	return start_report(s, ctx)


def start_report(s, ctx):
	if s.mode == "staff":
		s.staff = AttrDict.wrap(lookup_staff(s, ctx))
		if not s.staff:
			s.mode = None
			return go("not_staff")
		if area_locked(s) and not assigned_area_ok(s, ctx):
			return go("menu", text(t(s)["areaMissing"]))
	else:
		s.staff = None
	s.draft = new_draft(s)
	s.draft.started = ctx.now()
	s.editing = False
	s.symptom_group = None
	if not s.staff:
		# Community members describe it in their own words; trained staff keep the guided steps (AI/ML §1.4).
		s.draft.free = True
		seed, s.seed = s.seed, None
		return describe(s, seed["text"], ctx, seed["extraction"]) if seed else go("r_describe")
	return go(first_step(s, ctx))


def assigned_area_ok(s, ctx):
	"""Case Report refuses a field-staff report when the account has no region and sub-county, or the
	sub-county is not in the region, so the reporter is told before filling in the steps."""
	region, sub_county = s.staff.region, s.staff.sub_county
	return bool(region and sub_county) and any(x["name"] == sub_county for x in ctx.data.sub_counties(region))


def summary(s, ctx):
	d = s.draft
	f = t(s)["f"]
	symptoms = ctx.data.catalog()["symptoms"]
	place = d.location_name or (f"{d.latitude:.5f}, {d.longitude:.5f}" if d.latitude is not None else None)
	voiced = d.voiced or {}

	facts = d.facts or {}

	def v(field, value):
		"""3f: an answer given by voice note is flagged, and one still being read says so. 4c: a value worked out
		rather than said (a guessed category, a misspelt place or a camp name) says so too."""
		mark = voiced.get(field)
		shown = "—" if value is None or value == "" else value
		if mark:
			return f"{shown} _({t(s)['voiceMark'][mark]})_"
		source = (facts.get(field) or {}).get("source") if value not in (None, "") else None
		if (field == "category" and d.category_assumed) or source == "inferred":
			return f"{shown} _({t(s)['inferredMark']})_"
		if source == "normalised" and field in ("region", "sub_county"):
			return f"{shown} _({t(s)['matchedMark']})_"
		return value

	lines = [
		d.description and (f["description"], "_" + _clip(re.sub(r"[_*~]", "", d.description), 160) + "_"),
		(f["region"], v("region", d.region and region_label(d.region, ctx))),
		d.sub_county and (f["sub_county"], v("sub_county", sub_county_label(d.region, d.sub_county, ctx))),
		place and (f["place"], place),
		not s.staff and (f["reporter_name"], v("reporter_name", d.reporter_name)),
		(f["category"], v("category", d.category and L(s, "category", d.category))),
		s.staff and (f["signal_type"], v("signal_type", d.signal_type)),
		(f["symptoms"], v("symptoms", symptom_labels(d.symptoms, symptoms))),
		(f["affected_count"], v("affected_count", d.affected_count)),
		(d.age_group or voiced.get("age_group"))
		and (f["age_group"], v("age_group", d.age_group and L(s, "age_group", d.age_group))),
		(d.animal_exposure or voiced.get("animal_exposure"))
		and (f["animal_exposure"], v("animal_exposure", d.animal_exposure and L(s, "animal_exposure", d.animal_exposure))),
		(f["deaths_count"], v("deaths_count", d.deaths_count)),
		(f["onset_date"], v("onset_date", d.onset_date and show_date(d.onset_date))),
		(d.media or d.notes) and (f["extra"], t(s)["attached"](len(d.media), len(d.notes))),
		*((k, v) for k, v in questions.additional(s, ctx)),  # 6a: added questions
	]
	body = "\n".join(
		f"*{k}:* {'—' if v is None or v == '' else v}" for k, v in (line for line in lines if line)
	)
	filled = d.free and d.extraction and d.extraction.get("filled")
	return f"{body}\n\n_{t(s)['reviewFilled']}_" if filled else body


def build_doc(s, ctx):
	"""The Case Report exactly as the web form would create it, with channel = WhatsApp.
	Photos and voice notes are attached afterwards by a background job (jobs.attach_media)."""
	d = s.draft
	return {
		"doctype": "Case Report",
		"reported_by": s.staff.user if s.staff else ctx.data.community_user(),
		"reporter_name": d.reporter_name,
		"phone_number": _phone_number(s),
		"signal_type": d.signal_type,
		"category": d.category,
		"region": d.region,
		"sub_county": d.sub_county,
		"location_name": d.location_name,
		"latitude": d.latitude,
		"longitude": d.longitude,
		"affected_count": d.affected_count,
		"symptoms": [{"symptom": sid} for sid in d.symptoms],
		"onset_date": d.onset_date,
		"age_group": d.age_group,
		"animal_exposure": d.animal_exposure,
		# An Int column is never blank; extraction_note says when deaths were not asked.
		"deaths_count": d.deaths_count or 0,
		# Additional Notes: only what the reporter wrote (their message, then any notes they typed). What was filled
		# in from the message stays with the report as extraction_details (KRCS 17 Nov 2026).
		"additional_notes": "\n\n".join(x for x in [d.description, *d.notes, questions.notes_block(s, ctx)] if x) or None,
		"extraction_details": "\n".join(
			x
			for x in [
				voice_note(s), number_note(s, ctx), extraction_note(s), understand.flags_note(s), d.duplicate_note,
				understand.provenance_note(s, ctx), d.trust_note,
			]  # fmt: skip
			if x
		)
		or None,
		# 4c: signs the reporter said are not there ("no fever"), as the web form's "Signs checked and not present".
		"absent_symptoms": json.dumps(d.absent_symptoms) if d.absent_symptoms else None,
		# 4o: a rumour, a forwarded message, another language or a hand-off: a person checks it (Review Queue).
		"force_review": 1 if understand.needs_review(s) or d.trust_review else 0,  # 5e: conduct.screen
		"channel": "WhatsApp",
		"status": "Submitted",
		"client_ref": _client_ref(ctx),
		# Sent before every required answer was in (voice.send_as_is, voice.abandoned): data.create_report lets it in.
		"incomplete": bool(d.awaiting_transcription or d.incomplete),
	}


def _phone_number(s):
	number, _ = reporter_number(s)
	return f"+{number}" if number else None


def number_note(s, ctx):
	"""1i/1j: for the desk, when the number on the report did not come from WhatsApp, or there is none. A username
	user's reference (the pseudonym of their WhatsApp ID) is kept too, so their reports can be found and anonymised."""
	number, verified = reporter_number(s)
	ref = "" if is_number(s.phone) else f" Reporter reference: {sender_ref(s, ctx)}."
	if not number:
		return "No phone number: WhatsApp did not share it (the reporter uses a WhatsApp username) and none was given." + ref
	if not verified:
		return "Phone number given by the reporter, not verified: WhatsApp did not share it (WhatsApp username)." + ref
	if s.typed_staff:
		return "Sent in a staff session opened by typing the staff member's number, from another WhatsApp account."
	return None


def voice_note(s):
	"""For the desk: a report sent with a voice note still unread, or with follow-up questions unanswered."""
	d = s.draft
	if d.incomplete:
		return "Incomplete: the follow-up questions after a voice note were not answered. Voice note attached."
	if d.awaiting_transcription:
		kept = any(m.get("kind") == "audio" for m in d.media or [])
		return "Awaiting transcription: sent before the voice note was turned into text. " + (
			"Voice note attached." if kept else "The reporter removed the voice note."
		)
	return None


def _client_ref(ctx):
	mid = getattr(ctx, "message_id", None)
	if not mid:
		return None
	import hashlib

	return "wa:" + hashlib.sha1(str(mid).encode()).hexdigest()  # WhatsApp IDs can exceed 64 characters


def submit(s, ctx):
	s.draft.trust_review = conduct.screen(s, ctx)
	try:
		report = ctx.data.create_report(build_doc(s, ctx))
	except Exception:
		if getattr(ctx, "log_error", None):
			ctx.log_error("WhatsApp report could not be saved")
		return quiet(text(t(s)["saveFailed"]))
	# SRS R10: community reporters get advice for what they reported; staff get the mobile app's next steps.
	advice = next_steps(s, report, ctx) if s.mode == "staff" else [text(advice_for(s, ctx, report.get("suspected_disease")))]
	draft = s.draft
	s.draft = None
	conduct.remember(s, draft, report, ctx)
	if draft.description:
		_call(ctx, "on_extract", report=report, session=s, draft=draft)
	seconds = round(ctx.now() - draft.started) if draft.started else None
	_call(ctx, "on_report_stats", report=report, session=s, draft=draft, seconds=seconds)
	_call(
		ctx, "on_submit", report=report, session=s, media=list(draft.media), extraction=draft.extraction,
		transcript=transcript.finish(draft, [text(t(s)["done"](report["name"])), *advice], ctx),
	)  # fmt: skip
	return go("r_done", text(t(s)["done"](report["name"])), *advice)


def next_steps(s, report, ctx):
	"""The protocol's steps for reporters and the general lines, as in the mobile app. Without the protocol
	(none approved, no permission, Frappe unreachable) the general lines still apply."""
	N = C.NEXT_STEPS.get(s.lang) or C.NEXT_STEPS["en"]
	try:
		a = ctx.data.reporter_advice(report.get("suspected_disease"), s.staff.user) or {}
	except Exception:
		if getattr(ctx, "log_error", None):
			ctx.log_error("WhatsApp next steps could not be loaded")
		a = {}
	disease, steps = a.get("disease"), a.get("steps") or []
	general = a.get("general") or N["general"]  # Reporter Advice Settings, else the app's default lines
	parts = [N["title"]]
	if disease:
		parts.append(N["disease"](disease))
	if steps:
		numbered = (
			f"{i}. {x['step']}" + (f" _({x['timeframe']})_" if x.get("timeframe") else "")
			for i, x in enumerate(steps, 1)
		)
		parts.append("\n".join([N["steps"](disease), *numbered]))
	parts.append("\n".join([N["also"] if steps else N["next"], *(f"• {g}" for g in general)]))
	return [text(p) for p in split_text("\n\n".join(parts))]


def seed_report(s, value, ctx):
	"""A report typed outside the report flow (the welcome screen, a question the chatbot routes as a report)
	starts a free-text report from it. A staff number keeps the staff portal, unless it chose Community member."""
	x = extract_report(value, ctx, nairobi_date(ctx.now()), s.lang)
	if not x["is_report"] or (s.mode != "community" and lookup_staff(s, ctx)):
		return None
	return start_seeded(s, value, x, ctx)


def report_from_question(s, value, ctx):
	"""The report button under a message the chatbot took for a report: that message is the report, so it is not
	asked for again. Staff in the portal keep the guided steps."""
	if s.mode == "staff":
		return begin_report(s, ctx)
	return start_seeded(s, value, extract_report(value, ctx, nairobi_date(ctx.now()), s.lang), ctx)


def start_seeded(s, value, extraction, ctx):
	s.mode = "community"
	s.staff = None
	s.lang = s.lang or extraction["language"]
	s.seed = {"text": value, "extraction": extraction}
	return start_report(s, ctx)
