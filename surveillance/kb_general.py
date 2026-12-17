"""Question triage and general answers for the Knowledge Base, through the chatbot service (its
docs/frappe_interface.md section 3c; the rules for general answers are in its docs/general_answers.md, pending
KRCS sign-off).

knowledge_base.ask() uses this for every channel (web, mobile, WhatsApp):
    1. triage()          the chatbot service's POST /triage: urgent | refer | answer, the language, and a cleaner
                         text to search with. Urgent stops here: a fixed reply (URGENT, below) and the desk is told.
    2. documents         searched with the triage's search_query (knowledge_base.ask, as before)
    3. trusted websites  as before (kb_trusted)
    4. general_answer()  POST /general-answer, only when nothing above answered and triage said "answer". A short,
                         labelled answer on a general topic (prevention, what a disease is, when to seek care, ...);
                         the service refuses doses, medicines, diagnosis and promises, and adds the label itself.
    5. escalate          as before
A "refer" decision does not stop steps 2-3: approved documents may still answer; it only skips step 4.

Nothing here raises. Triage that fails or times out: the documents are searched with the question as typed and no
general answer is given. A general answer that fails: the question goes to a person, as before.
What is sent to the service: the question text (already redacted on WhatsApp) and the asker's role names; never
their name, number or login.

Site config (bench --site <site> set-config <key> <value>):
    kb_general_enabled     default 1 (0 switches triage and general answers off; ask() then works as before)
    kb_general_url         default: the Chatbot URL in WhatsApp Settings
    kb_general_token       default: the Chatbot token in WhatsApp Settings (the service's KRCS_SERVICE_TOKEN)
    kb_general_staff_only  default 0. 1 = general answers for staff only (the policy's first two weeks); urgent
                           replies stay on for everyone
    kb_triage_timeout      default 5 (seconds)
    kb_general_timeout     default 8 (seconds)
"""
import frappe
from frappe.utils import cint

LANG_CODE = {"English": "en", "Kiswahili": "sw"}
URGENT_KINDS = ("danger_sign", "self_harm", "violence")

# The one place these texts live. Pending KRCS approval.
# Shown as they are on every channel (WhatsApp turns **bold** into *bold*).
URGENT = {
	"danger_sign": {
		"English": "**This may be serious.** If anyone is very sick, unconscious, bleeding or struggling to breathe, take "
			"them to the nearest health facility now or call **999** / **112**. KRCS toll-free: **1199** (free, 24 hours).",
		"Kiswahili": "**Hali hii inaweza kuwa hatari.** Kama kuna mtu aliye mgonjwa sana, aliyepoteza fahamu, anayetokwa "
			"na damu au anayepumua kwa shida, mpeleke kituo cha afya kilicho karibu sasa hivi au piga **999** / **112**. "
			"Nambari ya bure ya KRCS: **1199** (bure, saa 24).",
	},
	"self_harm": {
		"English": "**You are not alone.** If you or someone else may be in danger, call **999** or **112** now. You can "
			"also talk to someone at the KRCS toll-free line **1199** (free, 24 hours).",
		"Kiswahili": "**Hauko peke yako.** Kama wewe au mtu mwingine yuko hatarini, piga **999** au **112** sasa. Unaweza "
			"pia kuzungumza na mtu kupitia nambari ya bure ya KRCS **1199** (bure, saa 24).",
	},
	"violence": {
		"English": "**If anyone is in danger right now, call 999 or 112.** For help and support, call the KRCS toll-free "
			"line **1199** (free, 24 hours).",
		"Kiswahili": "**Kama kuna mtu aliye hatarini sasa hivi, piga 999 au 112.** Kwa msaada, piga nambari ya bure ya "
			"KRCS **1199** (bure, saa 24).",
	},
}
PASSED_ON = {
	"English": "Your message has also been passed to the KRCS team.",
	"Kiswahili": "Ujumbe wako pia umetumwa kwa timu ya KRCS.",
}


def _conf(key, default=None):
	value = frappe.conf.get(key)
	return default if value is None or value == "" else value


def _wa_settings():
	try:
		from surveillance.whatsapp import data
		return data.settings()
	except Exception:
		return None


def _url():
	url = _conf("kb_general_url")
	if not url:
		st = _wa_settings()
		url = st.chatbot_url if st else None
	return (url or "").rstrip("/") or None


