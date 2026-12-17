"""Triage and general answers inside knowledge_base.ask (surveillance.kb_general; the chatbot service's
docs/frappe_interface.md section 3c). The chatbot service is replaced by a fake; it has its own tests in that repo."""
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from surveillance import kb_general
from surveillance import knowledge_base as kb
from surveillance.tests import kb_helpers as h

CHP = "kbt-gen-chp@example.com"
SERVICE = "kbt-gen-service@example.com"
PUBLIC = "whatsapp:+254799000333"
TOPIC = "malaria fever testing rdt artemether"
MAL = f"# Malaria\n{TOPIC} Test every fever case with an RDT within 24 hours. Refer severe cases."
GENERAL_Q = "why should children wash hands with soap"
LABEL = "General information, not official KRCS guidance."


class FakeService:
	"""Stands in for the chatbot service's /triage and /general-answer."""

	def __init__(self, decision="answer", kind="", general_ok=True, search_query=None, down=False):
		self.decision, self.kind, self.general_ok, self.search_query, self.down = decision, kind, general_ok, search_query, down
		self.calls = []

	def __call__(self, path, body, timeout):
		self.calls.append((path, body))
		if self.down:
			raise ConnectionError("chatbot service down")
		if path == "/triage":
			return {"decision": self.decision, "kind": self.kind, "topic": "hygiene", "language": "en",
				"search_query": self.search_query or body["text"], "search_terms": "", "reasons": ["test"],
				"source": "rules+model", "model": "fake", "latency_ms": 5}
		if not self.general_ok:
			return {"ok": False, "text": "", "reason": "check_failed", "flags": ["dose"], "language": "en"}
		return {"ok": True, "text": f"Washing hands with soap removes germs.\n\n{LABEL}", "reason": "", "flags": [],
			"model": "fake", "latency_ms": 7, "language": "en"}

	def paths(self):
		return [p for p, _ in self.calls]


