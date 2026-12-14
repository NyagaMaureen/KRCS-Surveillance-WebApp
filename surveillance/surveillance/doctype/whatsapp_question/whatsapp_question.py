import frappe
from frappe.model.document import Document


class WhatsAppQuestion(Document):
	def validate(self):
		from surveillance.whatsapp.conversation.questions import BUILT_IN, LOCKED

		self.key = (self.key or "").strip().lower().replace(" ", "_")
		self.built_in = 1 if self.key in BUILT_IN else 0
		if self.built_in and self.key in LOCKED and not (self.enabled and self.required):
			frappe.throw(f"{self.key} fills a field Case Report requires: it stays on and required.")
		if not self.built_in and not (self.question_en or "").strip():
			frappe.throw("An added question needs its English wording.")

	def on_update(self):
		from surveillance.whatsapp.data import clear_questions_cache

		clear_questions_cache()

	def on_trash(self):
		if self.built_in:
			frappe.throw("Built-in questions can be turned off, not deleted.")
		self.on_update()
