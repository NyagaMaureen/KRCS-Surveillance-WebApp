"""Step 4: every message typed during a report is understood, not only the answer to the question on screen.

The step parsers (fields.py) stay first: a tap, a number, a date. Around them:

	before_step     corrections ("sorry, 5 people", "actually it started Monday"), "I already told you", thanks,
	                and flags for the desk (rumour, forwarded, another language). Runs before the step reads it.
	after_step      the step understood its answer, and the message said more ("4, and two of them died"):
	                the other facts are noted too, and questions they answer are not asked.
	not_understood  the step could not read it ("watoto wanne", "they are vomiting since juzi"): the message is
	                read as a whole; after two misses the reporter can pass the report to KRCS staff.
	hazards         floods, fire, violence, missing people: the right hotline, in any state.
	provenance      where each value came from (stated / normalised / inferred / unknown), for extraction_details.

Gather -> Understand -> Normalise -> Merge -> Next: extract.extract_report gathers and understands (the extraction
service, or keywords), _clean normalises to Frappe's names, merge() fills the draft, and next_state() picks the one
question still worth asking.
"""

import json
import re

from surveillance.whatsapp.conversation.core import (
	ANIMALS,
	STATES,
	State,
	_call,
	go,
	nairobi_date,
	normalize,
	quiet,
	show_date,
	stay,
	t,
)
from surveillance.whatsapp.conversation.steps import (
	BACK_TO,
	STEP_FIELD,
	after,
	auto_sub_county,
	choose,
	first_missing,
	missing_steps,
)
from surveillance.whatsapp.extract import APPROX, extract_report, find_symptoms, numbers_in
from surveillance.whatsapp.messages import text

# Steps whose answer is a value that a longer message can add to. The name, the place and notes take any text.
READ_MORE = {
	"r_category", "r_symptoms", "r_symptoms_more", "r_count", "r_age", "r_exposure", "r_deaths", "r_onset",
	"r_onset_date",
}  # fmt: skip
SUB_STEPS = {"r_symptoms_more": "r_symptoms", "r_onset_date": "r_onset"}
ASK_ON_CONFLICT = ("onset_date", "affected_count", "deaths_count")
NUMERIC = ("affected_count", "deaths_count")
MIN_WORDS = 4  # a step answer this long is read for other facts too
MAX_TRIES = 2  # misses on one step before "pass to KRCS staff" is offered
SAID = 12  # messages kept for "I already told you"

CORRECTION = re.compile(
	r"\b(actually|sorry|i meant|i mean|correction|no wait|not \w+ but|change it to|samahani|kumbe|nilikosea|"
	r"nilimaanisha|si \w+ ni|badilisha)\b"
)
ALREADY = (
	"already told", "already said", "already sent", "already mentioned", "i told you", "told you already",
	"said it already", "nimeshasema", "nimesema tayari", "nilishasema", "nimeshakwambia", "nilikwambia",
	"nimekwambia", "nimeshaeleza", "nilishaeleza",
)  # fmt: skip
THANKS = {"thanks", "thank you", "thank u", "thx", "asante", "asante sana", "shukran", "ok thanks", "sawa asante"}
RUMOUR = (
	"i heard", "heard that", "people say", "people are saying", "they say", "rumour", "rumor", "not sure if true",
	"nimesikia", "nilisikia", "wanasema", "watu wanasema", "uvumi", "inasemekana", "eti",
)  # fmt: skip
# Somali, the other language many reporters in Dadaab and Kakuma write in: sent to a person, not guessed at.
SOMALI = {
	"waa", "iyo", "waxaa", "waxay", "qof", "dad", "dadka", "caruur", "carruurta", "ayaa", "jiro", "xanuun",
	"cudur", "qandho", "shuban", "matag", "dhintay", "halkan", "maanta", "shalay", "badan", "aad",
}  # fmt: skip
# Not a health signal, but a life may be at risk: the right number first, then the conversation goes on.
HAZARDS = {
	"flood": ("flood", "floods", "flooding", "flooded", "mafuriko", "maji yamejaa", "maji yamefurika"),
	"fire": ("fire", "on fire", "house burning", "nyumba inaungua", "moto mkubwa", "imeungua moto"),
	"gbv": (
		"rape", "raped", "defiled", "sexual violence", "sexually assaulted", "gbv", "beaten by my husband",
		"domestic violence", "amebakwa", "alibakwa", "ubakaji", "kubakwa", "dhuluma ya kijinsia", "amenajisiwa",
	),
	"missing": (
		"missing person", "missing child", "lost child", "is missing", "has been missing", "went missing",
		"amepotea", "mtoto amepotea", "hajulikani alipo", "hajarudi nyumbani",
	),
}  # fmt: skip


