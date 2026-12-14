"""6a: the report questions as the desk configures them (WhatsApp Question). An empty list changes nothing.

Built-in questions are the report steps (steps.STEPS), keyed by the Case Report field they fill. The desk can change
their wording, order, required/optional and on/off, never the field; a question Case Report needs stays on (PROTECTED,
and WhatsApp Question.validate). Added questions are states named "x:<key>": their answers go into the report's
notes as an *Additional information* block and are shown on the review screen; Case Report doesn't change.

Show-if rules (category, signal type, disease, sub-county) and who a question is for (staff, community, both) apply
to added questions and to optional built-ins. Community members still describe the event first; added questions
they haven't answered are then asked as follow-ups, with Skip when they're optional.

ctx.data.questions() -> [{key, built_in, enabled, required, order, audience, label, question_en, question_sw,
choices: [[en, sw]], categories, signal_types, diseases, sub_counties}], cached in data.py.
"""

import re

from surveillance.whatsapp.conversation.core import COMMUNITY_SIGNAL, State, go, normalize, stay, t
from surveillance.whatsapp.messages import text

PREFIX = "x:"
BUILT_IN = {
	"region": "r_region",
	"sub_county": "r_subcounty",
	"place": "r_place",
	"reporter_name": "r_name",
	"category": "r_category",
	"signal_type": "r_signal",
	"symptoms": "r_symptoms",
	"affected_count": "r_count",
	"age_group": "r_age",
	"animal_exposure": "r_exposure",
	"deaths_count": "r_deaths",
	"onset_date": "r_onset",
	"extra": "r_extra",
}
STEP_KEY = {sid: key for key, sid in BUILT_IN.items()}
# What every report needs to be routed and checked: never turned off or made optional here.
PROTECTED = {"r_region", "r_subcounty", "r_place", "r_category", "r_signal", "r_symptoms", "r_count", "r_onset"}
LOCKED = {STEP_KEY[sid] for sid in PROTECTED}
SKIP = ("skip", "ruka", "no", "hapana")


def config(ctx):
	get = getattr(ctx.data, "questions", None)
	if not get:
		return []
	try:
		return [q for q in (get() or []) if q.get("key")]
	except Exception:
		if getattr(ctx, "log_error", None):
			ctx.log_error("WhatsApp questions could not be loaded")
		return []


def by_key(ctx):
	return {q["key"]: q for q in config(ctx)}


def _lines(value):
	if isinstance(value, (list, tuple)):
		return [str(x).strip() for x in value if str(x).strip()]
	return [x.strip() for x in str(value or "").splitlines() if x.strip()]


def applies(s, q):
	"""Who it's for and its show-if rules, against the draft as it stands."""
	audience = q.get("audience") or "Both"
	if audience == "Staff" and not s.staff or audience == "Community" and s.staff:
		return False
	d = s.draft or {}
	rules = (
		("categories", d.get("category")),
		("signal_types", d.get("signal_type") or (None if s.staff else COMMUNITY_SIGNAL)),
		("diseases", d.get("suspected_disease") or ((d.get("extraction") or {}).get("suspected_disease"))),
		("sub_counties", d.get("sub_county")),
	)
	for field, value in rules:
		allowed = {normalize(x) for x in _lines(q.get(field))}
		if allowed and normalize(value) not in allowed:
			return False
	return True


def _place(sid, i):
	"""A built-in step's usual place: 10 for region, 20 sub-county, 30 place ... 130 supporting information, as in
	steps.STEPS, so an added question's order means the same for staff and community (order 0 = usual place)."""
	at = list(BUILT_IN.values())
	return (at.index(sid) + 1) * 10 if sid in at else (i + 1) * 10


def arrange(s, ctx, steps):
	"""steps.active_steps, as configured: built-ins turned off or not applying left out, added ones put in, all in
	the configured order (a step without a row keeps its place)."""
	conf = by_key(ctx)
	if not conf:
		return steps
	keep = []
	for i, sid in enumerate(steps):
		q = conf.get(STEP_KEY.get(sid))
		if q and sid not in PROTECTED and (not q.get("enabled") or not applies(s, q)):
			continue
		keep.append(((q or {}).get("order") or _place(sid, i), i, sid))
	for q in conf.values():
		if not q.get("built_in") and q.get("enabled") and applies(s, q):
			keep.append((q.get("order") or 1000, len(keep) + 100, PREFIX + q["key"]))
	return [sid for _, _, sid in sorted(keep)]


def required_override(ctx, sid):
	"""True/False when the desk set whether a built-in step is required, None to keep the default."""
	if sid in PROTECTED:
		return None
	q = by_key(ctx).get(STEP_KEY.get(sid))
	return None if not q else bool(q.get("required"))


