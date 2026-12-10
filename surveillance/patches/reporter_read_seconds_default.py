"""Reporter Advice Settings gained "Seconds before reporters can confirm" (read_seconds). An Int added to a Single
DocType reads as 0 until it is saved, which would turn the mobile app's 60 s reading wait off; start it at 60, once.
Safe to run again: a saved value is left alone."""

import frappe

DOCTYPE = "Reporter Advice Settings"


def execute():
	if not frappe.db.exists("DocType", DOCTYPE):
		return
	saved = frappe.db.sql(
		"select 1 from tabSingles where doctype = %s and field = %s", (DOCTYPE, "read_seconds")
	)
	if not saved:
		frappe.db.set_single_value(DOCTYPE, "read_seconds", 60)
