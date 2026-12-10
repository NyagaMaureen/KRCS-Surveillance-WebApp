"""Free-text report -> Case Report fields (AI/ML spec §3.1, SRS H.12).

The extraction service (agents/chatbot POST /extract, later the NLP service W-16) does the work. When it is not
configured or can't be reached, a small keyword fallback here finds symptoms, a count, today/yesterday and
region / sub-county names; the conversation asks for everything else.
Only values at or above AUTOFILL confidence are filled in (AI/ML §7.1: 70%), and every value is checked against
Frappe's own lists before it is used.

Does not import frappe, like the conversation package: the client is built in jobs.make_context.
"""

import re
from datetime import date, timedelta

import requests

from surveillance.whatsapp import content as C
from surveillance.whatsapp.redact import redact

AUTOFILL = 0.7
FIELDS = [
	"symptoms", "affected_count", "deaths_count", "category", "age_group", "animal_exposure",
	"onset_date", "region", "sub_county", "location_name",
]  # fmt: skip


class ExtractionError(Exception):
	pass


class ExtractionClient:
	def __init__(self, url, token=None, timeout=8):
		self.url = url.rstrip("/") + "/extract"
		self.headers = {
			"Accept": "application/json",
			**({"Authorization": f"Bearer {token}"} if token else {}),
		}
		self.timeout = timeout

	def post(self, body):
		r = requests.post(self.url, json=body, headers=self.headers, timeout=self.timeout)
		if not r.ok:
			raise ExtractionError(f"POST /extract -> {r.status_code}", r.status_code)
		return r.json()

	def extract(self, body):
		"""Retries once on a timeout, connection error or 5xx."""
		try:
			return self.post(body)
		except ExtractionError as e:
			if e.args[1] < 500:
				raise
		except requests.RequestException:
			pass
		try:
			return self.post(body)
		except requests.RequestException as e:
			raise ExtractionError(str(e)) from e


def normalize(value):
	return re.sub(r"\s+", " ", re.sub(r"[^\w' ]+|_", " ", str(value or "").lower())).strip()


def symptom_key(label):
	"""'Fever (hot body)' -> 'fever', the form used in content.py."""
	return normalize(re.sub(r"\([^)]*\)", "", label))


def find_symptoms(value, symptoms, negated=None):
	"""Symptom names and their everyday words found anywhere in free text ("my child has homa and is vomiting"),
	longest first so "maumivu ya tumbo" isn't also read as something shorter; "no fever" is skipped, and put in
	`negated` when a list is given (Step 4l: "no fever, just vomiting")."""
	phrases = [
		(normalize(p), x["name"])
		for x in symptoms
		for p in [x["label"], symptom_key(x["label"]), *C.SYMPTOM_WORDS.get(symptom_key(x["label"]), [])]
	]
	phrases.sort(key=lambda p: -len(p[0]))
	rest = f" {normalize(value)} "
	found = []
	for phrase, name in phrases:
		if not phrase:
			continue
		i = rest.find(f" {phrase} ")
		while i != -1:
			before = rest[:i].strip().split(" ")[-1]
			rest = rest[: i + 1] + "#" * len(phrase) + rest[i + 1 + len(phrase) :]
			if before not in C.NEGATIONS:
				found.append((i, name))
			elif negated is not None and name not in negated:
				negated.append(name)
			i = rest.find(f" {phrase} ")
	present = list(dict.fromkeys(name for _, name in sorted(found, key=lambda f: f[0])))
	if negated is not None:
		negated[:] = [n for n in negated if n not in present]
	return present


NUMBER_WORDS = {
	"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
	"eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17,
	"eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "hundred": 100,
	"moja": 1, "mmoja": 1, "mbili": 2, "wawili": 2, "tatu": 3, "watatu": 3, "nne": 4, "wanne": 4, "tano": 5,
	"watano": 5, "sita": 6, "saba": 7, "nane": 8, "wanane": 8, "tisa": 9, "kumi": 10, "ishirini": 20,
	"thelathini": 30, "arobaini": 40, "hamsini": 50, "mia": 100,
}  # fmt: skip
NUMBER_WORDS["dozen"] = 12
TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "ishirini": 20, "thelathini": 30, "arobaini": 40, "hamsini": 50}
APPROX = {"about", "around", "almost", "nearly", "over", "roughly", "approximately", "karibu", "kama", "takriban"}


