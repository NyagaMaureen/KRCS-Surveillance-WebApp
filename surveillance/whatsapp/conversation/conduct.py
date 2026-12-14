"""Step 5 on the conversation side. Nothing is refused automatically (decided 10 Dec): this is a surveillance system,
so the next message may be the emergency. The desk is told, and decides.

5e  Near-identical community reports from different senders within a day, and senders the desk marked as having
    sent false reports twice or more, go to the Review Queue with a note. The report is still taken.
5f  Abusive language with nothing else in it gets a calm reply and the same question again. It is logged by
    pseudonym (on_abuse); from the third time the desk gets a heads-up suggesting a block (5b). A message that also
    describes illness, deaths or an emergency is handled as usual: anger is common when someone is sick.
"""

import hashlib
import re

from surveillance.whatsapp import content as C
from surveillance.whatsapp.conversation.core import _call, normalize, sender_ref, t, urgent
from surveillance.whatsapp.messages import text

# Insults only. Words people use to describe illness ("shit", "mavi", "kinyesi" for stool) are left out on purpose.
ABUSIVE = {
	"fuck", "fucking", "fucker", "motherfucker", "bitch", "bastard", "asshole", "idiot", "idiots", "stupid", "moron",
	"dickhead", "wanker", "cunt",
	"mjinga", "wajinga", "mpumbavu", "wapumbavu", "fala", "mafala", "malaya", "msenge", "kumamako",
	"shenzi", "mshenzi", "washenzi",
}
REPEAT = 3  # incidents before the desk is told
SIMILAR_MIN = 25  # characters of normalised text: shorter descriptions ("fever") match too much to mean anything


def _words(value):
	return set(normalize(value).split())


def _describes_illness(value):
	words = normalize(value)
	plain = _words(value)
	if plain & {"died", "dead", "death", "wamekufa", "amekufa", "kufa", "sick", "mgonjwa", "wagonjwa", "ill"}:
		return True
	for sid, aliases in C.SYMPTOM_WORDS.items():
		if any(re.search(rf"\b{re.escape(w)}\b", words) for w in (sid, *aliases)):
			return True
	return False


def abusive(inp):
	if inp["type"] != "text":
		return False
	value = inp.get("text") or ""
	return bool(_words(value) & ABUSIVE) and not urgent(inp) and not _describes_illness(value)


def respond(s, inp, ctx, state):
	s.abuse_count = (s.abuse_count or 0) + 1
	_call(ctx, "on_abuse", session=s, ref=sender_ref(s, ctx), count=s.abuse_count, heads_up=s.abuse_count >= REPEAT)
	return [text(t(s)["abusive"]), *state.prompt(s, ctx)[-1:]]


def fingerprint(value):
	"""5e: the same text, give or take case, punctuation, spacing and numbers."""
	plain = re.sub(r"\d+", "", normalize(value))
	plain = re.sub(r"\s+", " ", plain).strip()
	return hashlib.sha1(plain.encode()).hexdigest() if len(plain) >= SIMILAR_MIN else None


def screen(s, ctx):
	"""5e, before a community report is saved: notes for the desk, and whether it goes to the Review Queue."""
	d = s.draft
	if s.mode == "staff" or s.staff:
		return False
	ref = sender_ref(s, ctx)
	notes, review = [], False
	trust = getattr(ctx.data, "reporter_trust", None)
	if trust:
		try:
			row = trust(ref) or {}
		except Exception:
			row = {}
		if row.get("manual_review"):
			review = True
			notes.append(f"Manual review: the desk marked {row.get('false_reports') or 0} earlier report(s) from this sender as false.")
	similar = getattr(ctx.data, "similar_reports", None)
	key = fingerprint(d.description) if d.description else None
	if similar and key:
		try:
			others = similar(key, ref) or []
		except Exception:
			others = []
		if others:
			review = True
			notes.append(
				"Near-identical to " + ", ".join(others[:5]) + " from other senders in the last 24 hours (possible spam)."
			)
	d.trust_note = " ".join(notes) or None
	d.similar_key = key
	return review


def remember(s, draft, report, ctx):
	"""After saving: this report's fingerprint, for the next ones (5e)."""
	keep = getattr(ctx.data, "remember_report", None)
	if keep and draft.similar_key:
		try:
			keep(draft.similar_key, sender_ref(s, ctx), report["name"])
		except Exception:
			pass
