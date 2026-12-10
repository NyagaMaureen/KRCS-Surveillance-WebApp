"""Building blocks shared by every state: session, results (go/stay/quiet), choices, phones, dates, labels."""

import re
from datetime import date, datetime, timedelta, timezone

from surveillance.whatsapp import content as C
from surveillance.whatsapp.messages import LIMITS

MIN = 60


HOUR = 60 * MIN


EAT = timezone(timedelta(hours=3))  # Africa/Nairobi, no daylight saving


HUMANS = "Human Disease"


ANIMALS = "Animal Disease"
ALL_DISEASE = "All Disease"


COMMUNITY_SIGNAL = "Community Signal"


GROUPS = "*"  # s.symptom_group while the list of symptom groups is shown


# The files a report accepts (SRS R5), with the extension each is saved under.
MEDIA_TYPES = {
	"image/jpeg": "jpg",
	"image/png": "png",
	"image/webp": "webp",
	"audio/ogg": "ogg",
	"audio/mpeg": "mp3",
	"audio/mp4": "m4a",
	"audio/aac": "aac",
	"audio/amr": "amr",
	"video/mp4": "mp4",
	"video/3gpp": "3gp",
	"application/pdf": "pdf",
}


STATES = {}  # state id -> State, filled in by the package __init__


class AttrDict(dict):
	"""dict with attribute access (like frappe._dict); a missing attribute reads as None."""

	__getattr__ = dict.get

	def __setattr__(self, key, value):
		self[key] = value

	@classmethod
	def wrap(cls, value):
		if isinstance(value, dict):
			return cls({k: cls.wrap(v) for k, v in value.items()})
		if isinstance(value, list):
			return [cls.wrap(v) for v in value]
		return value


def new_session(phone):
	return AttrDict(
		phone=phone,
		profile_name=None,
		lang=None,
		mode=None,  # "staff" | "community", chosen on the welcome screen
		state="welcome",
		last_active=0,
		staff=None,
		greet=False,
		view=None,
		draft=None,
		editing=False,
		resume_state=None,
		paused_idle=False,
		logo_sent=False,
		page=0,
		shown=[],
		symptom_group=None,
		question=None,
		seed=None,  # a report typed outside the report flow: {text, extraction}
		privacy_version=None,  # the privacy notice this number agreed to
		held=None,  # the message waiting for that answer: {inp, state, last_active}
		staff_check=None,  # a draft kept while the staff account can't be confirmed: {user, state}
		nudged=False,  # the last message was "hi" or "menu" mid-report and got the reminder
		voice=None,  # voice notes being read in the background (voice.py)
		version=0,  # bumped on every save (sessions.py), so a stale worker can't overwrite newer answers
	)


def go(state, *say):
	return {"go": state, "say": list(say)}


def stay(*say):
	return {"say": list(say), "reprompt": True}


def quiet(*say):
	return {"say": list(say)}


def invalid(*say):
	"""A step's "please type a number" reply: the message is read as a whole first (understand.not_understood)."""
	return {"say": list(say), "invalid": True}


def run(s, res, ctx):
	out = list(res.get("say") or [])
	if res.get("go"):
		if res["go"] != s.state:
			s.page = 0
		s.state = res["go"]
		out += STATES[res["go"]].prompt(s, ctx)
	elif res.get("reprompt"):
		out += STATES[s.state].prompt(s, ctx)
	return out


def enter(s, state, ctx):
	return run(s, go(state), ctx)


def home(s):
	return "menu" if s.mode == "staff" else "welcome"


def pause(s, ctx, idle=False):
	s.resume_state = s.state
	s.paused_idle = idle
	return enter(s, "resume", ctx)


def t(s):
	return C.T.get(s.lang) or C.T["en"]


def L(s, field, value):
	return C.label(s.lang or "en", field, value)


def normalize(value):
	value = re.sub(r"[^\w' ]+|_", " ", str(value or "").lower())
	return re.sub(r"\s+", " ", value).strip()


def urgent(inp):
	"""Typed text that mentions an emergency anywhere, e.g. "I have an emergency"."""
	return inp["type"] == "text" and bool(set(normalize(inp.get("text")).split()) & C.KEYWORDS["emergency"])


YES_EMOJI = set("\U0001f44d\u2705\U0001f44c\u2714\u2611")  # thumbs up, check marks, OK hand
YES_WORDS = ("ok", "okay", "okey", "k", "sawa", "poa")
EMOJI_NOISE = re.compile(r"[\U0001f3fb-\U0001f3ff\ufe0e\ufe0f\u200d\s]")  # skin tones, variation selectors, joiners


def emoji_only(inp):
	"""A message of emoji (or a sticker) with no words or digits."""
	if inp["type"] == "unsupported":
		return inp.get("raw") == "sticker"
	if inp["type"] != "text":
		return False
	raw = (inp.get("text") or "").strip()
	return bool(raw) and not re.search(r"\w", raw) and any(ord(ch) > 0x2000 for ch in raw)


def _yes_emoji(raw):
	chars = EMOJI_NOISE.sub("", raw)
	return bool(chars) and all(ch in YES_EMOJI for ch in chars)