def number_at(words, i):
	"""(value, words used) for a number starting at words[i]: "12", "five", "twenty five", "kumi na mbili"."""
	w = words[i]
	if re.fullmatch(r"\d{1,6}", w):
		return int(w), 1
	n = NUMBER_WORDS.get(w)
	if n is None:
		return None, 0
	nxt = words[i + 1] if i + 1 < len(words) else None
	if w in TENS and nxt in NUMBER_WORDS and NUMBER_WORDS[nxt] < 10:
		return n + NUMBER_WORDS[nxt], 2
	if w in ("kumi", *TENS) and nxt == "na" and i + 2 < len(words) and NUMBER_WORDS.get(words[i + 2], 99) < 10:
		return n + NUMBER_WORDS[words[i + 2]], 3
	return n, 1


def numbers_in(value):
	"""Every number in a message, digits or words: [(value, index)]. "4 or 5" gives two."""
	words = [w for w in normalize(value).split(" ") if w]
	out, i = [], 0
	while i < len(words):
		n, used = number_at(words, i)
		if n is not None:
			out.append((n, i))
			i += used
		else:
			i += 1
	return out


def count_words(value):
	"""A count for the "how many" steps, also in words ("five", "wanne", "kumi na mbili"), with or without
	"about". One number only: "4 or 5" is asked again."""
	found = numbers_in(value)
	return found[0][0] if len(found) == 1 else None


# Deaths in passing (Step 4k): "2 died", "watoto wawili wamefariki", "a child died", "no one died".
DIED = {
	"died", "dead", "death", "deaths", "passed", "wamekufa", "walikufa", "wamefariki", "walifariki", "vifo",
	"amekufa", "alikufa", "amefariki", "alifariki", "kifo", "aliyekufa", "waliokufa", "waliofariki",
}  # fmt: skip
DIED_ONE = {"amekufa", "alikufa", "amefariki", "alifariki", "kifo"}
# "hakuna mtu amekufa", "no one has died", "nobody here has died", "none of them died", "has not died".
NOT_DIED = {"no", "nobody", "none", "hakuna", "not", "never", "hasn't", "haven't", "hasnt", "havent"}
NO_ONE = {"no one", "nobody", "none", "hakuna", "hakuna aliyekufa", "hakuna mtu"}
ONE_WORDS = {"a", "an", "the", "one", "he", "she", "mtoto", "mtu", "baby", "child", "mother", "father"}

# Signs that need a health worker now (Step 4k, and the advice in free_text.advice_for). Kept short on purpose:
# the extraction service has the full list; these are the ones a keyword can't misread.
DANGER = {
	"convulsions": ["convulsion", "convulsions", "convulsing", "fits", "seizure", "seizures", "degedege", "kifafa"],
	"unconscious": ["unconscious", "not waking", "cannot wake", "fainted", "amezimia", "kupoteza fahamu", "hajitambui"],
	"bleeding": ["bleeding", "vomiting blood", "kutokwa na damu", "kutapika damu", "damu puani"],
	"difficulty breathing": ["cannot breathe", "can't breathe", "struggling to breathe", "hawezi kupumua", "kupumua kwa shida"],
	"unable to drink": ["not drinking", "cannot drink", "can't drink", "hawezi kunywa", "hanywi"],
	"animal deaths": [],  # set from the words, below
}  # fmt: skip


HEDGE_WORDS = {"maybe", "like", "perhaps", "labda", "a", "some"}
OF_THEM = {"of"}  # "3 of them", "two of us"


