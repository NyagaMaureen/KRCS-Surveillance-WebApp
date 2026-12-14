"""The WhatsApp conversation: welcome, staff portal, the report steps, review, questions.

A state machine over one session per phone number. Each state has
        options(s, ctx) -> choices, prompt(s, ctx) -> messages, on(s, input, choice, ctx) -> result or None.
The report steps follow the web "Record Health Signal" form and end in an ordinary Case Report
(channel = WhatsApp).

	core.py       session, results (go / stay / quiet), choices, phone numbers, dates, labels
	steps.py      which report steps apply, their order, "back", what is still missing, shared step prompts
	fields.py     one state per report field
	free_text.py  community reports in their own words: what was understood, advice afterwards
	report.py     starting a report, review, duplicate check, edit, saving, what the reporter sees afterwards
	status.py     report status, recent reports, lookup by reference
	ask.py        questions, answered from the Knowledge Base
	router.py     reports and questions typed anywhere else in the conversation
	safety.py     questions refused before the Knowledge Base is asked (doses, diagnosis, orders to the bot)
	privacy.py    the privacy notice, consent and the PRIVACY keyword
	portal.py     welcome, language, staff portal, help, resume
	voice.py      voice notes read in the background: the wait, the transcript, merging it into the draft
	understand.py every message in a report read as a whole: corrections, extra facts, hand-off, hazard hotlines
	__init__.py   handle(): global keywords (menu, cancel, back...) and the state table

This package does not import frappe: everything it needs comes in through `ctx`
(see jobs.make_context), so the whole flow is tested without a site (tests/test_conversation.py).
        ctx.data      catalog(), sub_counties(region), find_staff(phone), roles_of(user), community_user(),
                      create_report(doc), find_duplicate(region, symptoms), my_reports(user, phone, limit), get_report(name),
                      reporter_advice(disease, user)
        ctx.settings  idle_minutes, welcome_image_url
        ctx.now()     epoch seconds
        ctx.knowledge Knowledge Base (knowledge.KnowledgeBase): ask(question, lang, user=, public_ref=,
                      conversation_id=, request_id=), or None: "Ask a question" is not offered
        ctx.chatbot   chatbot service client, for classify(text) -> {"intent", ...}, or None
        ctx.extractor free-text extraction client (extract.ExtractionClient), or None for the keyword fallback
        ctx.queue_transcription(phone=, note=, at=)  reads a voice note in the background; the words come back later
                      as a "transcript" input (voice.py). None: voice notes are only attached.
        ctx.message_at  WhatsApp's time for the message being answered (epoch seconds), when known
        ctx.on_voice_alert(session=, words=, danger_signs=, deaths=)  danger signs heard in a voice note
        ctx.pseudonym_key  secret for the reference that stands in for a community member's number
        ctx.on_privacy(phone, event, version, language, message_id)   saves an answer to the privacy notice
        ctx.on_submit(report, session, media, extraction), ctx.on_extract(report, session, draft),
        ctx.on_chatbot(request, response, session),
        ctx.on_escalate(question=, session=, request=, reason=, ...), ctx.log_error(title)   (all optional)
"""

from surveillance.whatsapp import content as C
from surveillance.whatsapp.conversation import area, conduct, identity, router, transcript, understand, voice
from surveillance.whatsapp.conversation.ask import Ask, RNotReport
from surveillance.whatsapp.conversation.core import (
	MEDIA_TYPES,
	MIN,
	STATES,
	AttrDict,
	emoji_only,
	enter,
	format_phone,
	go,
	home,
	media_ack,
	media_allowed,
	nairobi_date,
	new_session,
	normalize,
	normalize_phone,
	parse_date,
	pause,
	resolve_choice,
	run,
	split_text,
	t,
	to_media,
	urgent,
)
from surveillance.whatsapp.conversation.fields import (
	OptionalSelect,
	RCount,
	RDeaths,
	RExtra,
	RName,
	ROnset,
	ROnsetDate,
	RPlace,
	RPlaceGps,
	RPlaceName,
	RRegion,
	RSubCounty,
	RSymptoms,
	RSymptomsMore,
	SelectStep,
)
from surveillance.whatsapp.conversation.portal import (
	Help,
	Lang,
	Menu,
	NotStaff,
	Reports,
	Resume,
	StaffCheck,
	Welcome,
	find_staff_safely,
	hold_for_staff_check,
)
from surveillance.whatsapp.conversation.privacy import Privacy, PrivacyLang, PrivacyNotice, needs_notice, notice_gate
from surveillance.whatsapp.conversation.report import (
	RConsent,
	RDescribe,
	RDone,
	RDuplicate,
	REdit,
	RReview,
	RSameEvent,
	verify_staff,
)
from surveillance.whatsapp.conversation.steps import BACK_TO, progress, step_back
from surveillance.whatsapp.messages import text

