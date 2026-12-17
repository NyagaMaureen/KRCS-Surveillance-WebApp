// Symptom pictograms: solid person silhouettes with the symptom marked, drawn in one colour (the text colour, red where
// they are used) so they stay small and quiet on the page. Static SVG fragments on a 40 x 40 grid; the <svg> wrapper
// sets fill to currentColor. White strokes are cut-outs on the body. Shown beside the symptom name, never instead of
// it. (KRCS 16 Dec 2026)

// pieces ---------------------------------------------------------------------------------------------------------
const BUST = '<circle cx="17" cy="11" r="6.5"/><path d="M4 38C4 29 9 23 17 23C25 23 30 29 30 38Z"/>'
const FIG = '<circle cx="17" cy="6" r="4.6"/><path d="M8 19Q8 13.5 17 13.5Q26 13.5 26 19V27H22.2V38H18.6V28.5H15.4V38H11.8V27H8Z"/>'
const ARM = '<rect x="3" y="11" width="34" height="18" rx="9"/>'
const r = (inner, w = 2.2) => `<g fill="none" stroke="currentColor" stroke-width="${w}" stroke-linecap="round" stroke-linejoin="round">${inner}</g>`
const w = (inner, sw = 1.9) => `<g fill="none" stroke="#fff" stroke-width="${sw}" stroke-linecap="round" stroke-linejoin="round">${inner}</g>`
const wdot = (x, y, rad = 1.4) => `<circle cx="${x}" cy="${y}" r="${rad}" fill="#fff" stroke="none"/>`
const dot = (x, y, rad = 1.4) => `<circle cx="${x}" cy="${y}" r="${rad}"/>`
const drop = (x, y, s = 1) => `<path d="M${x} ${y}C${x - 2.4 * s} ${y + 3.2 * s} ${x - 2.6 * s} ${y + 5.4 * s} ${x} ${y + 6 * s}C${x + 2.6 * s} ${y + 5.4 * s} ${x + 2.4 * s} ${y + 3.2 * s} ${x} ${y}Z"/>`
const burst = (x, y, draw = w) => draw(`<path d="M${x - 5} ${y - 3.5}L${x - 2.6} ${y - 1.8}M${x + 5} ${y - 3.5}L${x + 2.6} ${y - 1.8}M${x} ${y - 5.5}V${y - 2.8}M${x - 5.2} ${y + 3.2}L${x - 2.8} ${y + 1.6}M${x + 5.2} ${y + 3.2}L${x + 2.8} ${y + 1.6}"/>`)