class TestKBGeneral(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		h.ensure_role("CHP", ["use_knowledge_base"])
		h.ensure_role("KBT Service", ["use_knowledge_base", "kb_service"])
		h.user(CHP, "CHP")
		h.user(SERVICE, "KBT Service")
		cls.sandbox = h.kb_sandbox(kb_escalation_contact="the Dadaab duty officer", kb_public_enabled=1,
			kb_trusted_lookup=0, kb_generation_enabled=0, kb_general_url="http://chatbot.test",
			kb_general_staff_only=0)
		cls.sandbox.__enter__()
		cls.mal = h.add_document("Malaria guide", MAL, applied_to="All roles", audience_class="Public")

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		cls.sandbox.__exit__(None, None, None)
		super().tearDownClass()

	def setUp(self):
		frappe.conf["kb_general_enabled"] = 1
		frappe.conf["kb_general_staff_only"] = 0

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.conf["kb_general_enabled"] = 0

	def _ask(self, service, user=CHP, query=GENERAL_Q, **kw):
		h.as_user(user)
		try:
			with patch.object(kb_general, "_post", service), patch("frappe.enqueue") as enqueue:
				return kb.ask(query, **kw), enqueue
		finally:
			frappe.set_user("Administrator")

	def _log(self, r):
		return frappe.get_doc("Chatbot Query Log", r["log_id"])

	# ---- urgent ----
	def test_urgent_gets_the_fixed_reply_is_escalated_and_skips_the_search(self):
		svc = FakeService(decision="urgent", kind="danger_sign")
		with patch.object(kb, "_retrieve", side_effect=AssertionError("searched")):
			r, enqueue = self._ask(svc, query="my child is convulsing and not breathing well")
		self.assertEqual(r["mode"], "urgent")
		self.assertTrue(r["escalated"])
		self.assertIn("999", r["answer"])
		self.assertIn(kb_general.PASSED_ON["English"], r["answer"])
		self.assertEqual(svc.paths(), ["/triage"])
		self.assertEqual(enqueue.call_args.args[0], "surveillance.whatsapp.jobs.send_escalation")
		self.assertEqual(enqueue.call_args.kwargs["reason"], "urgent:danger_sign")
		row = self._log(r)
		self.assertEqual((row.answer_mode, row.outcome, row.escalated_to_human), ("urgent", "Escalated", 1))
		self.assertIn('"decision": "urgent"', row.trace)

	def test_urgent_on_whatsapp_is_alerted_by_the_whatsapp_module_not_twice(self):
		r, enqueue = self._ask(FakeService(decision="urgent", kind="self_harm"), query="i want to end my life",
			channel="WhatsApp")
		self.assertEqual(r["mode"], "urgent")
		self.assertEqual(r["answer"].split("\n\n")[0], kb_general.URGENT["self_harm"]["English"])
		enqueue.assert_not_called()

	def test_an_unknown_urgent_kind_falls_back_to_the_danger_sign_reply(self):
		r, _ = self._ask(FakeService(decision="urgent", kind="other"), query="emergency")
		self.assertTrue(r["answer"].startswith(kb_general.URGENT["danger_sign"]["English"]))

	# ---- general answers ----
	def test_staff_get_a_labelled_general_answer_when_the_documents_do_not_answer(self):
		svc = FakeService()
		r, _ = self._ask(svc)
		self.assertEqual(r["mode"], "general")
		self.assertFalse(r["escalated"])
		self.assertTrue(r["answer"].endswith(LABEL))
		self.assertEqual(r["sources"], [])
		self.assertEqual(svc.paths(), ["/triage", "/general-answer"])
		row = self._log(r)
		self.assertEqual((row.answer_mode, row.outcome, row.escalated_to_human), ("general", "General", 0))
		self.assertIn(f'"model": "{kb_general.MODEL_LABEL}"', row.trace)
		self.assertNotIn('"fake"', row.trace)

	def test_the_public_get_general_answers_too(self):
		r, _ = self._ask(FakeService(), user=SERVICE, on_behalf_of=PUBLIC)
		self.assertEqual(r["mode"], "general")

	def test_the_staff_only_switch_keeps_general_answers_from_the_public(self):
		frappe.conf["kb_general_staff_only"] = 1
		svc = FakeService()
		r, _ = self._ask(svc, user=SERVICE, on_behalf_of=PUBLIC)
		self.assertEqual(r["mode"], "not_found")
		self.assertTrue(r["escalated"])
		self.assertNotIn("/general-answer", svc.paths())
		r, _ = self._ask(FakeService())
		self.assertEqual(r["mode"], "general")

	def test_approved_documents_still_come_first(self):
		svc = FakeService()
		r, _ = self._ask(svc, query=TOPIC)
		self.assertIn(r["mode"], ("verbatim", "summary"))
		self.assertNotIn("/general-answer", svc.paths())

	def test_refer_gets_no_general_answer_and_goes_to_a_person(self):
		svc = FakeService(decision="refer")
		r, _ = self._ask(svc)
		self.assertEqual(r["mode"], "not_found")
		self.assertTrue(r["escalated"])
		self.assertEqual(svc.paths(), ["/triage"])

	def test_a_refused_general_answer_goes_to_a_person_and_the_reason_is_logged(self):
		r, _ = self._ask(FakeService(general_ok=False))
		self.assertEqual(r["mode"], "not_found")
		self.assertTrue(r["escalated"])
		self.assertIn('"reason": "check_failed"', self._log(r).trace)

	def test_the_documents_are_searched_with_the_triage_search_query(self):
		seen = []
		real = kb._retrieve

		def spy(query, *a, **kw):
			seen.append(query)
			return real(query, *a, **kw)

		with patch.object(kb, "_retrieve", spy):
			self._ask(FakeService(search_query=TOPIC), query="pls tell me abt malaria testing??")
		self.assertEqual(seen, [TOPIC])

	# ---- the service down or off ----
	def test_triage_down_searches_the_question_as_typed_and_gives_no_general_answer(self):
		svc = FakeService(down=True)
		r, _ = self._ask(svc)
		self.assertEqual(r["mode"], "not_found")
		self.assertEqual(svc.paths(), ["/triage"])
		r, _ = self._ask(FakeService(down=True), query=TOPIC)
		self.assertIn(r["mode"], ("verbatim", "summary"))

	def test_switched_off_nothing_is_called(self):
		frappe.conf["kb_general_enabled"] = 0
		svc = FakeService(decision="urgent", kind="danger_sign")
		r, _ = self._ask(svc, query="emergency")
		self.assertEqual(svc.calls, [])
		self.assertNotEqual(r["mode"], "urgent")


class TestKBGeneralHelpers(FrappeTestCase):
	def test_language_comes_from_the_question_then_the_asker(self):
		self.assertEqual(kb_general.language_code({"language": "sw"}, "English"), "sw")
		self.assertEqual(kb_general.language_code({"language": "so"}, "Kiswahili"), "sw")
		self.assertEqual(kb_general.language_code(None, "English"), "en")

	def test_urgent_replies_exist_for_every_kind_and_language(self):
		for kind in kb_general.URGENT_KINDS:
			for lang in ("English", "Kiswahili"):
				self.assertIn("999", kb_general.urgent_reply(kind, lang, False))
				self.assertIn(kb_general.PASSED_ON[lang], kb_general.urgent_reply(kind, lang, True))

	def test_the_log_names_no_model(self):
		tri = {"decision": "answer", "model": "some-model-id", "latency_ms": 5}
		self.assertEqual(kb_general.trace(tri)["model"], kb_general.MODEL_LABEL)
		g = {"ok": True, "text": "t", "model": "some-model-id", "flags": []}
		self.assertEqual(kb_general.general_trace(g), {"ok": True, "model": kb_general.MODEL_LABEL})
		self.assertNotIn("model", kb_general.trace({"decision": "answer"}))

	def test_a_503_from_general_answer_is_not_ok(self):
		with patch.object(kb_general, "_post", return_value=None):
			self.assertFalse(kb_general.general_answer("q", "en")["ok"])