def _text(inp):
	return (inp.get("text") or "").strip() if inp.get("type") == "text" else ""


def _has(value, phrases):
	n = f" {normalize(value)} "
	return any(f" {normalize(p)} " in n for p in phrases)


def in_report(s):
	return bool(s.draft) and s.state in BACK_TO


def focus_of(state):
	return STEP_FIELD.get(SUB_STEPS.get(state, state))


def extract(s, value, ctx):
	return extract_report(value, ctx, nairobi_date(getattr(ctx, "message_at", None) or ctx.now()), s.lang)


# --- provenance (4c) ---------------------------------------------------------------------------------------------


def note_fact(d, field, source, confidence=1.0, evidence=()):
	d.facts = d.facts or {}
	d.facts[field] = {
		"source": source,
		"confidence": round(float(confidence or 0), 2),
		"evidence": [e for e in evidence if e][:3],
	}


def facts_from(d, x, fields):
	for field in fields:
		note_fact(
			d, field, (x.get("source") or {}).get(field, "stated"), (x.get("confidence") or {}).get(field) or 0.7,
			(x.get("evidence") or {}).get(field) or [],
		)  # fmt: skip


def uncertain(d, what):
	d.uncertain = d.uncertain or []
	if what not in d.uncertain:
		d.uncertain.append(what)


def add_flag(d, flag):
	d.flags = d.flags or []
	if flag not in d.flags:
		d.flags.append(flag)


PROVENANCE_FIELDS = (
	"reporter_name", "category", "signal_type", "symptoms", "affected_count", "age_group", "animal_exposure",
	"deaths_count", "onset_date", "region", "sub_county", "location_name",
)  # fmt: skip


def provenance(s, ctx):
	"""{fields: {field: {value, source, confidence, evidence}}, absent_symptoms, uncertainties, flags}. A value with
	no recorded source was tapped or typed as the answer to its own question: stated, confidence 1."""
	d = s.draft
	facts = d.facts or {}
	out = {}
	for field in PROVENANCE_FIELDS:
		value = d.get(field)
		if value in (None, "", []):
			if field in ("age_group", "animal_exposure", "location_name"):
				continue
			out[field] = {"value": None, "source": "unknown", "confidence": 0, "evidence": []}
			continue
		f = facts.get(field)
		if field == "category" and d.category_assumed:
			f = {"source": "inferred", "confidence": 0.6, "evidence": ["nothing in the message pointed to animals"]}
		elif (field == "region" and d.region_from_pin) or (field == "sub_county" and d.sub_county_from_pin):
			f = {"source": "normalised", "confidence": 0.9, "evidence": ["nearest sub-county centre to the GPS pin"]}
		out[field] = {"value": value, **(f or {"source": "stated", "confidence": 1.0, "evidence": []})}
	return {
		"fields": out,
		"absent_symptoms": list(d.absent_symptoms or []),
		"uncertainties": [*(d.uncertain or []), *(f"not answered: {m}" for m in missing_steps(s, ctx))],
		"flags": list(d.flags or []),
	}


def provenance_note(s, ctx):
	return "Provenance (JSON): " + json.dumps(provenance(s, ctx), ensure_ascii=False, separators=(",", ":"))


