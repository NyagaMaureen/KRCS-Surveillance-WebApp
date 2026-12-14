from frappe.model.document import Document


class WhatsAppMessage(Document):
	def on_update(self):
		from surveillance.whatsapp.data import clear_messages_cache

		clear_messages_cache()

	def on_trash(self):
		self.on_update()
