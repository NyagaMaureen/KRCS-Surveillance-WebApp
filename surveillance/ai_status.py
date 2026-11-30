"""The AI parts of the system and whether each is in use (KRCS 30 Nov 2026), shown on the AI Risk Engine page in place
of the "AI Capabilities" toggles that were never saved. Read only: whether a part is connected is site config on the
server. How well each part does is on AI Performance; whether it is working right now is in Integration Health."""
import frappe
from frappe.utils import cint

from surveillance.capabilities import require_capability


def _last(sql):
	try:
		v = frappe.db.sql(sql)[0][0]
		return str(v) if v else None
	except Exception:
		return None


@frappe.whitelist()
def get_ai_parts():
	require_capability("settings_ai_config")
	conf = frappe.conf
	classifier = bool(conf.get("ai_classifier_url") and conf.get("ai_classifier_token"))
	speech = bool(conf.get("stt_url"))
	assistant = bool(conf.get("qdrant_url"))
	dq = cint(conf.get("dq_use_model", 1))
	rows = [
		("Disease suggestions", "Suggests the likely diseases for each signal, for the officer in AI triage",
			"In use" if classifier else "Not connected",
			_last("select max(predicted_on) from `tabAI Prediction`") if classifier else None),
		("Risk score", "Scores each signal from 0 to 100 using the weights on this page", "In use",
			_last("select max(modified) from `tabSurveillance Event` where risk_score is not null")),
		("Epi Trends alerts", "Raises an alert when cases rise above the usual level for a disease and place", "In use",
			_last("select max(creation) from `tabRisk Alert`")),
		("Speech to text", "Writes out voice notes and picks out symptoms, age and place from them",
			"In use" if speech else "Not connected",
			_last("select max(transcribed_on) from `tabCase Report Attachment`") if speech else None),
		("KRCS Data Assistant", "Answers questions from the Knowledge Base and the surveillance data",
			"In use" if assistant else "Not connected",
			_last("select max(creation) from `tabChatbot Query Log`") if assistant else None),
		("Reading data questions", "Helps the Data Assistant understand a question about the surveillance data",
			"In use" if dq else "Switched off (simple word rules are used)", None),
		("Image classification", "Would look at photos sent with reports", "Not in use yet", None),
	]
	return [{"part": p, "what": w, "status": s, "last": l} for p, w, s, l in rows]