def flags_note(s):
	d = s.draft
	lines = {
		"rumour": "Flag: the reporter heard this from others (rumour); not seen first hand.",
		"forwarded": "Flag: a forwarded WhatsApp message, not the reporter's own words.",
		"other_language": "Flag: written in another language (Somali?); needs a person to read it.",
		"handoff": "Flag: the reporter asked for KRCS staff after the bot did not understand; answers may be missing.",
		"conflict": "Flag: the reporter gave two different values; see the conversation.",
		"abandoned": "Flag: the reporter stopped answering part-way (abandoned); sent as it was.",
	}
	return "\n".join(lines.get(f, f"Flag: {f}") for f in d.flags or []) or None


def needs_review(s):
	"""4o: reports the bot could not settle go to the Review Queue (Case Report force_review)."""
	d = s.draft
	return bool(set(d.flags or []) & {"rumour", "forwarded", "other_language", "handoff", "abandoned"})


# --- merging (4b, 4e) --------------------------------------------------------------------------------------------


def show(s, field, value, ctx):
	from surveillance.whatsapp.conversation.voice import show as voice_show

	return voice_show(s, field, value, ctx)


def merge(s, x, ctx, focus=None, skip=(), overwrite=()):
	"""Fill empty fields from an extraction; (added, changed, conflict). `focus` may also take an "offered" value (the
	answer to the question on screen, said vaguely); `overwrite` replaces values (a correction); `skip` is left alone
	(the step just answered it). An assumed category gives way to a stated one."""
	d = s.draft
	values = dict(x["fill"])
	if focus and focus not in values and focus in x["offered"]:
		values[focus] = x["offered"][focus]
	added, changed, conflict = [], [], None
	if d.latitude is not None or d.region:
		for k in ("region", "sub_county"):  # the pin or the answer says where; words in passing don't move it
			if k in values and d[k] and values[k] != d[k]:
				values.pop(k)
	for field, value in values.items():
		if field in skip:
			continue
		if field == "symptoms":
			new = [v for v in value if v not in d.symptoms]
			if new:
				d.symptoms = [*d.symptoms, *new]
				added.append(show(s, field, new, ctx))
			continue
		now = d[field]
		assumed = field == "category" and d.category_assumed
		if now in (None, "") or assumed or field in overwrite:
			if now == value:
				if assumed:
					d.category_assumed = False
				continue
			d[field] = value
			if assumed:
				d.category_assumed = False
			facts_from(d, x, [field])
			(changed if field in overwrite and now not in (None, "") else added).append(show(s, field, value, ctx))
			if d.extraction and d.extraction.get("filled") is not None:
				d.extraction.filled[field] = value
		elif now != value and field in ASK_ON_CONFLICT and not conflict:
			conflict = {"field": field, "value": value, "typed": now}
	absent = [a for a in x.get("absent") or [] if a not in d.symptoms]
	if absent:
		d.absent_symptoms = [*dict.fromkeys([*(d.absent_symptoms or []), *absent])]
	if d.category == ANIMALS:
		d.age_group = d.animal_exposure = None
	if d.region and not d.sub_county:
		auto_sub_county(s, ctx)
	if d.free:
		d.followups = [*d.followups, *(m for m in missing_steps(s, ctx) if m not in d.followups)]
	return added, changed, conflict


def next_state(s, ctx, state=None):
	"""On from the step on screen once it is answered, past any later step that is answered already."""
	state = state or s.state
	here = BACK_TO.get(state, False)
	if here is False:
		return state
	step = here or state
	field = STEP_FIELD.get(step)
	if field and s.draft[field] not in (None, "", []):
		return first_missing(s, ctx) if s.draft.free else skip_answered(s, after(s, step, ctx), ctx)
	return state


def skip_answered(s, state, ctx):
	"""Guided steps: a step whose value a longer message gave already is not asked (4f)."""
	seen = set()
	while state in STEP_FIELD and state not in seen and not s.editing:
		seen.add(state)
		if s.draft[STEP_FIELD[state]] in (None, "", []):
			return state
		state = after(s, state, ctx)
	return state


