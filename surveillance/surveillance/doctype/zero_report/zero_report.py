import frappe
from frappe import _
from frappe.model.document import Document


class ZeroReport(Document):
	def validate(self):
		# one zero report per worker per week (KRCS 14 Dec 2026)
		if frappe.db.exists("Zero Report", {"user": self.user, "week_start": self.week_start, "name": ["!=", self.name]}):
			frappe.throw(_("A zero report was already sent for this week."))
