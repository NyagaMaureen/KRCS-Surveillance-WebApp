import { parseDateOnly, formatDateOnly, relativeDays } from './formOptions'

export const FOCUS = 'focus:outline-none focus-visible:ring-2 focus-visible:ring-red-600 focus-visible:ring-offset-1'

export const SEVERITY_STYLES = {
  critical: 'bg-red-600 text-white',
  high: 'bg-amber-400 text-white',
  standard: 'bg-blue-500 text-white',
}

export const STATUS_STYLES = {
  New: 'border-amber-400 bg-amber-400/10 text-amber-500',
  Verified: 'border-emerald-500 bg-emerald-500/10 text-emerald-700',
  Investigating: 'border-purple-400 bg-purple-400/10 text-purple-600',
  Confirmed: 'border-blue-500 bg-blue-500/10 text-blue-600',
  Escalated: 'border-red-500 bg-red-500/10 text-red-700',
  Closed: 'border-emerald-500 bg-emerald-500/10 text-emerald-600',
}

// Statuses (KRCS 20 Nov 2026): New, Verified, Investigating, Confirmed, Escalated, Closed. A closed event says why
// it closed (outcome): Responded, Not confirmed, Discarded or Referred.
export const STATUS_LABELS = { Investigating: 'In the field' }
export const OUTCOME_LABELS = { Responded: 'Confirmed' }   // stored as Responded; people read "Closed · Confirmed"
export const statusLabel = (s, outcome) => (s === 'Closed' && outcome === 'Discarded' ? 'Discarded' : s === 'Closed' && outcome ? `Closed · ${OUTCOME_LABELS[outcome] || outcome}` : STATUS_LABELS[s] || s)

export function parseDate(v) {
  if (!v) return null
  const d = new Date(String(v).replace(' ', 'T'))
  return isNaN(d) ? null : d
}

export function fmtDateTime(v) {
  if (!v) return '—'
  const dateOnly = parseDateOnly(v)
  if (dateOnly) return formatDateOnly(dateOnly)
  const d = parseDate(v)
  if (!d) return String(v)
  return d.toLocaleString('en-GB', { day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false })
}

export function relTime(v) {
  const dateOnly = parseDateOnly(v)
  if (dateOnly) return relativeDays(dateOnly)
  const d = parseDate(v)
  if (!d) return '—'
  const mins = Math.floor((Date.now() - d.getTime()) / 60000)
  if (mins < 1) return 'just now'
  if (mins < 60) return `${mins} min ago`
  const hrs = Math.floor(mins / 60)
  if (hrs < 24) return `${hrs} h ago`
  const days = Math.floor(hrs / 24)
  return `${days} day${days === 1 ? '' : 's'} ago`
}

// ---- Priority in the Review Queue (KRCS 16-17 Dec 2026) ----
// One label per open event so officers need not combine risk and waiting time themselves:
//   Act now  very high risk (75+), OR a new event past its target time
//   Today    high risk (50 to 74), OR a new event past 75% of its target time
//   Routine  everything else that is still open
// The disease's own priority is already part of the risk score, so it is not counted twice. Besides the label,
// `reasons` says why in a few words (deaths, red flags, seen by other sources, unusual for the area, related events).
// Closed and discarded events have no priority. The same rule runs in the queue and on the event page.
export const TARGET_HOURS = { critical: 24, high: 48, standard: 72 }   // target time to start verification, by severity
const OPEN_STATUSES = ['New', 'Verified', 'Investigating', 'Confirmed', 'Escalated']
const waitText = (h) => (h < 1 ? '<1 h' : h < 48 ? `${Math.round(h)} h` : `${Math.floor(h / 24)} d`)
export const PRIORITY = {
  now: { key: 'now', label: 'Act now', rank: 0, cls: 'bg-red-600 text-white' },
  today: { key: 'today', label: 'Today', rank: 1, cls: 'bg-amber-100 text-amber-900' },
  routine: { key: 'routine', label: 'Routine', rank: 2, cls: 'bg-gray-100 text-gray-700' },
}
// share (0 to 1) of a risk factor: the list sends `flags`, the event page sends the full parts
const flagShare = (risk, key) => {
  if (risk?.flags && key in risk.flags) return risk.flags[key]
  const p = (risk?.parts || []).find((x) => x.key === key)
  return p && p.max ? p.points / p.max : 0
}
export function priorityOf(e) {
  if (!e || !OPEN_STATUSES.includes(e.status)) return null
  const hours = e.openHours || 0
  const target = TARGET_HOURS[e.severity] || 72
  const waiting = e.status === 'New'
  let level = 'routine'
  const raise = (to) => { if (PRIORITY[to].rank < PRIORITY[level].rank) level = to }
  const reasons = []
  if (e.risk?.level === 'Very high') { raise('now'); reasons.push(`Very high risk (${e.risk.score})`) }
  else if (e.risk?.level === 'High') { raise('today'); reasons.push(`High risk (${e.risk.score})`) }
  if (e.deaths > 0) reasons.push(`${e.deaths} death${e.deaths === 1 ? '' : 's'}`)
  else if (flagShare(e.risk, 'redflags') > 0) reasons.push('red flags reported')
  const others = (e.sources || []).filter((s) => s !== 'Field')
  if ((e.sources || []).length > 1 && others.length) reasons.push(`also seen by ${others.join(' and ')}`)
  const unusual = flagShare(e.risk, 'unusual')
  if (unusual >= 0.6) reasons.push('unusual for this area')
  else if (unusual >= 0.4) reasons.push('above the usual level')
  if (e.relatedCount > 0) reasons.push(`${e.relatedCount} related event${e.relatedCount === 1 ? '' : 's'}`)
  if (waiting && hours > target) { raise('now'); reasons.push(`waiting ${waitText(hours)}, target ${target} h`) }
  else if (waiting && hours > target * 0.75) { raise('today'); reasons.push(`waiting ${waitText(hours)}, target ${target} h`) }
  return { ...PRIORITY[level], reasons }
}