def alert(s, words, x, ctx, source="text"):
	"""4k: danger signs or deaths mentioned anywhere in a report reach the desk at once (as voice notes do, 3s)."""
	d = s.draft
	deaths = (x["fill"].get("deaths_count") or 0) if d else 0
	if not d or d.voice_alerted or not (x["danger_signs"] or deaths):
		return
	d.voice_alerted = True
	_call(ctx, "on_voice_alert", session=s, words=words, danger_signs=list(x["danger_signs"]), deaths=deaths)


def said(s, value):
	d = s.draft
	d.said = [*(d.said or []), value[:300]][-SAID:]


# --- before the step ---------------------------------------------------------------------------------------------


def flags_for(s, inp, value):
	d = s.draft
	if inp.get("forwarded"):
		add_flag(d, "forwarded")
	if value and _has(value, RUMOUR):
		add_flag(d, "rumour")
	words = normalize(value).split()
	if len(words) >= 3 and sum(w in SOMALI for w in words) >= 2:
		add_flag(d, "other_language")
		return True
	return False


def before_step(s, inp, ctx):
	"""None: the step reads the message as usual."""
	if not in_report(s):
		return None
	value = _text(inp)
	other = flags_for(s, inp, value)
	if not value:
		return None
	said(s, value)
	n = normalize(value)
	if other and not s.draft.other_language_told:
		s.draft.other_language_told = True
		return stay(text(t(s)["otherLanguage"]))
	if n in THANKS:
		return stay(text(t(s)["thanksMidReport"]))
	if _has(value, ALREADY):
		return already_told(s, ctx)
	if CORRECTION.search(n):
		return correction(s, value, ctx)
	return None


def already_told(s, ctx):
	"""4n: "I already told you": everything they wrote in this report is read again, the question only if it is
	still not there."""
	d = s.draft
	earlier = "\n".join(x for x in [d.description, *(d.said or [])[:-1]] if x)
	focus = focus_of(s.state)
	if earlier:
		x = extract(s, earlier, ctx)
		added, _, _ = merge(s, x, ctx, focus=focus)
		if added:
			return go(next_state(s, ctx), text(t(s)["alreadyFound"](", ".join(added))))
	return stay(text(t(s)["alreadySorry"]))


def correction(s, value, ctx):
	"""4e: a cue ("sorry", "actually", "kumbe") and a new value: the value is replaced and said back. A bare number
	("sorry, 5") on a count step is that step's answer, left to the step."""
	d = s.draft
	focus = focus_of(s.state)
	x = extract(s, value, ctx)
	values = {**x["offered"], **x["fill"]}
	# Where, and the category ("people" in "sorry, 5 people"), are not changed by a correction in passing.
	overwrite = {f for f in values if f not in ("symptoms", "category", "region", "sub_county", "location_name")}
	n = normalize(value)
	nums = numbers_in(value)
	m = re.search(r"\bnot (\w+(?: \w+)?)", n) or re.search(r"\bsi (\w+) ni\b", n)
	if not (overwrite & set(NUMERIC)) and nums:
		old = numbers_in(m.group(1))[0][0] if m and numbers_in(m.group(1)) else None
		target = next((f for f in NUMERIC if old is not None and d[f] == old), None)
		if not target and focus not in NUMERIC and d.last_field in NUMERIC:
			target = d.last_field
		new = [v for v, _ in nums if v != old]
		if target and len(new) == 1 and (target != "affected_count" or new[0] >= 1):
			x = {**x, "fill": {**x["fill"], target: new[0]}}
			x["source"] = {**(x.get("source") or {}), target: "stated"}
			x["confidence"] = {**(x.get("confidence") or {}), target: 0.9}
			x["evidence"] = {**(x.get("evidence") or {}), target: [value[:80]]}
			overwrite.add(target)
	if focus in overwrite and focus not in (d.last_field,) and d[focus] in (None, "", []):
		overwrite.discard(focus)  # the answer to the question on screen, not a correction
	removed = [sid for sid in x.get("absent") or [] if sid in d.symptoms]
	d.symptoms = [sid for sid in d.symptoms if sid not in removed]
	added, changed, conflict = merge(s, x, ctx, focus=focus, overwrite=overwrite)
	if removed:
		from surveillance.whatsapp.conversation.core import symptom_labels

		changed.append(t(s)["removedSymptoms"](symptom_labels(removed, ctx.data.catalog()["symptoms"]).lower()))
	if not (added or changed):
		return None
	for f in overwrite:
		uncertain(d, f"{f} corrected by the reporter")
	say = [text(t(s)["changed"](", ".join([*changed, *added])))]
	if s.state == "r_symptoms_more" or (s.state == "r_symptoms" and d.symptoms):
		return go("r_symptoms_more", *say)
	return go(next_state(s, ctx), *say)


