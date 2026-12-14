"""Signing in and passwords for the KRCS app (KRCS 18 Nov 2026).

- Forgot password: the login page asks for the email; a KRCS email with a link to the app's own "Choose a new
  password" page is sent (never says whether the email has an account).
- An admin (Manage users) can send the same email to a user from User Management.
- The new password is saved with Frappe's update_password, so the Security Settings apply: password rules and
  minimum strength, sign out other sessions after a reset, and the link lasting as long as System Settings says.
"""
import re
from urllib.parse import parse_qs, urlparse

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils import cint, escape_html

STRENGTH = {2: "Medium", 3: "Strong", 4: "Very strong"}


def _app_url():
	return (frappe.conf.get("frontend_url") or (frappe.utils.get_url() + "/surveillance")).rstrip("/")


def _link_valid_for():
	secs = cint(frappe.db.get_single_value("System Settings", "reset_password_link_expiry_duration"))
	if not secs:
		return "It can be used once."
	if secs % 86400 == 0:
		n = secs // 86400
		return f"It works for {n} day{'s' if n != 1 else ''} and can be used once."
	if secs % 3600 == 0:
		n = secs // 3600
		return f"It works for {n} hour{'s' if n != 1 else ''} and can be used once."
	n = max(1, secs // 60)
	return f"It works for {n} minute{'s' if n != 1 else ''} and can be used once."


def _send_reset(user, asked_by=None):
	"""Make a reset key and email the link to the app's own page. Raises on mail errors."""
	doc = frappe.get_doc("User", user)
	doc.validate_reset_password()
	frappe_link = doc._reset_password(send_email=False)   # saves a new one-time key on the user
	key = (parse_qs(urlparse(frappe_link).query).get("key") or [""])[0]
	link = f"{_app_url()}/reset-password?key={key}"
	who = escape_html(doc.first_name or doc.full_name or "")
	intro = (f"{escape_html(asked_by)} has asked for a new password to be set on your KRCS surveillance account "
		f"({escape_html(doc.email)})." if asked_by else
		f"We received a request to reset the password for your KRCS surveillance account ({escape_html(doc.email)}).")
	html = (
		f'<p style="font-size:15px">Hello{" " + who if who else ""},</p>'
		f'<p style="font-size:14px">{intro}</p>'
		f'<p style="margin:20px 0"><a href="{link}" style="background:#dc2626;color:#fff;padding:10px 16px;'
		f'border-radius:8px;text-decoration:none;font-weight:600">Reset password</a></p>'
		f'<p style="font-size:14px">{_link_valid_for()} If you did not ask for this, ignore this email: your password '
		f'stays the same.</p>'
		f'<p style="font-size:12px;color:#6b7280;margin-top:16px">Sent by the KRCS AI-enabled surveillance system.</p>'
	)
	frappe.sendmail(recipients=[doc.email], subject="Reset your KRCS surveillance password", message=html,
		delayed=False, retry=3)


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=5, seconds=60 * 60)
def request_password_reset(email):
	"""Login page: always the same answer, so nobody can find out which emails have an account."""
	email = (email or "").strip()
	try:
		user = frappe.db.get_value("User", {"name": email}) or frappe.db.get_value("User", {"email": email})
		if user and user not in ("Administrator", "Guest") and frappe.db.get_value("User", user, "enabled"):
			_send_reset(user)
	except Exception:
		frappe.clear_messages()
		frappe.log_error(title="Password reset email failed", message=frappe.get_traceback())
	return {"message": "If this email is linked to an account, a password reset link is on its way. It can take a few "
		"minutes to arrive, so check your spam folder too."}