def find_count(words):
	"""Number affected, as a field, or None. A number next to a group word ("8 pupils", "watu kama kumi",
	"pupils, maybe 8 or 9", "3 of them") wins over one next to a single person ("one girl"), and a single person
	isn't the count when the message also speaks of a group. "8 or 9" / "8 to 9" is offered (0.6), so it is asked."""
	GROUP, HEDGE = PEOPLE | ANIMALS, APPROX | HEDGE_WORDS
	group, single = None, None
	group_words = any(w in GROUP for w in words)
	for i in range(len(words)):
		n, used = number_at(words, i)
		if not n:
			continue
		j = i + used
		after = words[j] if j < len(words) else None
		back = [words[k] for k in range(i - 1, max(-1, i - 4), -1)]
		while back and back[0] in HEDGE:
			back.pop(0)
		upper, upper_used = None, 0
		if after in ("or", "to", "au", "hadi") and j + 1 < len(words):
			upper, upper_used = number_at(words, j + 1)
			if upper:
				after = words[j + 1 + upper_used] if j + 1 + upper_used < len(words) else None
		kind = (
			"group"
			if after in GROUP or after in OF_THEM or (back and back[0] in GROUP)
			else ("single" if after in ONE_PERSON or (back and back[0] in ONE_PERSON) else None)
		)
		if not kind:
			continue
		approx = i > 0 and words[i - 1] in APPROX
		value = max(n, upper or 0)
		said = " ".join(words[i - approx : j + (1 + upper_used if upper else 0)])
		field = {
			"value": value, "confidence": 0.6 if upper else 0.75 if approx else 0.9, "evidence": [{"text": said}],
			**({} if said.isdigit() else {"source": "normalised"}),
		}  # fmt: skip
		if kind == "group" and not group:
			group = field
		elif kind == "single" and not single:
			single = field
	return group or (None if group_words and single and single["value"] == 1 else single)


def find_deaths(words):
	"""Deaths stated in the message, or None. A number within three words before a died-word ("2 children died",
	"wawili wamefariki"), or just after ("deaths 2", "vifo 3"); a singular form alone is one."""
	text = " ".join(words)
	if any(f" {x} " in f" {text} " for x in ("no one died", "nobody died", "none died", "no deaths", "hakuna aliyekufa", "hakuna vifo", "hakuna kifo")):
		return 0
	for i, w in enumerate(words):
		if w not in DIED:
			continue
		if any(x in NOT_DIED for x in words[max(0, i - 4) : i]):
			return 0
		for k in range(max(0, i - 3), i):
			n, _ = number_at(words, k)
			if n is not None:
				return n
		for k in range(i + 1, min(len(words), i + 3)):
			n, _ = number_at(words, k)
			if n is not None:
				return n
		if w in DIED_ONE or any(x in ONE_WORDS for x in words[max(0, i - 3) : i]):
			return 1
	return None


def find_danger(value, words, animals):
	text = f" {normalize(value)} "
	signs = [k for k, phrases in DANGER.items() if any(f" {normalize(p)} " in text for p in phrases)]
	if animals and any(w in DIED for w in words):
		signs.append("animal deaths")
	return signs


WEEKDAYS = {
	"monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3, "friday": 4, "saturday": 5, "sunday": 6,
	"jumatatu": 0, "jumanne": 1, "jumatano": 2, "alhamisi": 3, "ijumaa": 4, "jumamosi": 5, "jumapili": 6,
}  # fmt: skip


def find_onset(words, today):
	"""(date, confidence) from relative words, worked out from `today` (the day the message or voice note was sent,
	3m): today / yesterday / juzi, "3 days ago", "siku 3", a weekday (the last one, today included). "Last week"
	is vague: offered (0.5), so a typed or tapped date wins."""
	text = " ".join(words)
	if any(w in words for w in ("today", "leo")) or "this morning" in text or "asubuhi" in words:
		return today, 0.9
	if any(w in words for w in ("yesterday", "jana")) or "last night" in text:
		return _shift(today, -1), 0.9
	if "juzi" in words or "day before yesterday" in text:
		return _shift(today, -2), 0.9
	m = re.search(r"\b(\w+) days? ago\b", text) or re.search(r"\bsiku (\w+)( zilizopita)?\b", text)
	if m:
		n, _ = number_at([m.group(1)], 0)
		if n and n <= 60:
			return _shift(today, -n), 0.85
	day = next((WEEKDAYS[w] for w in words if w in WEEKDAYS), None)
	if day is not None:
		back = (date.fromisoformat(today).weekday() - day) % 7
		return _shift(today, -back), 0.8
	if "last week" in text or "wiki iliyopita" in text or "wiki jana" in text:
		return _shift(today, -7), 0.5
	return None