# --- after the step ----------------------------------------------------------------------------------------------


def after_step(s, inp, res, state, ctx):
	"""The step `state` read its answer from this message. A longer message may say more: noted too (4b)."""
	if not s.draft or state not in READ_MORE:
		return res
	value = _text(inp)
	focus = focus_of(state)
	s.draft.tries = None
	s.draft.last_field = focus
	if not value:
		return res
	words = normalize(value).split()
	if focus in NUMERIC and set(words) & APPROX:
		note_fact(s.draft, focus, "stated", 0.75, [value[:80]])
		uncertain(s.draft, f"{focus} is approximate")
	elif focus in ("onset_date",) and not re.search(r"\d", value):
		note_fact(s.draft, focus, "normalised", 0.9, [value[:80]])
	added, conflict = [], None
	if len(words) >= MIN_WORDS:
		x = extract(s, value, ctx)
		alert(s, value, x, ctx)
		added, _, conflict = merge(s, x, ctx, skip=(focus,))
	res = {**res, "say": [*(res.get("say") or []), *([text(t(s)["alsoNoted"](", ".join(added)))] if added else [])]}
	target = res.get("go")
	if target in STEP_FIELD:  # a later step an earlier message answered is not asked
		res["go"] = first_missing(s, ctx) if s.draft.free and added else skip_answered(s, target, ctx)
	if conflict:
		return ask_conflict(s, conflict, res.get("go") or s.state, res["say"])
	return res


# --- not understood ----------------------------------------------------------------------------------------------


def not_understood(s, inp, res, ctx):
	"""The step could not read the message (res None, or its "please type a number" reply). None: carry on as before
	(the step's own reply, then router.unhandled)."""
	if not in_report(s) or s.state in ("r_place", "r_place_gps", "r_place_name", "r_name", "r_extra"):
		return None
	value = _text(inp)
	if len(normalize(value)) < 2:
		return None
	d = s.draft
	x = extract(s, value, ctx)
	elsewhere = x["fill"].get("region") and d.region and x["fill"]["region"] != d.region
	new_signs = [v for v in x["fill"].get("symptoms") or [] if v not in d.symptoms]
	if elsewhere or (x["is_report"] and d.symptoms and new_signs and len(normalize(value).split()) >= MIN_WORDS):
		# Another place, or a whole new report once this one already describes an event: router.unhandled asks
		# whether it belongs to this report or is a new one (4h).
		return None
	alert(s, value, x, ctx)
	focus = focus_of(s.state)
	added, _, conflict = merge(s, x, ctx, focus=focus)
	if added or conflict:
		d.tries = None
		say = [text(t(s)["understoodNoted"](", ".join(added)))] if added else []
		if conflict:
			return ask_conflict(s, conflict, next_state(s, ctx), say)
		if s.state == "r_symptoms" and d.symptoms:
			return go("r_symptoms_more", *say)
		return go(next_state(s, ctx), *say)
	d.tries = {**(d.tries or {}), s.state: ((d.tries or {}).get(s.state) or 0) + 1}
	if d.tries[s.state] < MAX_TRIES:
		return None
	first = (res or {}).get("say") or [text(t(s)["invalid"])]
	return stay(*first, choose(s, t(s)["handoffOffer"], [{"id": "u_handoff", "title": t(s)["handoffButton"]}]))