@frappe.whitelist(methods=["POST"])
def send_password_reset(user):
	"""User Management: an admin sends a user the reset email."""
	from surveillance.capabilities import require_capability
	require_capability("manage_users")
	if user in ("Administrator", "Guest") or not frappe.db.exists("User", user):
		frappe.throw(_("This user cannot reset their password here."))
	if not frappe.db.get_value("User", user, "enabled"):
		frappe.throw(_("This account is deactivated. Set its status to Active first."))
	try:
		_send_reset(user, asked_by=frappe.utils.get_fullname(frappe.session.user))
	except frappe.OutgoingEmailError:
		frappe.throw(_("The email could not be sent. Check the outgoing email account in Desk."))
	return {"message": f"Password reset email sent to {frappe.db.get_value('User', user, 'email')}"}


@frappe.whitelist(allow_guest=True)
def password_rules():
	"""What the Security Settings ask of a new password, for the hints on the password forms."""
	s = frappe.get_cached_doc("System Settings")
	on = cint(s.enable_password_policy)
	score = cint(s.minimum_password_score) or 2
	if not on:
		hint = "Use 8 or more characters. Mixing letters, numbers and symbols makes it safer."
	else:
		hint = "Use 8 or more characters, mixing letters, numbers and symbols. Avoid names, dates and common words."
		if score >= 3:
			hint += " Longer is stronger: aim for 12 or more characters."
	return {"policy": bool(on), "strength": STRENGTH.get(score, "Medium") if on else None, "hint": hint}


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=10, seconds=60 * 60)
def reset_password(key, new_password):
	"""The "Choose a new password" page (reset email link, or an expired password at login). Frappe saves the
	password (rules and strength checked, other sessions signed out when the Security Settings say so) and signs the
	person in; they are signed out again here so they log in with the new password (KRCS 18 Nov 2026)."""
	from frappe.core.doctype.user.user import update_password
	result = update_password(new_password, key=key)
	if frappe.local.response.get("http_status_code") == 410:
		return result   # the link has expired or was already used
	if frappe.session.user != "Guest":
		frappe.local.login_manager.logout()
	return {"message": "Password changed"}


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=10, seconds=60 * 60)
def change_password(old_password, new_password):
	"""Profile > Change password. The current password is checked here first: Frappe treats a wrong one as a failed
	login and clears the browser's sign-in, which left the page running as "Guest" (KRCS 18 Nov 2026). The new
	password is then saved by Frappe, so the password rules and "sign out other sessions" apply."""
	from frappe.core.doctype.user.user import update_password
	from frappe.utils.password import check_password
	user = frappe.session.user
	if user == "Guest":
		raise frappe.PermissionError
	try:
		check_password(user, old_password, delete_tracker_cache=False)
	except frappe.AuthenticationError:
		frappe.clear_messages()
		frappe.throw(_("Your current password is not correct."), title=_("Password not changed"))
	return update_password(new_password, logout_all_sessions=0, old_password=old_password)


@frappe.whitelist(methods=["POST"])
def deactivate_user(user):
	"""User Management: users are never deleted, only deactivated (KRCS 18 Nov 2026), so every report, referral and
	task keeps who did it. A deactivated user cannot log in and is signed out everywhere. Reactivate them by setting
	their status back to Active in Edit user."""
	from surveillance.capabilities import require_capability
	require_capability("manage_users")
	me = frappe.session.user
	if user in ("Administrator", "Guest") or not frappe.db.exists("User", user):
		frappe.throw(_("This account cannot be deactivated."))
	if user == me:
		frappe.throw(_("You cannot deactivate your own account."))
	if "System Manager" in frappe.get_roles(user) and "System Manager" not in frappe.get_roles(me):
		frappe.throw(_("Only a System Manager can deactivate this account."))
	doc = frappe.get_doc("User", user)
	doc.enabled = 0
	if doc.meta.has_field("account_status"):
		doc.account_status = "Inactive"
	doc.save(ignore_permissions=True)
	return {"message": f"{frappe.utils.get_fullname(user)} was deactivated and can no longer log in"}


def user_status_rules(doc, method=None):
	"""User validate hook: an Inactive or Suspended account is disabled, so it cannot log in, however the status was
	set (User Management, Desk or an import)."""
	if doc.get("account_status") in ("Inactive", "Suspended"):
		doc.enabled = 0


