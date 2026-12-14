"""The privacy notice and consent (DPA data subject clauses, Clause 12.3), and the PRIVACY keyword.

Nothing a person sends reaches a report or an AI service until they have agreed to the current notice: the first
message waits in the session and is answered afterwards. Each answer goes in the WhatsApp Consent Log first, so a
person is only treated as having agreed once that is on record. Changing C.PRIVACY_VERSION asks everyone again, and
so does editing the notice in the desk (6b): the version then carries a fingerprint of that text (jobs.make_context).
People WhatsApp gave no number for are asked for it right after agreeing (1j, identity.py).
"""

import uuid

from surveillance.whatsapp import content as C
from surveillance.whatsapp.conversation.core import (
	STATES,
	AttrDict,
	State,
	_call,
	go,
	home,
	message,
	normalize,
	quiet,
	resolve_choice,
	setting,
	t,
	urgent,
)
from surveillance.whatsapp.conversation.identity import ask_number, needs_number
from surveillance.whatsapp.conversation.steps import choose
from surveillance.whatsapp.messages import image, text


def version(ctx):
	return setting(ctx, "privacy_version", C.PRIVACY_VERSION)


def needs_notice(s, ctx):
	return s.privacy_version != version(ctx)


def notice_text(s, ctx):
	"""6b/6h: the desk's wording if it has any, the privacy policy link when one is set, then the question."""
	body = message(s, ctx, "privacy_notice") or t(s)["privacyNotice"]
	url = setting(ctx, "privacy_policy_url")
	return "\n\n".join(x for x in (body, url and t(s)["privacyPolicy"](url), t(s)["privacyAgreeAsk"]) if x)


def full_text(s, ctx):
	body = message(s, ctx, "privacy_full") or t(s)["privacyFull"]
	url = setting(ctx, "privacy_policy_url")
	return f"{body}\n\n{t(s)['privacyPolicy'](url)}" if url else body


def _record(s, ctx, event):
	"""Raises if it can't be saved, so the person's answer is not acted on: they get the error reply and are asked again."""
	save = getattr(ctx, "on_privacy", None)
	if save:
		save(
			phone=s.phone,
			event=event,
			version=version(ctx),
			language=s.lang,
			message_id=getattr(ctx, "message_id", None),
		)


class PrivacyLang(State):
	"""The language comes first, so the notice and everything after it are in that one language."""

	def options(self, s, ctx):
		return [
			{"id": "sw", "title": "Kiswahili", "aliases": ["swahili", "kiswahili"]},
			{"id": "en", "title": "English", "aliases": ["english", "kiingereza"]},
		]

	def prompt(self, s, ctx):
		# The KRCS logo, once per session, as on the welcome screen.
		logo = []
		if ctx.settings.welcome_image_url and not s.logo_sent:
			logo = [image(ctx.settings.welcome_image_url)]
			s.logo_sent = True
		return [*logo, choose(s, C.CHOOSE_LANGUAGE, self.options(s, ctx))]


class PrivacyNotice(State):
	def options(self, s, ctx):
		return [
			{"id": "agree", "title": t(s)["privacyAgree"], "aliases": ["agree", "yes", "ndiyo", "nakubali", "kubali"]},
			{"id": "decline", "title": t(s)["privacyDecline"], "aliases": ["decline", "no", "hapana", "sikubali", "kataa"]},
		]

	def prompt(self, s, ctx):
		return [choose(s, notice_text(s, ctx), self.options(s, ctx))]


def notice_gate(s, inp, ctx, last_active, answer):
	"""Before agreeing, every message comes here: the language first if there is none yet, then the notice in it.
	`answer(s, inp, ctx)` handles the waiting message afterwards."""
	sos = [text(t(s)["emergency"])] if urgent(inp) else []
	if s.state not in ("privacy_lang", "privacy_notice"):
		s.held = AttrDict(inp=inp, state=s.state, last_active=last_active)
		s.state = "privacy_notice" if s.lang else "privacy_lang"
		return [*sos, *STATES[s.state].prompt(s, ctx)]
	kw = normalize(inp.get("text")) if inp["type"] == "text" else None
	if s.state == "privacy_notice" and kw in C.KEYWORDS["language"]:
		s.state = "privacy_lang"
		return STATES["privacy_lang"].prompt(s, ctx)
	if s.state == "privacy_lang":
		choice = resolve_choice(STATES["privacy_lang"].options(s, ctx), inp, s.shown)
		if choice not in ("sw", "en"):
			return [*sos, *STATES["privacy_lang"].prompt(s, ctx)]
		s.lang = choice
		s.state = "privacy_notice"
		return STATES["privacy_notice"].prompt(s, ctx)
	st = STATES["privacy_notice"]
	choice = resolve_choice(st.options(s, ctx), inp, s.shown)
	if choice == "agree":
		_record(s, ctx, "Accepted")
		s.privacy_version = version(ctx)
		if needs_number(s):  # 1j: the held message waits once more, for the number
			return ask_number(s, ctx)
		held, s.held = s.held or AttrDict(inp={"type": "text", "text": "hi"}, state="welcome", last_active=0), None
		s.state, s.last_active = held.state, held.last_active
		return answer(s, held.inp, ctx)
	if choice == "decline":
		_record(s, ctx, "Declined")
		s.held = s.draft = None
		s.state = "welcome"
		return [text(t(s)["privacyDeclined"])]
	return [*sos, *st.prompt(s, ctx)]


class Privacy(State):
	"""What the keyword opens, whether or not the person has agreed: withdrawing can't depend on agreeing first."""

	def options(self, s, ctx):
		return [
			{"id": "withdraw", "title": t(s)["privacyWithdraw"], "aliases": ["withdraw", "ondoa"]},
			{"id": "request", "title": t(s)["privacyRequest"], "aliases": ["delete", "see", "futa"]},
			{"id": "back", "title": t(s)["back"]},
		]

	def prompt(self, s, ctx):
		return [text(full_text(s, ctx)), choose(s, t(s)["privacyAsk"], self.options(s, ctx))]

	def on(self, s, inp, choice, ctx):
		if choice == "back":
			return go(_back(s))
		if choice == "withdraw":
			_record(s, ctx, "Withdrawn")
			s.privacy_version = s.draft = s.resume_state = s.staff = s.mode = s.seed = s.question = None
			s.state = "welcome"
			return quiet(text(t(s)["privacyWithdrawn"]))
		if choice == "request":
			_record(s, ctx, "Data Request")
			_call(
				ctx,
				"on_escalate",
				question="Asked to see, correct or delete their information.",
				session=s,
				request={"request_id": str(uuid.uuid4()), "user_ref": s.staff.user if s.staff else "privacy request"},
				reason="privacy_request",
			)
			return go(_back(s), text(t(s)["privacyRequested"]))
		return None


def _back(s):
	if s.draft:
		return "resume"
	return "welcome" if s.privacy_version is None else home(s)