# Places beyond Frappe's names (Step 4i): camps, settlements and landmarks -> the sub-county they are in, by its
# label. WhatsApp Settings > Place Names adds to and overrides these (KRCS to provide the full list, 6e).
PLACE_NAMES = {
	"ifo": "Dadaab", "ifo 2": "Dadaab", "hagadera": "Dadaab", "dagahaley": "Dadaab", "dadaab camp": "Dadaab",
	"kakuma": "Turkana West", "kalobeyei settlement": "Turkana West",
}  # fmt: skip
FUZZY = 0.84  # how close a misspelling must be to a region or sub-county name ("Dadab" -> Dadaab)


def _close(a, b):
	from difflib import SequenceMatcher

	return len(a) >= 4 and len(b) >= 5 and SequenceMatcher(None, a, b).ratio() >= FUZZY
PEOPLE = {
	"people", "persons", "children", "kids", "patients", "cases", "adults", "men", "women", "boys", "girls",
	"students", "pupils", "babies", "watu", "watoto", "wagonjwa", "wanaume", "wanawake", "wanafunzi", "kesi",
}  # fmt: skip
ONE_PERSON = {"person", "child", "baby", "man", "woman", "boy", "girl", "mtu", "mtoto"}  # counted ("1 person"), not a category
# A bite or scratch is a report even with no symptoms yet (rabies); the service also names the animal.
BITES = {
	"bitten", "bite", "bites", "scratched", "aliumwa", "ameumwa", "waliumwa", "wameumwa", "aling'atwa",
	"ameng'atwa", "alikwaruzwa", "amekwaruzwa",
}  # fmt: skip
ANIMALS = {
	"animals", "cows", "cattle", "goats", "sheep", "camels", "chickens", "donkeys", "livestock", "wanyama",
	"ng'ombe", "ngombe", "mbuzi", "kondoo", "ngamia", "kuku", "punda", "mifugo",
	# 6c: one animal, and more of the words herders use
	"animal", "cow", "goat", "camel", "chicken", "donkey", "calf", "calves", "bull", "bulls", "herd", "flock",
	"poultry", "mnyama", "ndama", "fahali", "mbuzi", "kuku", "bata", "nguruwe", "pig", "pigs",
}  # fmt: skip
SW_MARKERS = {
	"na", "ya", "wa", "kwa", "ni", "kuna", "watu", "watoto", "mtoto", "homa", "kuhara", "kutapika", "tangu",
	"jana", "leo", "wana", "ana", "wagonjwa", "mgonjwa", "sana", "hapa", "huko",
}  # fmt: skip


def _shift(iso, days):
	return (date.fromisoformat(iso) + timedelta(days=days)).isoformat()


def _find_places(words, regions, sub_counties, place_names=None):
	def has(label):
		p = normalize(label).split(" ")
		return any(words[i : i + len(p)] == p for i in range(len(words)))

	def near(label):
		"""A misspelt name, one word ("Dadab", "Hagadera" is exact) or two ("turkana wset")."""
		p = normalize(label)
		n = len(p.split(" "))
		return any(_close(" ".join(words[i : i + n]), p) for i in range(len(words) - n + 1))

	subs = [x for x in sub_counties if has(x["label"])]
	regs = [r for r in regions if has(r["label"])]
	fuzzy = listed = False
	if not subs:
		# A camp or landmark from the place list, longest name first ("ifo 2" before "ifo").
		for name, label in sorted((place_names or {}).items(), key=lambda p: -len(p[0])):
			if has(name):
				subs = [x for x in sub_counties if normalize(x["label"]) == normalize(label) or x["name"] == label]
				listed = name
				break
	if not subs and not regs:
		subs = [x for x in sub_counties if near(x["label"])]
		regs = [r for r in regions if near(r["label"])]
		fuzzy = True
	out = {}
	if len(regs) == 1:
		out["region"] = {"value": regs[0]["name"], "confidence": 0.9}
	if len(subs) == 1:
		sub = subs[0]
		region_name = next((r["label"] for r in regions if r["name"] == sub["region"]), "")
		same_name = normalize(region_name) == normalize(sub["label"])
		out["sub_county"] = {"value": sub["name"], "confidence": 0.6 if same_name else 0.9}
		out.setdefault("region", {"value": sub["region"], "confidence": 0.9})
	if fuzzy:  # a guess from spelling: filled in (and shown at review), but below a name typed exactly
		out = {k: {**v, "confidence": min(v["confidence"], 0.75)} for k, v in out.items()}
	if (fuzzy or listed) and out:  # 4c: not the reporter's words but what they were matched to
		out = {k: {**v, "source": "normalised", **({"evidence": [{"text": listed}]} if listed else {})} for k, v in out.items()}
	return out


