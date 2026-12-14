"""Files sent with a report belong to that report (KRCS mobile, 14 Dec 2026).

The mobile app uploads a photo, voice note or video with upload_file (private) before the report exists, so the
File is not attached to anything and only the person who uploaded it (and System Managers) can open it. Once the
report is saved, each file named on it is attached to it, as the WhatsApp bot does, so the officers who may see
the report can open its files.
"""
import frappe


def attach(doctype, name, urls, user=None):
	"""Attach the private Files at these URLs to doctype/name. Only a File that is not attached yet and was
	uploaded by `user` (default: the signed-in user) is touched, so a report cannot take another person's file."""
	user = user or frappe.session.user
	attached = 0
	for url in {u for u in urls if u and str(u).startswith("/private/files/")}:
		row = frappe.db.get_value("File", {"file_url": url}, ["name", "owner", "attached_to_doctype", "attached_to_name"], as_dict=True)
		if not row or row.attached_to_doctype or row.attached_to_name:
			continue
		if row.owner != user and "System Manager" not in frappe.get_roles(user):
			continue
		frappe.db.set_value("File", row.name, {"attached_to_doctype": doctype, "attached_to_name": name},
			update_modified=False)
		attached += 1
	return attached


def attach_report_files(report, user=None):
	"""All files named on a Case Report's attachment rows."""
	urls = frappe.get_all("Case Report Attachment", filters={"parent": report, "parenttype": "Case Report", "file": ["is", "set"]},
		pluck="file", limit_page_length=0)
	return attach("Case Report", report, urls, user)


def on_case_report(doc, method=None):
	"""Case Report on_update hook. The files are the saver's own, or the reporter's when an officer saves."""
	urls = [r.get("file") for r in doc.get("attachments") or [] if r.get("file")]
	if not urls:
		return
	for user in {frappe.session.user, doc.get("reported_by"), doc.get("owner")}:
		if user:
			attach("Case Report", doc.name, urls, user)