__all__ = [
	"MEDIA_TYPES",
	"AttrDict",
	"format_phone",
	"handle",
	"nairobi_date",
	"new_session",
	"normalize_phone",
	"parse_date",
	"split_text",
]


def handle(s, inp, ctx):
	"""Answer one incoming message. Returns the messages to send; never raises."""
	try:
		had = bool(s.draft)
		if had:
			transcript.heard(s, inp, ctx)
		first = understand.hazards(s, inp)  # a flood, fire, violence or missing person: the hotline first (4d)
		out = [*first, *dispatch(s, inp, ctx)]
		if area.outside(s, ctx):  # 6e: a community report from outside the service area
			out = [*first, *area.decline(s, ctx)]
		if s.draft:
			if not had:  # the message that started the report
				transcript.heard(s, inp, ctx)
			transcript.said(s, out, ctx)
		return out
	except Exception:
		if getattr(ctx, "log_error", None):
			ctx.log_error("WhatsApp conversation failed")
		return [text(t(s)["errorGeneric"])]


def staff_still_valid(s, ctx):
	"""SRS R62: the account is checked on every message, not only when the staff menu opens. The session lasts
	30 days, so a deactivated user or a number given to someone else must not keep the old roles. A failed lookup
	counts as not valid: the roles are dropped until it succeeds (StaffCheck keeps a draft meanwhile)."""
	fresh = find_staff_safely(s, ctx)
	if not fresh:
		return False
	if fresh["user"] != s.staff.user:
		s.staff_reassigned = True
		return False
	label = s.staff.region_label if s.staff.region == fresh.get("region") else None
	s.staff = AttrDict.wrap(fresh)
	if label:
		s.staff.region_label = label
	return True


def remind(s, ctx, idle, nudged):
	""""hi" or "menu" in the middle of a report: a short reminder and the same question again, so a greeting doesn't
	pause the report. After a long gap, or when they say it twice in a row, the report is paused as before."""
	if idle or nudged:
		return pause(s, ctx, idle)
	s.nudged = True
	return [text(t(s)["midReport"](progress(s, ctx))), *STATES[s.state].prompt(s, ctx)]