def local_extract(value, catalog, sub_counties, today, place_names=None):
	words = [w for w in normalize(value).split(" ") if w]
	fields = {}
	absent = []
	symptoms = find_symptoms(value, catalog["symptoms"], absent)
	if symptoms:
		fields["symptoms"] = {"value": symptoms, "confidence": 0.9}
	count = find_count(words)
	if count:
		fields["affected_count"] = count
	deaths = find_deaths(words)
	if deaths is not None:
		fields["deaths_count"] = {"value": deaths, "confidence": 0.85}
	onset = find_onset(words, today)
	if onset:  # worked out from "yesterday", "juzi", "3 days ago"...
		fields["onset_date"] = {"value": onset[0], "confidence": onset[1], "source": "normalised"}
	people = any(w in PEOPLE for w in words)
	animals = any(w in ANIMALS for w in words)
	if people or animals:
		category = "Human Disease" if people else "Animal Disease"   # the "All Disease" category was retired; animal contact is kept in animal_exposure
		fields["category"] = {"value": category, "confidence": 0.8}
	if any(w in BITES for w in words):
		fields["animal_exposure"] = {"value": "Bite or scratch", "confidence": 0.8}
		fields.setdefault("category", {"value": "Human Disease", "confidence": 0.8})
	fields.update(_find_places(words, catalog["regions"], sub_counties, place_names))
	danger = find_danger(value, words, animals)
	return {
		"extractor": "keywords-fallback",
		"language": "sw" if sum(w in SW_MARKERS for w in words) >= 2 else "en",
		# Deaths or danger signs with no symptom named are still a report (4o: never "not a report").
		"is_report": bool(
			fields.get("symptoms") or fields.get("affected_count") or fields.get("animal_exposure")
			or (deaths or 0) > 0 or danger
		),
		"fields": {
			k: {"evidence": [], **f, "autofill": f["confidence"] >= AUTOFILL} for k, f in fields.items()
		},
		"absent_symptoms": absent,
		"danger_signs": danger,
		"threat": "high" if danger or (deaths or 0) > 0 else "routine",
		"mentioned_diseases": [],
		"notes": ["extraction service not used: keyword fallback"],
	}


def _vocabulary(ctx):
	catalog = ctx.data.catalog()
	sub_counties = [
		{**x, "region": r["name"]} for r in catalog["regions"] for x in ctx.data.sub_counties(r["name"])
	]
	return catalog, sub_counties


def place_names(ctx):
	"""PLACE_NAMES plus WhatsApp Settings > Place Names ("Ifo market = Dadaab", one per line)."""
	get = getattr(ctx.data, "place_names", None)
	extra = {}
	try:
		extra = (get() if get else None) or {}
	except Exception:
		if getattr(ctx, "log_error", None):
			ctx.log_error("WhatsApp place names could not be loaded")
	return {**PLACE_NAMES, **{normalize(k): v for k, v in extra.items() if normalize(k)}}