def end_sessions_when_disabled(doc, method=None):
	"""User on_update hook: a disabled account is signed out everywhere straight away."""
	if not doc.enabled and doc.has_value_changed("enabled"):
		from frappe.sessions import clear_sessions
		clear_sessions(user=doc.name, force=True)


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=60, seconds=60 * 60)
def login_problem(usr, pwd):
	"""After a failed login, what to tell the person (KRCS 18 and 20 Nov 2026):
	- deactivated: only when the password was right, so it tells nothing to someone who does not know the password
	- attemptsLeft: wrong passwords left before the account is locked (Security Settings: Wrong password limit)
	- locked / lockedFor: the account is now locked, and for how many seconds
	Frappe locks only after one more wrong password than the limit; here the account is locked as soon as the limit
	is reached, so the number of tries matches the setting."""
	from frappe.auth import get_login_attempt_tracker
	from frappe.utils.password import check_password
	try:
		usr = resolve_login_name(usr)   # a phone number: the account it belongs to
	except frappe.AuthenticationError:
		return {"deactivated": False}
	usr = (usr or "").strip()
	user = (frappe.db.get_value("User", {"name": usr}) or frappe.db.get_value("User", {"email": usr})
		or frappe.db.get_value("User", {"username": usr}))
	if not user or user in ("Administrator", "Guest"):
		return {"deactivated": False}
	if not frappe.db.get_value("User", user, "enabled"):
		try:
			check_password(user, pwd, delete_tracker_cache=False)
		except Exception:
			frappe.clear_messages()
			return {"deactivated": False}
		return {"deactivated": True}
	limit = cint(frappe.db.get_single_value("System Settings", "allow_consecutive_login_attempts"))
	if limit <= 0:
		return {"deactivated": False}
	lock_for = cint(frappe.db.get_single_value("System Settings", "allow_login_after_fail")) or 60
	tracker = get_login_attempt_tracker(user, raise_locked_exception=False)
	failed = cint(tracker.login_failed_count)
	if not failed:
		return {"deactivated": False}
	if failed >= limit:
		if failed == limit:
			tracker.login_failed_count = limit + 1   # locked now (Frappe would allow one more try)
		return {"deactivated": False, "locked": True, "lockedFor": lock_for, "attemptsLeft": 0}
	return {"deactivated": False, "attemptsLeft": limit - failed}


# ---------- Sign in with a phone number (KRCS mobile, 14 Dec 2026) ----------
# Email, username or phone number + password. 07XXXXXXXX, 7XXXXXXXX, 2547XXXXXXXX and +2547XXXXXXXX are the same
# number. Frappe's own "Allow Login using Mobile Number" compares the stored text exactly, so the number is turned
# into the account name here, before Frappe looks the account up. Nothing else about signing in changes.
PHONE_TEXT = re.compile(r"\+?[\d\s().-]{9,20}")


def phone_key(raw):
	"""The number in one form (2547XXXXXXXX) so different ways of writing it compare equal."""
	from surveillance.whatsapp.conversation import normalize_phone
	from surveillance.whatsapp.data import country_code
	return normalize_phone(raw, country_code())


def accounts_with_phone(raw, exclude=None):
	"""Enabled accounts whose phone number is this number, however it is written."""
	key = phone_key(raw)
	if len(key) < 9:
		return []
	rows = frappe.db.sql("""select name, mobile_no from `tabUser`
		where enabled = 1 and ifnull(mobile_no, '') != '' and name not in ('Administrator', 'Guest')""", as_dict=True)
	return [r.name for r in rows if r.name != exclude and phone_key(r.mobile_no) == key]


def resolve_login_name(usr):
	"""What to sign in as: an email or username stays as typed; a phone number becomes its account's name.
	No account with that number: unchanged (the usual "Invalid login"). Two accounts: refused with a clear message."""
	usr = (usr or "").strip()
	if not usr or "@" in usr or not PHONE_TEXT.fullmatch(usr):
		return usr
	if frappe.db.exists("User", usr):
		return usr
	found = accounts_with_phone(usr)
	if len(found) == 1:
		return found[0]
	if len(found) > 1:
		frappe.throw(_("This phone number is used by more than one account, so it cannot be used to sign in. "
			"Sign in with your email address and ask your administrator to correct the number."), frappe.AuthenticationError)
	return usr


