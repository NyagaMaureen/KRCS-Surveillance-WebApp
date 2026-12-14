import frappe
from frappe.model.document import Document


class WhatsAppBlockedNumber(Document):
	def validate(self):
		self.number = (self.number or "").strip()
		if not self.number:
			frappe.throw("Enter a WhatsApp number or ID.")

	def on_update(self):
		from surveillance.whatsapp.abuse import clear_blocked_cache

		clear_blocked_cache()

	def on_trash(self):
		self.on_update()
