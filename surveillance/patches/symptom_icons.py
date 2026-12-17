"""Give each existing symptom its picture on the report form (KRCS, 16 Dec 2026).

New symptoms pick an Icon on the Symptom record. The 28 symptoms that already exist are matched by name once, so
nothing changes on screen; a symptom that already has an icon is never overwritten. Safe to run again.
"""
import frappe

BY_NAME = {
	"cough": "Cough",
	"runny nose": "Runny nose",
	"headache": "Headache",
	"fever (hot body)": "Fever",
	"vomiting": "Vomiting",
	"diarrhea": "Diarrhoea",
	"bloody stool": "Bloody stool",
	"dehydration": "Dehydration",
	"abdominal pain": "Abdominal pain",
	"chest pain": "Chest pain",
	"severe body or muscle pain": "Body pain",
	"joint pain": "Joint pain",
	"difficulty breathing": "Difficulty breathing",
	"chills": "Chills",
	"fatigue": "Fatigue",
	"confusion or unconsciousness": "Confusion",
	"stiff neck": "Stiff neck",
	"swollen lymph nodes": "Swollen glands",
	"sudden weakness of arm or leg": "Weakness",
	"bulging soft spot (infant)": "Bulging soft spot",
	"unexplained bleeding": "Bleeding",
	"red eyes": "Red eyes",
	"yellow eyes or skin": "Yellow eyes or skin",
	"black skin sore": "Skin sore",
	"skin lesions": "Skin lesions",
	"rash": "Rash",
	"itching": "Itching",
	"swelling": "Swelling"
}


def execute():
	if not frappe.db.has_column("Symptom", "icon"):
		return
	for s in frappe.get_all("Symptom", fields=["name", "symptom_name", "icon"], limit_page_length=0):
		if s.icon:
			continue
		icon = BY_NAME.get((s.symptom_name or s.name or "").strip().lower())
		if icon:
			frappe.db.set_value("Symptom", s.name, "icon", icon, update_modified=False)