def handoff(s, ctx):
	"""4o: the reporter gave up on a question: the report goes to the Review Queue as it is."""
	from surveillance.whatsapp.conversation.report import submit

	d = s.draft
	if not d:
		return go(s.state)
	add_flag(d, "handoff")
	d.incomplete = bool(missing_steps(s, ctx))
	if not d.reporter_name and s.profile_name:
		d.reporter_name = s.profile_name[:140]
	res = submit(s, ctx)
	return {**res, "say": [text(t(s)["handoffDone"]), *(res.get("say") or [])]}


# --- conflicts (4e) ----------------------------------------------------------------------------------------------


def ask_conflict(s, conflict, back, say):
	d = s.draft
	asked = d.conflicts_asked or []
	if conflict["field"] in asked:
		return go(back, *say)  # asked once: the earlier answer stands
	d.conflicts_asked = [*asked, conflict["field"]]
	d.conflict = conflict
	d.conflict_back = back
	return go("u_conflict", *say)


class UConflict(State):
	""""Earlier you said 4 people, now 6. Which is right?" Asked once per field."""

	def options(self, s, ctx):
		c = s.draft.conflict
		return [
			{"id": "new", "title": self.value(s, c["field"], c["value"], ctx)[:20], "aliases": ["new", "second", "mpya"]},
			{"id": "old", "title": self.value(s, c["field"], c["typed"], ctx)[:20], "aliases": ["old", "first", "zamani"]},
		]

	@staticmethod
	def value(s, field, value, ctx):
		return show_date(value) if field == "onset_date" else str(value)

	def prompt(self, s, ctx):
		c = s.draft.conflict
		name = t(s)["f"][c["field"]]
		old, new = (self.value(s, c["field"], c[k], ctx) for k in ("typed", "value"))
		return [choose(s, t(s)["conflictAsk"](name, old, new), self.options(s, ctx))]

	def on(self, s, inp, choice, ctx):
		d = s.draft
		if choice not in ("new", "old"):
			return None
		c, back = d.conflict, d.conflict_back
		d.conflict = d.conflict_back = None
		if choice == "new":
			d[c["field"]] = c["value"]
			note_fact(d, c["field"], "stated", 0.9, ["chosen after two different answers"])
		add_flag(d, "conflict")
		return go(next_state(s, ctx, back) if back in BACK_TO else back)


# --- hazards (4d) ------------------------------------------------------------------------------------------------


def hazards(s, inp):
	"""Messages to put first: the hotline for a flood, fire, violence or a missing person, once per session each."""
	value = _text(inp)
	if not value:
		return []
	told = s.hazards_told or []
	found = [k for k, words in HAZARDS.items() if k not in told and _has(value, words)]
	if not found:
		return []
	s.hazards_told = [*told, *found]
	return [text("\n\n".join(t(s)["hazard"][k] for k in found))]


# --- report plus question (4d) -----------------------------------------------------------------------------------

QUESTION_START = {
	"what", "how", "why", "when", "where", "which", "who", "should", "can", "is", "are", "do", "does",
	"nini", "vipi", "je", "lini", "wapi", "gani", "kwanini", "nifanye", "tufanye", "naweza", "tunaweza",
}  # fmt: skip


def split_question(value):
	"""(report part, question part) of a message that does both: "3 kids have diarrhoea. what should we do". The
	question part ends in "?" or starts with a question word; it is at least three words."""
	parts = [p.strip() for p in re.split(r"(?<=[.?!\n])\s+|\n", value) if p.strip()]
	if len(parts) < 2:
		m = re.search(r"\b(what should|what do|what can|how can|how do|should we|should i|tufanye nini|nifanye nini)\b", value, re.I)
		if not m or m.start() < 10:
			return value, None
		parts = [value[: m.start()].strip(" ,;-"), value[m.start() :].strip()]
	questions = [
		p for p in parts if len(normalize(p).split()) >= 3
		and (p.endswith("?") or normalize(p).split()[0] in QUESTION_START or _has(p, ("nifanye nini", "tufanye nini")))
	]  # fmt: skip
	if not questions or len(questions) == len(parts):
		return value, None
	return " ".join(p for p in parts if p not in questions), " ".join(questions)


STATES.update({"u_conflict": UConflict()})