def install_phone_login():
	"""Wrap Frappe's LoginManager.authenticate so /api/method/login accepts a phone number as `usr`. Safe to call
	again and again; if Frappe has no such method it does nothing (use sign_in below)."""
	try:
		from frappe.auth import LoginManager
		original = LoginManager.authenticate
	except Exception:
		return
	if getattr(original, "_surveillance_phone", False):
		return

	def authenticate(self, user=None, pwd=None):
		try:
			if user:
				user = resolve_login_name(user)
			elif frappe.form_dict.get("usr"):
				frappe.form_dict["usr"] = resolve_login_name(frappe.form_dict.get("usr"))
		except frappe.AuthenticationError:
			raise
		except Exception:
			frappe.log_error(title="Phone sign-in lookup failed")
		return original(self, user, pwd)

	authenticate._surveillance_phone = True
	LoginManager.authenticate = authenticate


install_phone_login()   # when this module is loaded


def before_request():
	"""hooks.py before_request: makes sure the wrapper above is installed in this worker."""
	install_phone_login()


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=30, seconds=60 * 5)
def sign_in(usr, pwd):
	"""Same as /api/method/login (same session, same answers), with the phone number lookup built in. Use it if the
	wrapper above is not active in a worker."""
	frappe.form_dict["usr"] = resolve_login_name(usr)
	frappe.form_dict["pwd"] = pwd
	frappe.local.login_manager.login()


def validate_phone_rules(doc, method=None):
	"""User validate hook: no two enabled accounts share a phone number (it is how people sign in and how the WhatsApp
	bot knows them). Checked when the number is new or changed, or the account is new or switched on, so an old
	duplicate does not stop an unrelated save. A change to the number is kept in the account's timeline."""
	mobile = (doc.get("mobile_no") or "").strip()
	if doc.is_new() and not mobile and doc.get("primary_role") and not (
			frappe.flags.in_install or frappe.flags.in_patch or frappe.flags.in_import or frappe.flags.in_migrate):
		frappe.throw(_("Enter a phone number for this user. It is how they sign in and how WhatsApp knows them."))
	before = doc.get_doc_before_save() if not doc.is_new() else None
	old = ((before.get("mobile_no") if before else "") or "").strip()
	if mobile and doc.enabled and (doc.is_new() or mobile != old or (before and not before.enabled)):
		others = accounts_with_phone(mobile, exclude=doc.name)
		if others:
			frappe.throw(_("The phone number {0} already belongs to another account ({1}). Each account needs its own number.")
				.format(mobile, others[0]))
	if before and mobile != old:
		doc.flags.phone_change = (old, mobile)


def log_phone_change(doc, method=None):
	"""User on_update hook: who changed the phone number, from what to what."""
	change = doc.flags.get("phone_change")
	if not change:
		return
	old, new = change
	doc.add_comment("Info", _("Phone number changed from {0} to {1} by {2}.").format(old or "(none)", new or "(none)",
		frappe.session.user))


@frappe.whitelist()
def duplicate_phone_numbers():
	"""Admins: enabled accounts that share a phone number (they cannot sign in with it until fixed)."""
	frappe.only_for("System Manager")
	groups = {}
	for r in frappe.get_all("User", filters={"enabled": 1, "mobile_no": ["is", "set"], "name": ["not in", ["Administrator", "Guest"]]},
			fields=["name", "mobile_no"], limit_page_length=0):
		key = phone_key(r.mobile_no)
		if len(key) >= 9:
			groups.setdefault(key, []).append({"user": r.name, "phone": r.mobile_no})
	return [{"number": k, "accounts": v} for k, v in groups.items() if len(v) > 1]
