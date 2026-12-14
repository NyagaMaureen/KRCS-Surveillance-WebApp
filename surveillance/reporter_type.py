"""Who sent a report: a community member or a health worker (KRCS, 14 Dec 2026).

On WhatsApp, a number that is not a registered staff number can still report. Those reports are saved under the one
Community Reporter Account set in WhatsApp Settings (reported_by), and the reporter's own number and name are kept on
the report. So a report is "from a community member" when it was sent by that account. Staff (CHPs, CHAs, officers)
always report as themselves.
"""
import frappe


def community_account():
	"""The Community Reporter Account from WhatsApp Settings, or None."""
	try:
		return frappe.db.get_single_value("WhatsApp Settings", "community_user") or None
	except Exception:
		return None


def reporter_type(reported_by, account=None):
	account = account or community_account()
	return "Community member" if account and reported_by == account else "Health worker"
