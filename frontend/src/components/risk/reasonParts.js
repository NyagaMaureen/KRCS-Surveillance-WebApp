import { endNote, endDefinition } from '../../utils/text'

// The server writes one sentence per classification, for example:
//   Suspected X. Matched: Fever (hot body) + Unexplained Bleeding. MOH IDSR definition: "Any person with..."
// Screens show the pieces once each instead of repeating the whole sentence.
export function parseReason(text) {
  const t = String(text || '').trim()
  const out = { head: t, signs: '', source: '', definition: '', note: '' }
  const at = t.indexOf('. Matched:')
  if (at < 0) return out
  out.head = t.slice(0, at)
  let rest = t.slice(at + '. Matched:'.length).trim()
  const note = endNote(rest)   // one-pass helpers, same results as the patterns they replace (SonarQube S5852)
  if (note) { out.note = note.text; rest = rest.slice(0, note.index) }
  const def = endDefinition(rest)
  if (def) { out.source = def.source; out.definition = def.definition; rest = rest.slice(0, def.index) }
  out.signs = rest.replace(/\.\s*$/, '').trim()
  return out
}
