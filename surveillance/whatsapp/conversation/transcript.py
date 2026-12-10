"""6j: the conversation that produced a report, kept with the draft and attached to the report as a text file
(jobs.transcript_text redacts it and names a community member by pseudonym). [time, "in" | "out", words]."""


def _words_in(inp):
	kind = inp.get("type")
	if kind == "text":
		return inp.get("text") or ""
	if kind == "reply":
		return f"[tapped] {inp.get('title') or inp.get('id') or ''}".strip()
	if kind == "location":
		return f"[location] {inp.get('lat')}, {inp.get('lng')} {inp.get('name') or ''}".strip()
	if kind == "media":
		caption = inp.get("caption")
		return f"[{inp.get('kind') or 'file'}]" + (f" {caption}" if caption else "")
	return f"[{kind}]"


def _words_out(msg):
	body = msg.get("body") or ""
	if msg.get("header"):
		body = f"{msg['header']}\n{body}"
	if msg.get("buttons"):
		body += "\n" + " | ".join(b["title"] for b in msg["buttons"])
	if msg.get("kind") == "image":
		return "[image]"
	if msg.get("kind") == "template":
		return f"[template {msg.get('name')}]"
	return body


def heard(s, inp, ctx):
	if inp.get("type") in ("reaction", "transcript", "voice_tick", "voice_abandon"):
		return
	s.draft.transcript = [*(s.draft.transcript or []), [ctx.now(), "in", _words_in(inp)]]


def said(s, out, ctx):
	rows = [[ctx.now(), "out", w] for w in (_words_out(m) for m in out) if w]
	s.draft.transcript = [*(s.draft.transcript or []), *rows]


def finish(draft, out, ctx):
	"""The whole conversation at the moment the report is saved, with the bot's last reply."""
	return [*(draft.transcript or []), *([ctx.now(), "out", w] for w in (_words_out(m) for m in out) if w)]
