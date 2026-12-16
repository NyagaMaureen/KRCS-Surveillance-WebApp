import frappe
from frappe import _
from frappe.model.document import Document


class ContextHoliday(Document):
	def validate(self):
		if self.to_date and self.to_date < self.from_date:
			frappe.throw(_("The end date cannot be before the start date."))
