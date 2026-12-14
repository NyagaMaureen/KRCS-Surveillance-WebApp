from frappe.model.document import Document
from frappe.utils import now_datetime


class WhatsAppStaffSession(Document):
	def validate(self):
		if self.status == "Ended" and not self.ended_on:
			self.ended_on = now_datetime()
			self.end_reason = self.end_reason or "Ended by the desk"