def dispatch(s, inp, ctx):
	if inp["type"] == "reaction":  # the webhook drops these; never answered
		return []
	if inp["type"] in voice.EVENTS:  # from the background, not the person: last_active stays as it is
		identity.touch(s, ctx)  # 6i: waiting for their own voice note doesn't count as idle
		return voice.event(s, inp, ctx)
	now = ctx.now()
	previous_active = s.last_active
	first = not s.last_active
	idle = not first and now - s.last_active > ctx.settings.idle_minutes * MIN
	s.last_active = now
	kw = normalize(inp.get("text")) if inp["type"] == "text" else None

	if kw and kw in C.KEYWORDS["privacy"]:
		if s.draft and s.state != "resume":
			s.resume_state = s.state
		return enter(s, "privacy", ctx)
	if needs_notice(s, ctx) and s.state != "privacy":
		return notice_gate(s, inp, ctx, previous_active, dispatch)
	if s.state == "ask_number":  # 1j: WhatsApp gave no number; the held message is answered after this
		return identity.number_gate(s, inp, ctx, dispatch)
	if why := identity.session_over(s, kw, now, ctx):  # 6i: *end*, 10 minutes idle, or ended by the desk
		return identity.end_session(s, why, ctx)
	identity.touch(s, ctx)

	if s.staff and not staff_still_valid(s, ctx):
		reassigned, s.staff_reassigned = s.staff_reassigned, None
		if s.draft and not reassigned:  # a failed or empty lookup may pass: the draft is kept and the person asked
			return run(s, hold_for_staff_check(s, ctx), ctx)
		s.draft = None  # the number belongs to another account now
		s.resume_state = None
		return run(s, verify_staff(s, ctx), ctx)
	if s.state == "staff_check":  # every message tries the check again (or discards, on cancel)
		out = run(s, STATES["staff_check"].on(s, inp, resolve_choice(STATES["staff_check"].options(s, ctx), inp, s.shown), ctx), ctx)
		return [text(t(s)["emergency"]), *out] if urgent(inp) else out

	if inp["type"] == "reply" and inp.get("id") in voice.BUTTONS:  # Type it instead / Send as is, from any step
		return run(s, voice.button(s, inp["id"], ctx), ctx)
	if inp["type"] == "reply" and inp.get("id") == "u_handoff" and s.draft:  # Pass to KRCS staff (4o)
		return run(s, understand.handoff(s, ctx), ctx)

	drafting = bool(s.draft) and s.state != "resume"
	nudged, s.nudged = s.nudged, False
	if s.draft:  # messages sent while drafting, for on_report_stats
		s.draft.messages = (s.draft.messages or 0) + 1
	if first and not drafting and inp["type"] == "media":
		# A voice note as the first message (held through the privacy notice, 3d): staff get their menu as usual;
		# for a community member it starts a report and is read.
		out = enter(s, "welcome", ctx)
		if s.state == "welcome" and voice.wanted(s, inp, ctx):
			logo = [m for m in out if m.get("kind") == "image"]
			return [*logo, *run(s, voice.receive(s, inp, ctx), ctx)]
		return out
	if first or (kw and kw in C.KEYWORDS["greeting"]):
		return remind(s, ctx, idle, nudged) if drafting else enter(s, "welcome", ctx)
	if kw and kw in C.KEYWORDS["language"]:
		if drafting:
			s.resume_state = s.state
		return enter(s, "lang", ctx)
	if kw and kw in C.KEYWORDS["menu"]:
		return remind(s, ctx, idle, nudged) if drafting else enter(s, home(s), ctx)
	if kw and kw in C.KEYWORDS["help"]:
		return enter(s, "help", ctx)
	if kw and kw in C.KEYWORDS["cancel"]:
		had = bool(s.draft)
		s.draft = None
		return run(s, go(home(s), *([text(t(s)["cancelled"])] if had else [])), ctx)
	if idle and drafting:
		return pause(s, ctx, True)
	if kw and kw in C.KEYWORDS["back"] and s.draft and s.state in BACK_TO:
		return run(s, step_back(s, ctx), ctx)

	st = STATES.get(s.state) or STATES["welcome"]
	if inp["type"] == "media" and s.draft and not media_allowed(inp):
		return [text(t(s)["mediaRefused"]), *st.prompt(s, ctx)]
	if voice.wanted(s, inp, ctx):
		return run(s, voice.receive(s, inp, ctx), ctx)
	if emoji_only(inp) and not resolve_choice(st.options(s, ctx), inp, s.shown):
		# A short line and the current question only, not the "didn't understand" reply and a whole screen.
		return [text(t(s)["emojiOnly"]), *st.prompt(s, ctx)[-1:]]
	if conduct.abusive(inp):  # 5f: a calm reply and the same question; nothing is taken from it
		return conduct.respond(s, inp, ctx, st)
	if not urgent(inp) and (answered := router.question_in_a_step(s, inp, ctx)):
		return answered
	choice = resolve_choice(st.options(s, ctx), inp, s.shown)
	if not choice and (early := understand.before_step(s, inp, ctx)):
		return run(s, early, ctx)
	state = s.state
	res = st.on(s, inp, choice, ctx)
	if (not res or res.get("invalid")) and (read := understand.not_understood(s, inp, res, ctx)):
		res = read
	elif res and not res.get("invalid"):
		res = understand.after_step(s, inp, res, state, ctx)
	if res:
		out = run(s, res, ctx)
		# The help screen already lists the emergency numbers; anywhere else they go first.
		return [text(t(s)["emergency"]), *out] if urgent(inp) and s.state != "help" else out
	if urgent(inp):
		return enter(s, "help", ctx)

	if inp["type"] == "media" and s.draft:
		s.draft.media.append(to_media(inp))
		return [text(media_ack(s, inp))]
	routed = router.unhandled(s, inp, ctx)
	if routed:
		return routed
	return [text(t(s)["invalid"]), *(STATES.get(s.state) or STATES["welcome"]).prompt(s, ctx)]


STATES.update(
	{
		"privacy_lang": PrivacyLang(),
		"privacy_notice": PrivacyNotice(),
		"privacy": Privacy(),
		"welcome": Welcome(),
		"not_staff": NotStaff(),
		"lang": Lang(),
		"menu": Menu(),
		"reports": Reports(),
		"ask": Ask(),
		"help": Help(),
		"resume": Resume(),
		"staff_check": StaffCheck(),
		"r_describe": RDescribe(),
		"r_not_report": RNotReport(),
		"r_name": RName(),
		"r_category": SelectStep("r_category", "category", "category"),
		"r_signal": SelectStep("r_signal", "signal_type", "signal"),
		"r_symptoms": RSymptoms(),
		"r_symptoms_more": RSymptomsMore(),
		"r_count": RCount(),
		"r_age": OptionalSelect("r_age", "age_group", "age"),
		"r_exposure": OptionalSelect("r_exposure", "animal_exposure", "exposure"),
		"r_deaths": RDeaths(),
		"r_region": RRegion(),
		"r_subcounty": RSubCounty(),
		"r_place": RPlace(),
		"r_place_gps": RPlaceGps(),
		"r_place_name": RPlaceName(),
		"r_onset": ROnset(),
		"r_onset_date": ROnsetDate(),
		"r_extra": RExtra(),
		"r_review": RReview(),
		"r_duplicate": RDuplicate(),
		"r_same_event": RSameEvent(),
		"r_consent": RConsent(),
		"r_edit": REdit(),
		"r_done": RDone(),
		"r_add_or_new": router.RAddOrNew(),
	}
)
