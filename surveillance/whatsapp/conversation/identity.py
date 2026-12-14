"""Who is writing, when WhatsApp doesn't say: username users without a number (1j) and staff sessions opened by typing
the number on a KRCS account (6i).

1j  Meta leaves the number out for someone who set a WhatsApp username: `s.phone` is then their WhatsApp ID. Right
    after they agree to the privacy notice they are asked for their number, once. A staff member's number opens a
    staff session; any other number is kept on their reports as "given by the reporter, not verified"; Skip is fine.
6i  Typing *staff* from a number that isn't on a staff account (or giving a staff number at 1j) asks for the number on
    the KRCS account. It is checked with the same lookup as WhatsApp numbers (data.find_staff). KRCS accepts that this
    shows the number belongs to a staff member, not that the person typing holds that phone, so: the staff member is
    emailed each time, every session is logged and the desk can end it, and it ends on *end* or after 10 minutes
    without a message (waiting for their own voice note doesn't count). The draft is kept for the same account.
"""

from surveillance.whatsapp.conversation.core import (
	MIN,
	STATES,
	AttrDict,
	_call,
	go,
	is_number,
	normalize,
	quiet,
	run,
	t,
	typed_number,
)
from surveillance.whatsapp.conversation.steps import choose
from surveillance.whatsapp.messages import text

STAFF_IDLE = 10 * MIN  # 6i: like a banking app
END_WORDS = ("end", "end session", "maliza", "maliza kikao")
TRIES = 5  # typed numbers an hour, so staff numbers can't be found by guessing
TRY_WINDOW = 60 * MIN
SKIP_WORDS = ("skip", "ruka", "no", "hapana")


def needs_number(s):
	"""1j: only people WhatsApp gave no number for, and only once."""
	return not is_number(s.phone) and not s.number_asked and not s.typed_staff


def ask_number(s, ctx):
	s.state = "ask_number"
	return [choose(s, t(s)["askNumber"], [{"id": "skip", "title": t(s)["skip"], "aliases": list(SKIP_WORDS)}])]


def number_gate(s, inp, ctx, answer):
	"""The answer to "your phone number?" (1j). Then the message held through the privacy notice is answered."""
	value = inp.get("text") if inp["type"] == "text" else None
	skipped = (inp["type"] == "reply" and inp.get("id") == "skip") or normalize(value) in SKIP_WORDS
	number = typed_number(value) if value else None
	if not skipped and not number:
		return [text(t(s)["numberInvalid"]), *ask_number(s, ctx)]
	s.number_asked = True
	held, s.held = s.held or AttrDict(inp={"type": "text", "text": "hi"}, state="welcome", last_active=0), None
	s.state, s.last_active = held.state, held.last_active
	if skipped:
		return [text(t(s)["numberSkipped"]), *answer(s, held.inp, ctx)]
	staff = _find(number, ctx)
	if staff:
		return run(s, open_session(s, number, staff, ctx), ctx)
	s.given_number = number
	return [text(t(s)["numberSaved"](number)), *answer(s, held.inp, ctx)]


def _find(number, ctx):
	try:
		return ctx.data.find_staff(number)
	except Exception:
		if getattr(ctx, "log_error", None):
			ctx.log_error("WhatsApp staff check failed")
		return None


def too_many_tries(s, ctx):
	now = ctx.now()
	s.staff_tries = [x for x in (s.staff_tries or []) if now - x < TRY_WINDOW]
	return len(s.staff_tries) >= TRIES


def try_staff_number(s, value, ctx):
	"""A number typed on the "not staff" screen (6i). None when the text isn't a number."""
	number = typed_number(value)
	if not number:
		return None
	if too_many_tries(s, ctx):
		return quiet(text(t(s)["staffTooMany"]))
	s.staff_tries.append(ctx.now())
	staff = _find(number, ctx)
	if not staff:
		return quiet(text(t(s)["staffNumberNo"]))
	return open_session(s, number, staff, ctx)


def open_session(s, number, staff, ctx):
	held, s.staff_held = s.staff_held, None
	s.typed_staff = AttrDict(number=number, user=staff["user"], started=ctx.now(), active=ctx.now(), log=None)
	s.typed_staff.log = _call(ctx, "on_staff_session", session=s, staff=staff, event="started")
	s.staff = AttrDict.wrap(staff)
	s.mode = "staff"
	s.lang = s.lang or "en"
	say = text(t(s)["staffSessionStarted"](staff.get("full_name") or staff["user"]))
	if held and held.get("draft") and held.get("user") == staff["user"]:
		s.draft = AttrDict.wrap(held["draft"])  # the same account carries on where it was
		return go(held.get("state") or "r_review", say)
	s.draft = None
	s.greet = True
	return go("menu", say)


def session_over(s, kw, now, ctx):
	"""Why an open typed-number session ends with this message: "end", "idle", "desk", or None."""
	if not s.typed_staff:
		return None
	if kw in END_WORDS:
		return "end"
	from surveillance.whatsapp.conversation.voice import pending

	if now - (s.typed_staff.active or 0) > STAFF_IDLE and not pending(s):
		return "idle"
	still_open = getattr(ctx.data, "staff_session_open", None)
	if s.typed_staff.log and still_open and not still_open(s.typed_staff.log):
		return "desk"
	return None


def end_session(s, reason, ctx):
	"""Back to community level. A draft stays for the same account to pick up (open_session)."""
	session = s.typed_staff
	_call(ctx, "on_staff_session", session=s, staff={"user": session.user}, event="ended", reason=reason)
	if s.draft:
		state = s.resume_state if s.state == "resume" else s.state
		s.staff_held = {"user": session.user, "state": state, "draft": dict(s.draft)}
	s.typed_staff = s.staff = s.mode = s.resume_state = s.draft = None
	s.editing = False
	if reason == "end":
		s.state = "welcome"
		return [text(t(s)["staffSessionClosed"](bool(s.staff_held)))]
	s.state = "not_staff"
	return [text(t(s)["staffSessionEnded"](reason)), *STATES["not_staff"].prompt(s, ctx)]


def touch(s, ctx):
	if s.typed_staff:
		s.typed_staff.active = ctx.now()

