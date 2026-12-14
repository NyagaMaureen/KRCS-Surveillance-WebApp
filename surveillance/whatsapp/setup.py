"""after_migrate: the account shown as Reported by on community WhatsApp reports, and settings added later.

The account is a Website User with no password and no roles, so it cannot log in. Reuses an account already set in
WhatsApp Settings; otherwise creates (or reuses) COMMUNITY_USER and sets it there.
"""

import frappe

COMMUNITY_USER = "whatsapp-community@krcs.local"


def after_migrate():
	default_new_settings()
	seed_questions()
	current = frappe.db.get_single_value("WhatsApp Settings", "community_user")
	if current and frappe.db.exists("User", current):
		return
	if not frappe.db.exists("User", COMMUNITY_USER):
		frappe.get_doc(
			{
				"doctype": "User",
				"email": COMMUNITY_USER,
				"first_name": "WhatsApp",
				"last_name": "Community Reporter",
				"user_type": "Website User",
				"send_welcome_email": 0,
			}
		).insert(ignore_permissions=True)
	frappe.db.set_single_value("WhatsApp Settings", "community_user", COMMUNITY_USER)
	# after_migrate, like seed_sub_counties: keep the account even if a later hook fails.
	frappe.db.commit()  # nosemgrep


def default_new_settings():
	"""A Check added to a Single DocType reads as 0 until it is saved, so a site that already answered questions
	would stop. Answer Questions starts on, once; after that it is whatever the System Manager set."""
	saved = frappe.db.sql(
		"select 1 from tabSingles where doctype = %s and field = %s",
		("WhatsApp Settings", "answer_questions"),
	)
	if not saved:
		frappe.db.set_single_value("WhatsApp Settings", "answer_questions", 1)
		frappe.db.commit()  # nosemgrep
	# 5a: the heads-up starts at 100 messages an hour, once; 0 (set by someone) turns it off.
	saved = frappe.db.sql(
		"select 1 from tabSingles where doctype = %s and field = %s", ("WhatsApp Settings", "heads_up_after")
	)
	if not saved:
		frappe.db.set_single_value("WhatsApp Settings", "heads_up_after", 100)
		frappe.db.commit()  # nosemgrep


# 6a: today's questions as they are, so nothing changes until someone edits them: order 0 keeps a step's usual
# place (region 10, sub-county 20, place 30, name 40, category 50, signal 60, symptoms 70, count 80, age 90,
# exposure 100, deaths 110, onset 120, supporting information 130). (key, required)
BUILT_IN_ROWS = [
	("region", 1), ("sub_county", 1), ("place", 1), ("reporter_name", 1), ("category", 1), ("signal_type", 1),
	("symptoms", 1), ("affected_count", 1), ("age_group", 0), ("animal_exposure", 0), ("deaths_count", 1),
	("onset_date", 1), ("extra", 0),
]  # fmt: skip
# 6c: animal events. Optional, and only for Animal Disease reports.
ANIMAL_ROWS = [
	{
		"key": "animal_kind", "order": 75, "label": "Animals affected",
		"question_en": "Which animals are sick or have died? (for example cows, goats, camels, chickens)",
		"question_sw": "Ni wanyama gani wagonjwa au waliokufa? (kwa mfano ng'ombe, mbuzi, ngamia, kuku)",
	},
	{
		"key": "animal_deaths", "order": 115, "label": "Animals that have died",
		"question_en": "How many animals have died?",
		"question_sw": "Ni wanyama wangapi wamekufa?",
	},
	{
		"key": "animal_people_sick", "order": 116, "label": "People sick too",
		"question_en": "Is anyone who was near these animals sick?",
		"question_sw": "Je, kuna mtu aliyekuwa karibu na wanyama hawa ambaye ni mgonjwa?",
		"choices": "Yes | Ndiyo\nNo | Hapana\nNot sure | Sijui",
	},
]  # fmt: skip


def seed_questions():
	"""Once: the built-in questions as they are, and the animal follow-ups (6c). Edits are never overwritten."""
	if not frappe.db.table_exists("WhatsApp Question") or frappe.db.count("WhatsApp Question"):
		return
	for key, required in BUILT_IN_ROWS:
		frappe.get_doc(
			{"doctype": "WhatsApp Question", "key": key, "enabled": 1, "required": required, "order": 0,
			 "audience": "Both"}
		).insert(ignore_permissions=True)  # fmt: skip
	for row in ANIMAL_ROWS:
		frappe.get_doc(
			{"doctype": "WhatsApp Question", "enabled": 1, "required": 0, "audience": "Both",
			 "categories": "Animal Disease", **row}
		).insert(ignore_permissions=True)  # fmt: skip
	frappe.db.commit()  # nosemgrep
