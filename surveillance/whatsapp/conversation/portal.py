"""Welcome, language, the staff portal, help, and resuming an unfinished report."""

from surveillance.whatsapp import content as C
from surveillance.whatsapp.conversation.ask import _ask_options, _is_question, ask_question
from surveillance.whatsapp.conversation.core import (
	STATES,
	AttrDict,
	State,
	format_phone,
	go,
	home,
	is_number,
	lookup_staff,
	normalize,
	normalize_phone,
	quiet,
	ref_from,
	staff_number,
	region_label,
	stay,
	t,
	urgent,
)
from surveillance.whatsapp.conversation.identity import try_staff_number
from surveillance.whatsapp.conversation.report import begin_report, seed_report, start_report, verify_staff
from surveillance.whatsapp.conversation.status import one_report, recent_reports, report_status
from surveillance.whatsapp.conversation.steps import choose, progress
from surveillance.whatsapp.messages import LIMITS, image, text


STAFF_WORDS = ("staff", "chp", "krcs staff", "mfanyakazi")


class Welcome(State):
	def options(self, s, ctx):
		return [
			{
				"id": "community",
				"title": t(s)["roleCommunity"],
				"aliases": ["community", "public", "mwanajamii", "jamii"],
			},
			*_ask_options(s, ctx),
			{"id": "help", "title": t(s)["roleHelp"], "aliases": ["hotlines", "emergency", "dharura"]},
			{"id": "privacy", "title": t(s)["menuPrivacy"], "aliases": ["privacy policy", "sera ya faragha"]},
		]

	def prompt(self, s, ctx):
		s.draft = None
		s.editing = False
		# The KRCS logo, once per session, ahead of the first welcome (a list message can't carry an image header).
		logo = []
		if ctx.settings.welcome_image_url and not s.logo_sent:
			logo = [image(ctx.settings.welcome_image_url)]
			s.logo_sent = True
		# Staff numbers go straight to the staff menu: no role choice. A failed lookup shows the community welcome.
		if find_staff_safely(s, ctx):
			s.mode = "staff"
			s.lang = s.lang or "en"
			s.greet = True
			s.state = "menu"
			return [*logo, *STATES["menu"].prompt(s, ctx)]
		if s.mode == "staff":
			s.mode = None
		s.staff = None
		return [*logo, choose(s, t(s)["welcome"], self.options(s, ctx))]

	def on(self, s, inp, choice, ctx):
		if choice == "community":
			s.mode = "community"
			s.staff = None
			# The language was chosen before the privacy notice; type *language* to change it.
			return start_report(s, ctx) if s.lang else go("lang")
		if choice == "ask":
			return go("ask")
		if choice == "help":
			return go("help")
		if choice == "privacy":
			return go("privacy")
		# There is no staff button any more, but typing it explains how to link the number.
		if inp["type"] == "text" and normalize(inp["text"]) in STAFF_WORDS:
			return verify_staff(s, ctx)
		ref = ref_from(inp)
		if ref:
			return stay(text(one_report(s, ctx, ref)))
		# Anything else typed here: a report in the sender's own words starts one; anything else is a question.
		if inp["type"] != "text" or len(normalize(inp.get("text"))) < 3:
			return None
		if seeded := seed_report(s, inp["text"], ctx):
			return seeded
		if urgent(inp):
			return go("help")
		return ask_question(s, inp["text"], ctx) if ctx.knowledge else None


class NotStaff(State):
	def options(self, s, ctx):
		return [
			{"id": "community", "title": t(s)["roleCommunity"]},
			{"id": "help", "title": t(s)["roleHelp"]},
			{"id": "back", "title": t(s)["back"]},
		]

	def prompt(self, s, ctx):
		if s.staff_held or not is_number(s.phone):
			return [choose(s, t(s)["staffNumberAsk"], self.options(s, ctx))]
		return [choose(s, t(s)["notStaff"](format_phone(normalize_phone(s.phone))), self.options(s, ctx))]

	def on(self, s, inp, choice, ctx):
		if choice == "community":
			s.mode = "community"
			s.staff_held = None  # a staff draft is not carried into a community report
			return start_report(s, ctx) if s.lang else go("lang")
		if choice == "help":
			return go("help")
		if choice == "back":
			return go("welcome")
		if inp["type"] == "text":
			return try_staff_number(s, inp["text"], ctx)
		return None