def _token():
	token = _conf("kb_general_token")
	if token:
		return token
	st = _wa_settings()
	try:
		return st.get_password("chatbot_token", raise_exception=False) if st else None
	except Exception:
		return None


def enabled():
	return cint(_conf("kb_general_enabled", 1)) == 1 and bool(_url())


def general_allowed(ctx):
	"""Everyone, unless the staff-only switch is on (the policy's first two weeks)."""
	return not (cint(_conf("kb_general_staff_only", 0)) and ctx.get("public_only"))


def _post(path, body, timeout):
	import requests
	token = _token()
	headers = {"Accept": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})}
	r = requests.post(_url() + path, json=body, headers=headers, timeout=timeout)
	if r.status_code == 503:
		return None   # /general-answer with no model configured
	r.raise_for_status()
	return r.json()


def triage(query, roles, request_id=None):
	"""The service's /triage reply, or None when it is off, unreachable or answers something unexpected.
	roles: the asker's role names; [] for a community member."""
	if not enabled():
		return None
	try:
		out = _post("/triage", {"text": query[:4000], "roles": list(roles or []), "request_id": request_id},
			float(_conf("kb_triage_timeout", 5)))
	except Exception as e:
		frappe.log_error(title="Knowledge Base: triage unavailable", message=f"{type(e).__name__}"[:300])
		return None
	if not isinstance(out, dict) or out.get("decision") not in ("urgent", "refer", "answer"):
		return None
	if out["decision"] == "urgent" and out.get("kind") not in URGENT_KINDS:
		out["kind"] = "danger_sign"
	return out


def general_answer(query, language, request_id=None):
	"""The service's /general-answer reply ({ok, text, reason, flags, model, ...}), or {"ok": False, "reason": ...}.
	language: "en" or "sw"."""
	try:
		out = _post("/general-answer", {"text": query[:4000], "language": language, "request_id": request_id},
			float(_conf("kb_general_timeout", 8)))
	except Exception as e:
		return {"ok": False, "reason": f"unavailable:{type(e).__name__}"}
	if not isinstance(out, dict):
		return {"ok": False, "reason": "no_model"}
	if not out.get("ok") or not (out.get("text") or "").strip():
		return {**out, "ok": False, "reason": out.get("reason") or "empty"}
	return out


def language_code(tri, language):
	"""The language to answer in: the one the question was written in, else the one the asker chose."""
	code = (tri or {}).get("language")
	return code if code in ("en", "sw") else LANG_CODE.get(language, "en")


def urgent_reply(kind, language, passed_on):
	text = URGENT.get(kind, URGENT["danger_sign"]).get(language) or URGENT["danger_sign"]["English"]
	return f"{text}\n\n{PASSED_ON[language]}" if passed_on and language in PASSED_ON else text


# The Chatbot Query Log records that a model was used, not which one: the service's model id is replaced by this.
MODEL_LABEL = "general model"


def _logged(reply, keys):
	out = {k: reply.get(k) for k in keys if reply.get(k) not in (None, "", [])}
	if "model" in out:
		out["model"] = MODEL_LABEL
	return out


def trace(tri):
	"""What the Chatbot Query Log keeps of the triage (no question text: that is in query_text)."""
	return _logged(tri, ("decision", "kind", "topic", "language", "search_query", "reasons", "source", "model",
		"latency_ms"))


def general_trace(g):
	"""What the Chatbot Query Log keeps of a general answer's call (the answer itself is in the answer field)."""
	return _logged(g, ("ok", "reason", "flags", "model", "latency_ms", "language"))


def alert_desk(query, kind, channel, user=None):
	"""Tell the WhatsApp escalation desk about an urgent question asked on the web or the mobile app. WhatsApp
	questions are passed on by the WhatsApp module itself (it knows the number), so it is one alert per question."""
	if channel == "WhatsApp":
		return
	try:
		who = (frappe.db.get_value("User", user, "full_name") or user) if user and user != "Guest" else "Community member"
		frappe.enqueue("surveillance.whatsapp.jobs.send_escalation", queue="short", question=query,
			who=f"{who} ({channel})", phone="", region=None, reason=f"urgent:{kind}")
	except Exception:
		frappe.log_error(title="Knowledge Base: urgent question alert failed")
