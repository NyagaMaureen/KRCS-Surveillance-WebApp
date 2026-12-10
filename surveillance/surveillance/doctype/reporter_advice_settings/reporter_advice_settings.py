import frappe
from frappe import _
from frappe.model.document import Document

MAX_READ_SECONDS = 600


class ReporterAdviceSettings(Document):
	def validate(self):
		# read_seconds: how long the mobile app's next-steps screen stays locked after a report (0 = no wait)
		if self.read_seconds is not None and not 0 <= int(self.read_seconds) <= MAX_READ_SECONDS:
			frappe.throw(_("Enter a number of seconds from 0 to {0}.").format(MAX_READ_SECONDS))