def resolve_choice(options, inp, shown=()):
	"""A tap matches by id; a typed number matches the rows last shown; typed text matches a title or alias.
	A thumbs-up or check mark, and "ok" or "sawa" when nothing else matches, count as yes where an option takes yes."""
	if not options:
		return None
	if inp["type"] == "reply":
		return next((o["id"] for o in options if o["id"] == inp.get("id")), None)
	if inp["type"] != "text":
		return None
	raw = (inp.get("text") or "").strip()
	if re.fullmatch(r"\d{1,2}", raw) and 1 <= int(raw) <= len(shown):
		oid = shown[int(raw) - 1]
		if any(o["id"] == oid for o in options):
			return oid
	n = normalize(raw) or ("yes" if _yes_emoji(raw) else "")
	if not n:
		return None

	def match(word):
		return next(
			(
				o["id"]
				for o in options
				if normalize(o["title"]) == word or normalize(o.get("full")) == word or word in (o.get("aliases") or [])
			),
			None,
		)

	return match(n) or (match("yes") if n in YES_WORDS else None)


def fit(o):
	"""Long titles are shortened and shown in full as the row description."""
	if len(o["title"]) <= LIMITS["row_title"]:
		return {
			"id": o["id"],
			"title": o["title"],
			**({"desc": o["desc"][: LIMITS["row_desc"]]} if o.get("desc") else {}),
		}
	short = o["title"][: LIMITS["row_title"] - 1].rstrip() + "…"
	return {"id": o["id"], "title": short, "desc": (o.get("desc") or o["title"])[: LIMITS["row_desc"]]}


def nav(s):
	return [{"id": "more", "title": t(s)["more"]}, {"id": "prev", "title": t(s)["prev"]}]


def paging(s, choice):
	if choice == "more":
		s.page += 1
	elif choice == "prev":
		s.page -= 1
	else:
		return None
	return stay()


def normalize_phone(raw, country_code="254"):
	"""WhatsApp sends "254712345678"; Frappe users may have 0712…, +254 712…, 254712… or 712…."""
	d = re.sub(r"\D", "", str(raw or ""))
	if d.startswith("00"):
		d = d[2:]
	if len(d) == 10 and d.startswith("0"):
		d = country_code + d[1:]
	if len(d) == 9 and d[0] in "71":
		d = country_code + d
	return d


def format_phone(p):
	m = re.fullmatch(r"254(\d{3})(\d{3})(\d{3})", str(p))
	return f"+254 {m.group(1)} {m.group(2)} {m.group(3)}" if m else f"+{p}"


def nairobi_date(ts):
	"""YYYY-MM-DD in Kenya for an epoch time."""
	return datetime.fromtimestamp(ts, EAT).date().isoformat()


def parse_date(value, now):
	m = re.fullmatch(r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})", str(value).strip())
	if not m:
		return None
	d, mo, y = (int(x) for x in m.groups())
	try:
		iso = date(y, mo, d).isoformat()
	except ValueError:
		return None
	if iso > nairobi_date(now) or iso < nairobi_date(now - 365 * 24 * HOUR):
		return None
	return iso


def show_date(iso):
	return "/".join(reversed(str(iso).split("-"))) if iso else "—"


def media_allowed(inp):
	"""WhatsApp voice notes arrive as "audio/ogg; codecs=opus"."""
	return (inp.get("mime_type") or "").split(";")[0].strip().lower() in MEDIA_TYPES


def to_media(inp):
	return AttrDict(
		{k: inp.get(k) for k in ("kind", "media_id", "mime_type", "filename", "caption", "voice")}
	)


class State:
	def options(self, s, ctx):
		return []

	def prompt(self, s, ctx):
		raise NotImplementedError

	def on(self, s, inp, choice, ctx):
		return None


def split_text(body, limit=LIMITS["text"]):
	parts = []
	rest = str(body)
	while len(rest) > limit:
		cut = max(rest.rfind("\n\n", 0, limit + 2), rest.rfind("\n", 0, limit + 1))
		at = cut if cut > limit / 2 else limit
		parts.append(rest[:at].rstrip())
		rest = rest[at:].lstrip()
	return [p for p in [*parts, rest] if p]


def _call(ctx, hook, **kwargs):
	fn = getattr(ctx, hook, None)
	if fn:
		fn(**kwargs)


def _unique(values):
	return list(dict.fromkeys(values))


def whole_number(value):
	v = re.sub(r"[, ]", "", str(value).strip())
	return int(v) if re.fullmatch(r"\d{1,6}", v) else None


def count_in(value):
	"""A count typed with other words or punctuation: "4!", "5 people", "watu 3". Only when the message holds one
	number; "2 or 3" and "10-15" are asked again. Number words count too ("five", "wanne", "kumi na mbili", 4f)."""
	v = whole_number(value)
	if v is not None:
		return v
	nums = re.findall(r"\d{1,3}(?:,\d{3})+(?!\d)|\d+", str(value or ""))
	if len(nums) == 1:
		return whole_number(nums[0])
	if nums:
		return None
	from surveillance.whatsapp.extract import count_words

	return count_words(value)


def attached_count(s):
	return len(s.draft.media) + len(s.draft.notes)


def media_ack(s, inp):
	media = t(s)["media"]
	return t(s)["mediaAdded"](media.get(inp.get("kind")) or media["document"], attached_count(s))


def ref_from(inp):
	m = (
		re.fullmatch(r"rpt[\s-]?(\d+)", (inp.get("text") or "").strip(), re.I)
		if inp["type"] == "text"
		else None
	)
	return f"RPT-{m.group(1).zfill(3)}" if m else None


def symptom_labels(ids, symptoms):
	labels = {x["name"]: x["label"] for x in symptoms}
	return ", ".join(labels.get(i, i) for i in ids)


def region_label(name, ctx):
	if not name:
		return "—"
	return next((r["label"] for r in ctx.data.catalog()["regions"] if r["name"] == name), name)


def sub_county_label(region, name, ctx):
	if not name:
		return "—"
	return next((x["label"] for x in ctx.data.sub_counties(region) if x["name"] == name), name)
