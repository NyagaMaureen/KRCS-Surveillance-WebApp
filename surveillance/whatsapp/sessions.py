"""Conversation state per phone number: the WhatsApp Session DocType, with a copy in Redis (frappe.cache).

The database row is the record, so an unfinished report survives a restart of redis-cache (a server reboot)
as well as app restarts and deploys. Both are kept for the number of days in WhatsApp Settings (30 unless changed)
after the last message; retention.daily removes older rows.

Each save adds one to session.version. A save made from an older version than the one stored is refused
(StaleSession): a worker that kept a number past its inbox lock (jobs.LOCK_SECONDS) must not overwrite the answers
a newer worker saved meanwhile.

Before `bench migrate` has created the DocType, or if the database write fails, Redis alone is used, as before.
"""

import json
from datetime import timedelta

import frappe
from frappe.utils import cint, get_datetime, now_datetime

from surveillance.whatsapp import data
from surveillance.whatsapp.conversation import AttrDict, new_session

KEY = "whatsapp:session:{}"
DOCTYPE = "WhatsApp Session"
DEFAULT_DAYS = 30
DAY = 24 * 3600
SAVEPOINT = "whatsapp_session"


class StaleSession(Exception):
	"""Another worker saved a newer version of this session."""


def _days():
	return cint(data.settings().session_retention_days) or DEFAULT_DAYS


def _has_table():
	if not hasattr(frappe.local, "whatsapp_session_table"):
		frappe.local.whatsapp_session_table = frappe.db.table_exists(DOCTYPE)
	return frappe.local.whatsapp_session_table


def _from_db(phone):
	"""The stored session, or None: no row, expired, no table yet, or the read failed (Redis is tried then)."""
	try:
		if not _has_table():
			return None
		row = frappe.db.get_value(DOCTYPE, phone, ["session_json", "session_version", "modified"], as_dict=True)
	except Exception:
		frappe.log_error(title="WhatsApp session could not be read from the database")
		return None
	if not row or not row.session_json:
		return None
	if get_datetime(row.modified) < now_datetime() - timedelta(days=_days()):
		return None
	session = AttrDict.wrap(json.loads(row.session_json))
	session.version = cint(row.session_version)
	return session


def _from_cache(phone):
	# expires=True: read Redis every time. Otherwise a miss is kept in frappe.local.cache for the rest of the
	# job, and a job that answers several messages from one number would start a new session for each.
	raw = frappe.cache.get_value(KEY.format(phone), expires=True)
	return AttrDict.wrap(json.loads(raw)) if raw else None


def load(phone):
	"""The newer of the database row and the Redis copy (Redis is ahead only if a database write failed, and is all
	there is for sessions saved before this table existed); a new session if neither has one."""
	stored, cached = _from_db(phone), _from_cache(phone)
	if stored and cached:
		return cached if cint(cached.version) > cint(stored.version) else stored
	return stored or cached or new_session(phone)


def save(session):
	"""Raises StaleSession, leaving session.version unchanged, when a newer version is stored; nothing is saved then."""
	expected = cint(session.version)
	session.version = expected + 1
	body = json.dumps(session, default=str)
	try:
		_save_db(session, expected, body)
	except StaleSession:
		session.version = expected
		raise
	except Exception:
		# Back to before the session write only: a report this message saved must stay.
		frappe.db.rollback(save_point=SAVEPOINT)
		frappe.log_error(title="WhatsApp session could not be saved to the database")  # Redis still has it
	frappe.cache.set_value(KEY.format(session.phone), body, expires_in_sec=_days() * DAY)


def _save_db(session, expected, body):
	if not _has_table():
		return
	frappe.db.savepoint(SAVEPOINT)
	values = {
		"session_json": body,
		"session_version": session.version,
		"state": session.state,
		"mode": session.mode,
		"has_draft": 1 if session.draft else 0,
		"language": session.lang,
		"last_active": now_datetime(),
	}
	# FOR UPDATE: the row stays locked until the commit, so two workers can't both pass the check.
	current = frappe.db.get_value(DOCTYPE, session.phone, "session_version", for_update=True)
	if current is None:
		try:
			frappe.get_doc({"doctype": DOCTYPE, "phone": session.phone, **values}).insert(
				ignore_permissions=True
			)
		except frappe.DuplicateEntryError:
			raise StaleSession(session.phone) from None
	elif cint(current) > expected:
		# The caller commits what this message did (a report stays) and drops the session; that releases the lock.
		raise StaleSession(session.phone)
	else:
		frappe.db.set_value(DOCTYPE, session.phone, values)
	# Committed at once, with whatever this message saved before it (the report): the next message, maybe on
	# another worker, must find this version.
	frappe.db.commit()  # nosemgrep


def clear(phone):
	frappe.cache.delete_value(KEY.format(phone))
	if _has_table():
		frappe.db.delete(DOCTYPE, {"phone": phone})


def purge(days=None):
	"""Rows with no message for longer than the retention period (retention.daily). Returns how many."""
	if not _has_table():
		return 0
	cutoff = now_datetime() - timedelta(days=days or _days())
	names = frappe.get_all(DOCTYPE, filters={"modified": ["<", cutoff]}, pluck="name")
	for name in names:
		frappe.db.delete(DOCTYPE, {"name": name})
	return len(names)