def missing_added(s, ctx, steps):
	"""Added questions still to ask: required ones, and in a community member's own-words report the optional ones
	too (they're the follow-ups). Answered or skipped ones are done."""
	answers = s.draft.answers or {}
	conf = by_key(ctx)
	out = []
	for sid in steps:
		if not sid.startswith(PREFIX):
			continue
		key = sid[len(PREFIX) :]
		q = conf.get(key) or {}
		if key not in answers and (q.get("required") or s.draft.free):
			out.append(sid)
	return out


def label(s, ctx, sid):
	q = by_key(ctx).get(sid[len(PREFIX) :]) or {}
	return q.get("label") or q.get("question_en") or sid[len(PREFIX) :]


def wording(s, q):
	return ((q.get("question_sw") if s.lang == "sw" else None) or q.get("question_en") or "").strip()


def reword(s, ctx, sid, out):
	"""A built-in step's question in the desk's wording: the "Step n of t" title and the hint line stay."""
	q = by_key(ctx).get(STEP_KEY.get(sid)) if sid in STEP_KEY else None
	new = wording(s, q) if q else ""
	if not new or not out:
		return out
	last = dict(out[-1])
	body = last.get("body")
	if not isinstance(body, str):
		return out
	if last.get("header"):  # buttons and lists: the title is already apart
		last["body"] = new
	else:
		lines = body.split("\n")
		head = lines[0] if lines[0].startswith("*") else None
		hint = lines[-1] if len(lines) > 1 and lines[-1].startswith("_") and lines[-1].endswith("._") else None
		last["body"] = "\n\n".join(x for x in (head, new, hint) if x)
	return [*out[:-1], last]


def choices(s, q):
	out = []
	for i, line in enumerate(_lines(q.get("choices"))):
		en, _, sw = (x.strip() for x in line.partition("|"))
		out.append({"id": f"a:{i}", "title": ((sw if s.lang == "sw" else None) or en)[:24], "value": en})
	return out


def additional(s, ctx, lang="en"):
	"""(label, answer) for each added question answered, for the review screen and the report's notes."""
	answers = (s.draft or {}).get("answers") or {}
	conf = by_key(ctx)
	rows = []
	for key, value in answers.items():
		if value in (None, ""):
			continue
		q = conf.get(key) or {}
		rows.append((q.get("label") or q.get("question_en") or key, value))
	return rows


def notes_block(s, ctx):
	rows = additional(s, ctx)
	if not rows:
		return None
	return "Additional information:\n" + "\n".join(f"- {k}: {v}" for k, v in rows)


class Added(State):
	"""One added question. Its choices as buttons or a list, or a typed answer; Skip when it's optional."""

	def __init__(self, sid):
		self.sid = sid
		self.key = sid[len(PREFIX) :]

	def q(self, ctx):
		return by_key(ctx).get(self.key) or {"key": self.key}

	def options(self, s, ctx):
		q = self.q(ctx)
		opts = choices(s, q)
		if not q.get("required"):
			opts.append({"id": "skip", "title": t(s)["skip"], "aliases": list(SKIP)})
		return opts

	def prompt(self, s, ctx):
		from surveillance.whatsapp.conversation.steps import choose, step_no, with_hint

		q = self.q(ctx)
		n, total = step_no(s, self.sid, ctx)
		head = t(s)["stepTitle"](n, total, q.get("label") or self.key) if n else None
		body = "\n".join(x for x in (head, wording(s, q) or self.key) if x)
		opts = self.options(s, ctx)
		if opts:
			return [choose(s, body, opts)]
		return [text(with_hint(s, body))]

	def on(self, s, inp, choice, ctx):
		from surveillance.whatsapp.conversation.steps import after

		s.draft.answers = s.draft.answers or {}
		if choice == "skip":
			s.draft.answers[self.key] = None
		elif choice and choice.startswith("a:"):
			picked = next((o for o in choices(s, self.q(ctx)) if o["id"] == choice), None)
			if not picked:
				return None
			s.draft.answers[self.key] = picked["value"]
		elif inp["type"] == "text" and inp["text"].strip() and not choices(s, self.q(ctx)):
			s.draft.answers[self.key] = re.sub(r"\s+", " ", inp["text"]).strip()
		else:
			return stay(text(t(s)["invalid"])) if choices(s, self.q(ctx)) else None
		return go(after(s, self.sid, ctx))


class BackTo(dict):
	"""steps.BACK_TO: added questions go back to the previous step, like the built-in ones."""

	def __missing__(self, sid):
		if isinstance(sid, str) and sid.startswith(PREFIX):
			return None
		raise KeyError(sid)

	def get(self, sid, default=None):
		try:
			return self[sid]
		except KeyError:
			return default

	def __contains__(self, sid):
		return dict.__contains__(self, sid) or (isinstance(sid, str) and sid.startswith(PREFIX))