def extract_report(value, ctx, today, language=None):
	"""Extract, then keep only values Frappe knows: {fill, offered, evidence, confidence, is_report, ...}."""
	catalog, sub_counties = _vocabulary(ctx)
	raw = None
	if getattr(ctx, "extractor", None):
		try:
			raw = ctx.extractor.extract(
				{
					"text": redact(value),  # 5c: the whole message is read, however long
					"language": language,
					"today": today,
					"vocabulary": {
						"symptoms": [
							{"id": s["name"], "label": s["label"], "category": s.get("category")}
							for s in catalog["symptoms"]
						],
						"regions": [{"id": r["name"], "label": r["label"]} for r in catalog["regions"]],
						"sub_counties": [
							{"id": x["name"], "label": x["label"], "region": x["region"]}
							for x in sub_counties
						],
					},
				}
			)
		except Exception:
			if getattr(ctx, "log_error", None):
				ctx.log_error("WhatsApp extraction service failed; keyword fallback used")
	names = place_names(ctx)
	if raw is None:
		raw = local_extract(value, catalog, sub_counties, today, names)
	else:
		# The service knows Frappe's names only: camps, landmarks and misspellings are resolved here (4i). Signs the
		# message rules out ("no fever") are kept too, when the service does not return them.
		words = [w for w in normalize(value).split(" ") if w]
		fields = raw.setdefault("fields", {})
		if not (fields.get("sub_county") or {}).get("value"):
			for k, f in _find_places(words, catalog["regions"], sub_counties, names).items():
				fields.setdefault(k, {"evidence": [], **f, "autofill": f["confidence"] >= AUTOFILL})
		if "absent_symptoms" not in raw:
			absent = []
			find_symptoms(value, catalog["symptoms"], absent)
			raw["absent_symptoms"] = absent
	return _clean(raw, catalog, sub_counties, today)


def _valid(field, value, catalog, sub_counties, fields, today):
	if field == "symptoms":
		ids = {s["name"] for s in catalog["symptoms"]}
		return isinstance(value, list) and bool(value) and all(v in ids for v in value)
	if field == "affected_count":
		return isinstance(value, int) and 1 <= value <= 100_000
	if field == "deaths_count":
		return isinstance(value, int) and 0 <= value <= 100_000
	if field == "region":
		return any(r["name"] == value for r in catalog["regions"])
	if field == "sub_county":
		region = (fields.get("region") or {}).get("value")
		return any(x["name"] == value and x["region"] == region for x in sub_counties)
	if field == "onset_date":
		return bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(value))) and _shift(today, -365) <= value <= today
	if field == "location_name":
		return isinstance(value, str) and len(value.strip()) >= 2
	return value in (catalog["options"].get(field) or [])  # Select fields: only options this Case Report has


def _clean(raw, catalog, sub_counties, today):
	fields = raw.get("fields") or {}
	out = {"fill": {}, "offered": {}, "evidence": {}, "confidence": {}, "source": {}}
	for field in FIELDS:
		f = fields.get(field)
		if not f or not _valid(field, f.get("value"), catalog, sub_counties, fields, today):
			continue
		target = out["fill"] if f.get("autofill") and f.get("confidence", 0) >= AUTOFILL else out["offered"]
		target[field] = f["value"].strip()[:140] if field == "location_name" else f["value"]
		out["confidence"][field] = f.get("confidence")
		out["evidence"][field] = [e.get("text") for e in f.get("evidence") or [] if e.get("text")]
		out["source"][field] = f.get("source") if f.get("source") in ("stated", "normalised", "inferred") else "stated"
	ids = {s["name"] for s in catalog["symptoms"]}
	return {
		**out,
		"absent": [a for a in raw.get("absent_symptoms") or [] if a in ids and a not in (out["fill"].get("symptoms") or [])],
		"extractor": raw.get("extractor") or "unknown",
		"language": "sw" if raw.get("language") == "sw" else "en",
		"is_report": bool(raw.get("is_report")),
		"threat": raw.get("threat") or "routine",
		"safety": raw.get("safety"),
		"danger_signs": raw.get("danger_signs") or [],
		"diseases": [d.get("label") or d.get("key") for d in raw.get("mentioned_diseases") or []],
		"notes": raw.get("notes") or [],
	}