export const PICTURES = {
  'Cough': BUST + '<ellipse cx="17" cy="14.2" rx="2.2" ry="1.8" fill="#fff"/>' + r('<path d="M26.5 8.5H35M27.5 13H37M26.5 17.5H34"/>') + dot(37, 7.5, 1.1) + dot(38, 18.5, 1.1),
  'Runny nose': BUST + '<path d="M17 10.2C15.4 12 15.2 13.4 17 14.2C18.8 13.4 18.6 12 17 10.2Z" fill="#fff"/>' + drop(32, 9, 0.8) + drop(35, 19, 0.7),
  'Headache': BUST + w('<path d="M13.2 14.8Q17 12.6 20.8 14.8"/>') + dot(13.8, 9.8, 1) + dot(20.2, 9.8, 1) + r('<path d="M27 2.5L23 9H27L23 15.5"/><path d="M8 3L10.5 6M4.5 10H8"/>'),
  'Fever': BUST + w('<path d="M13.8 14.8Q17 16.4 20.2 14.8"/>') + r('<rect x="29" y="4" width="4.6" height="16" rx="2.3"/>') + `<circle cx="31.3" cy="24" r="3.8"/><rect x="30.4" y="9" width="1.8" height="14"/>`,
  'Vomiting': BUST + '<ellipse cx="19.5" cy="14.2" rx="2.2" ry="1.8" fill="#fff"/>' + r('<path d="M25 15Q31 15.5 33 22"/>') + dot(34, 26.5, 1.6) + dot(29.5, 27, 1.3) + dot(35.5, 32, 1.2),
  'Diarrhoea': FIG + drop(32, 13, 1) + drop(35, 23, 0.9) + drop(31.5, 31, 0.9),
  'Bloody stool': FIG + drop(32, 15, 1.3) + dot(31, 30, 2.2) + dot(35.5, 33.5, 1.6) + dot(30, 36.5, 1.3),
  'Dehydration': BUST + w('<path d="M13.8 14.6H20.2"/>') + r('<path d="M31 4C28.4 8.6 28 11.2 29.6 13.4C31.4 15.4 34.4 14.2 34.4 11.6C34.4 9.8 33 7.7 31 4Z" stroke-width="1.9"/><path d="M25 18L37 2"/>'),
  'Abdominal pain': FIG + burst(17, 23),
  'Chest pain': FIG + burst(17, 18.5),
  'Body pain': FIG + burst(17, 22) + burst(3.5, 17, r) + burst(31, 17, r),
  'Joint pain': r('<path d="M11 3L22 21L12 37"/>', 5) + burst(30, 18, r) + '<circle cx="22" cy="21" r="2.1" fill="#fff"/>',
  'Difficulty breathing': BUST + w('<ellipse cx="12.3" cy="30" rx="2.8" ry="5.2"/><ellipse cx="21.7" cy="30" rx="2.8" ry="5.2"/>') + r('<path d="M26 14H34M27 18H36M26 22H33"/>'),
  'Chills': BUST + w('<path d="M14 14.6H20"/>') + r('<path d="M7 3L4.5 6L7 9L4.5 12M27 3L29.5 6L27 9L29.5 12M33 21L36 24L33 27"/>'),
  'Fatigue': BUST + w('<path d="M12.6 10.8Q14.4 12.6 16.2 10.8M17.8 10.8Q19.6 12.6 21.4 10.8"/>') + r('<path d="M26 4H32L26 11H32M33 16H37L33 21H37"/>', 2),
  'Confusion': BUST + w('<path d="M14 14.8H20"/>') + r('<path d="M27.5 12Q27.5 5.5 33 5.5Q38.5 5.5 38.5 10.5Q38.5 14 33.5 15.8V19" stroke-width="2.2"/>') + dot(33.5, 24, 1.5),
  'Stiff neck': BUST + r('<path d="M9.5 18L12.5 20L9.5 22M24.5 18L21.5 20L24.5 22"/>'),
  'Swollen glands': BUST + '<circle cx="11.6" cy="28" r="3.3" fill="#fff"/><circle cx="22.4" cy="28" r="3.3" fill="#fff"/>' + dot(11.6, 28, 1.6) + dot(22.4, 28, 1.6),
  'Weakness': '<circle cx="19" cy="6" r="4.6"/><path d="M11 19Q11 13.5 19 13.5Q27 13.5 27 19V27H24V38H20.4V28.5H17.4V38H13.8V27H11Z"/>' + r('<path d="M10 17L6 29" stroke-width="3.2"/><path d="M34 20V33M30.5 29.5L34 33.5L37.5 29.5"/>'),
  'Bulging soft spot': '<circle cx="17" cy="23" r="11.5"/>' + w('<path d="M13.4 24.5Q17 27.5 20.6 24.5"/>') + dot(12.8, 21, 1.1).replace('<circle', '<circle fill="#fff"') + dot(21.2, 21, 1.1).replace('<circle', '<circle fill="#fff"') + r('<path d="M10.5 8.5Q17 0.5 23.5 8.5M4 6L6.5 8.5M30 6L27.5 8.5"/>'),
  'Bleeding': FIG + drop(32, 13, 1.3) + drop(35, 25, 0.9),
  'Red eyes': '<path d="M2 20Q20 4 38 20Q20 36 2 20Z"/><circle cx="20" cy="20" r="6.2" fill="#fff"/><circle cx="20" cy="20" r="3.1"/>',
  'Yellow eyes or skin': r('<path d="M2.5 22Q20 7 37.5 22Q20 37 2.5 22Z"/>', 2.4) + '<circle cx="20" cy="22" r="5"/>' + r('<path d="M20 3V8M10 6L12.5 10M30 6L27.5 10"/>'),
  'Skin sore': ARM + '<circle cx="20" cy="20" r="5.2" fill="#fff"/><circle cx="20" cy="20" r="2.8"/>' + w('<circle cx="20" cy="20" r="8" stroke-dasharray="2 2.6"/>', 1.5),
  'Skin lesions': ARM + wdot(11, 18, 2.2) + wdot(19, 23.5, 2.6) + wdot(27, 16.5, 2) + wdot(31, 23, 1.5),
  'Rash': ARM + [[9, 17], [13, 23], [17, 17], [21, 23], [25, 17], [29, 23], [13, 17.5], [23, 19.5], [31, 17]].map(([x, y]) => wdot(x, y, 1.15)).join(''),
  'Itching': ARM + w('<path d="M11 15.5L15 24M17 15.5L21 24M23 15.5L27 24"/>') + r('<path d="M31 5Q35 8 32.5 12M35.5 3Q40 7 37 12" stroke-width="1.9"/>'),
  'Swelling': '<path d="M3 29V19Q3 15 8 15H13Q17 6 23 6Q29 6 31 15H32Q37 15 37 19V29Z"/>' + r('<path d="M20 1V3.5M12 3L13.5 5.5M28 3L26.5 5.5" stroke-width="1.8"/>'),
}

export const FALLBACK = BUST + w('<path d="M13 28H21M17 24V32"/>')

// the picture names an admin can pick on a Symptom (Select options on the Symptom doctype use these words)
export const ICON_NAMES = Object.keys(PICTURES)

// symptoms with no picture chosen yet are matched by name (case and stray spaces ignored)
const BY_NAME = {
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

// SVG markup for a symptom: the picture chosen on the Symptom record, else matched by name, else a person with a plus
export function pictureFor(name, icon) {
  if (icon === 'Other') return FALLBACK
  return PICTURES[icon] || PICTURES[BY_NAME[(name || '').trim().toLowerCase()]] || FALLBACK
}