class Lang(State):
	def options(self, s, ctx):
		return [
			{"id": "sw", "title": "Kiswahili", "aliases": ["swahili", "kiswahili"]},
			{"id": "en", "title": "English", "aliases": ["english", "kiingereza"]},
			{"id": "menu", "title": "Menu / Menyu"},
		]

	def prompt(self, s, ctx):
		return [choose(s, C.CHOOSE_LANGUAGE, self.options(s, ctx))]

	def on(self, s, inp, choice, ctx):
		if choice == "menu":
			return go(home(s))
		if choice not in ("sw", "en"):
			return None
		s.lang = choice
		if s.draft and s.resume_state:
			return go("resume")
		if s.mode == "staff":
			return go("menu")
		if s.mode == "community":
			return start_report(s, ctx)
		return go("welcome")


class Menu(State):
	"""Staff portal. The staff record is re-read from Frappe each time, so a deactivated user drops out."""

	def options(self, s, ctx):
		return [
			{
				"id": "report",
				"title": t(s)["menuReport"],
				"aliases": ["report", "submit", "ripoti", "taarifa"],
			},
			{"id": "status", "title": t(s)["menuStatus"], "aliases": ["status", "track", "hali"]},
			{"id": "recent", "title": t(s)["menuRecent"], "aliases": ["recent", "history", "my reports"]},
			{
				"id": "community",
				"title": t(s)["menuCommunity"],
				"desc": t(s)["menuCommunityDesc"],
				"aliases": ["community", "community report", "mwanajamii"],
			},
			*_ask_options(s, ctx),
			{"id": "help", "title": t(s)["menuHelp"], "aliases": ["support"]},
			{"id": "privacy", "title": t(s)["menuPrivacy"], "aliases": ["privacy policy", "sera ya faragha"]},
		]

	def prompt(self, s, ctx):
		s.draft = None
		s.editing = False
		s.staff = AttrDict.wrap(lookup_staff(s, ctx))
		if not s.staff:
			s.mode = None
			s.state = "not_staff"
			return STATES["not_staff"].prompt(s, ctx)
		if s.staff.region:
			s.staff.region_label = region_label(s.staff.region, ctx)
		body = (
			t(s)["staffVerified"](s.staff, format_phone(staff_number(s)))
			if s.greet
			else t(s)["portal"]
		)
		s.greet = False
		return [choose(s, body, self.options(s, ctx))]

	def on(self, s, inp, choice, ctx):
		if choice == "report":
			return start_report(s, ctx)
		if choice == "community":  # their own report, as anyone else would send it; the staff menu returns after
			s.mode = "community"
			s.staff = None
			return start_report(s, ctx)
		if choice in ("status", "recent"):
			s.view = choice
			return go("reports")
		if choice == "ask":
			return go("ask")
		if choice == "help":
			return go("help")
		if choice == "privacy":
			return go("privacy")
		ref = ref_from(inp)
		if ref:
			return stay(text(one_report(s, ctx, ref)))
		if urgent(inp):
			return go("help")
		if _is_question(inp, ctx):
			return ask_question(s, inp["text"], ctx)
		return None


class Reports(State):
	def options(self, s, ctx):
		return [{"id": "report", "title": t(s)["submitNew"]}, {"id": "menu", "title": t(s)["backToMenu"]}]

	def prompt(self, s, ctx):
		body = recent_reports(s, ctx) if s.view == "recent" else report_status(s, ctx)
		opts = self.options(s, ctx)
		if len(body) <= LIMITS["body"]:
			return [choose(s, body, opts)]
		return [text(body), choose(s, t(s)["next"], opts)]

	def on(self, s, inp, choice, ctx):
		if choice == "report":
			return begin_report(s, ctx)
		if choice == "menu":
			return go(home(s))
		ref = ref_from(inp)
		if ref:
			return quiet(text(one_report(s, ctx, ref)))
		return None


class Help(State):
	def options(self, s, ctx):
		return [
			{"id": "report", "title": t(s)["submitReport"]},
			{"id": "advice", "title": t(s)["advice"]},
			{"id": "menu", "title": t(s)["backToMenu"]},
		]

	def prompt(self, s, ctx):
		return [choose(s, t(s)["help"], self.options(s, ctx))]

	def on(self, s, inp, choice, ctx):
		if choice == "report":
			return go("resume") if s.draft else begin_report(s, ctx)
		if choice == "advice":
			return stay(text(C.HEALTH_TIPS))
		if choice != "menu":
			return None
		return go("resume" if s.draft else home(s))


class Resume(State):
	def options(self, s, ctx):
		# "Continue (3 of 8)": how far the report got, so "Start over" isn't tapped by mistake.
		p = progress(s, ctx)
		return [
			{
				"id": "resume",
				"title": t(s)["resumeProgress"](*p) if p else t(s)["resumeBtn"],
				"aliases": ["continue", "resume", "endelea"],
			},
			{"id": "restart", "title": t(s)["restartBtn"]},
		]

	def prompt(self, s, ctx):
		body = t(s)["paused"](ctx.settings.idle_minutes) if s.paused_idle else t(s)["resume"]
		s.paused_idle = False
		return [choose(s, body, self.options(s, ctx))]

	def on(self, s, inp, choice, ctx):
		if choice == "restart":
			s.draft = None
			return go(home(s))
		if choice != "resume":
			return None
		target = s.resume_state if s.resume_state in STATES and s.resume_state != "resume" else home(s)
		s.resume_state = None
		return go(target)


class StaffCheck(State):
	"""The staff account could not be confirmed while a report was being written (SRS R62 checks it on every message).
	It may be a passing failure (a lookup error, the account being edited), so the draft is kept and the staff roles
	are not: s.staff is None here. Any message tries again; the draft is only resumed by the same account."""

	def options(self, s, ctx):
		return [
			{"id": "retry", "title": t(s)["staffCheckRetry"], "aliases": ["retry", "try again", "jaribu tena"]},
			{"id": "discard", "title": t(s)["staffCheckDiscard"], "aliases": ["discard", "futa"]},
		]

	def prompt(self, s, ctx):
		return [choose(s, t(s)["staffCheckFailed"], self.options(s, ctx))]

	def on(self, s, inp, choice, ctx):
		held = s.staff_check or {}
		if choice == "discard" or (inp["type"] == "text" and normalize(inp.get("text")) in C.KEYWORDS["cancel"]):
			s.draft = None
			s.staff_check = None
			return verify_staff(s, ctx)
		fresh = find_staff_safely(s, ctx)
		if fresh and fresh["user"] == held.get("user"):
			s.staff = AttrDict.wrap(fresh)
			s.mode = "staff"
			s.staff_check = None
			target = held.get("state") if held.get("state") in STATES else "r_review"
			return go(target, text(t(s)["staffCheckOk"]))
		if fresh:  # the number now belongs to another account: that person starts afresh
			s.draft = None
			s.staff_check = None
			return verify_staff(s, ctx)
		return quiet(choose(s, t(s)["staffCheckStill"], self.options(s, ctx)))


def find_staff_safely(s, ctx):
	"""None when the lookup fails as well as when there is no match; the failure goes to the Error Log."""
	try:
		return lookup_staff(s, ctx)
	except Exception:
		if getattr(ctx, "log_error", None):
			ctx.log_error("WhatsApp staff check failed")
		return None


def hold_for_staff_check(s, ctx):
	"""Keep the draft and where it was; drop the staff details until the account is confirmed again."""
	s.staff_check = {"user": s.staff.user, "state": s.resume_state if s.state == "resume" else s.state}
	s.staff = None
	s.mode = None
	s.resume_state = None
	return go("staff_check")
