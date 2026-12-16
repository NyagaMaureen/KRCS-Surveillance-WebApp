import { useState } from 'react'
import { Link } from 'react-router-dom'
import { ArrowRight } from 'lucide-react'
import { FOCUS, RISE, SEVERITY, fmtNum, weekLabel, weekRange } from './TrendChart'

// Epi Trends additions (KRCS 16 Dec 2026): what changed this week in one sentence, rises with how many sources saw them,
// how complete reporting is, where the cases are, and why a rise was flagged. All numbers come from get_trends.
const sum = (a) => (a || []).reduce((x, v) => x + (v || 0), 0)
const at = (bySource, i) => Object.values(bySource || {}).reduce((x, arr) => x + ((arr || [])[i] || 0), 0)
const cases = (n) => `${fmtNum(n)} case${n === 1 ? '' : 's'}`
const joinList = (parts) => (parts.length > 1 ? `${parts.slice(0, -1).join(', ')} and ${parts[parts.length - 1]}` : parts[0] || '')

const RULE_WORDS = {
  threshold: 'it reached the alert threshold for this disease',
  baseline: 'it was well above the usual level',
  ears_c2: 'there was a sudden jump compared with recent weeks',
  ears_c3: 'there was a sudden jump compared with recent weeks',
}

// "This week so far: 12 cases from community reports (usual 3, about 4 times higher). Rising in Dadaab since W49."
export function SummaryLine({ item, weeks, currentWeek, showUnconfirmed }) {
  const L = weeks.length - 1
  const inProgress = weeks[L] === currentWeek
  const c = item.community, f = item.facility
  const comNow = at(c.bySource, L) + (showUnconfirmed ? (c.unconfirmed || [])[L] || 0 : 0)
  const comUsual = (showUnconfirmed && c.usualAll ? c.usualAll : c.usual)[L]
  const facHas = Object.keys(f.bySource).length > 0
  const facNow = facHas && f.reported[L] ? at(f.bySource, L) : null
  const facUsual = f.usual[L]
  const times = (n, u) => (u > 0 && n / u >= 2 ? `, about ${Math.round(n / u)} times higher` : u === 0 && n > 0 ? ', when there are usually none' : '')
  const bits = []
  if (comNow || comUsual) bits.push(`${cases(comNow)} from community reports (usual ${comUsual == null ? 'not known yet' : Math.round(comUsual * 10) / 10}${times(comNow, comUsual)})`)
  if (facNow != null) bits.push(`${cases(facNow)} from facility records (usual ${facUsual == null ? 'not known yet' : Math.round(facUsual * 10) / 10}${times(facNow, facUsual)})`)
  else if (facHas) bits.push('no facility records for this week yet')
  const flagged = item.flags.map((fl, i) => (fl.length ? i : -1)).filter((i) => i >= 0)
  let rise = 'Nothing unusual was flagged in this period.'
  if (flagged.length) {
    const last = flagged[flagged.length - 1]
    let start = last
    while (start - 1 >= 0 && item.flags[start - 1].length) start -= 1
    const places = joinList([...new Set(item.flags[last].map((x) => x.subCounty))])
    rise = item.risingNow ? `Rising in ${places}${start < last ? ` since ${weekLabel(weeks[start])}` : ` in ${weekLabel(weeks[last])}`}.`
      : `The last rise was flagged in ${places} in ${weekLabel(weeks[last])}.`
  }
  return (
    <p className="mt-1 text-[15px] font-semibold leading-snug text-gray-900">
      {inProgress ? 'This week so far' : `In ${weekLabel(weeks[L])}`}: {bits.length ? bits.join('; ') : 'no cases'}. {rise}
    </p>
  )
}

// the rises that need attention now, each with how many sources saw it and what to do next
export function RisingNow({ rising, onPick }) {
  const [all, setAll] = useState(false)
  if (!rising?.length) return null
  const shown = all ? rising : rising.slice(0, 6)
  return (
    <section aria-label="Rising now" className="mb-5 rounded-xl border border-red-100 bg-white p-4">
      <h2 className="flex items-center gap-2 text-[15px] font-bold text-gray-900"><span style={{ color: RISE }} aria-hidden="true">▲</span>Rising now</h2>
      <p className="mt-0.5 text-sm text-gray-700">Rises flagged in the last two weeks. The more sources that saw it, the stronger the evidence.</p>
      <ul className="mt-3 grid gap-3 md:grid-cols-2 xl:grid-cols-3">
        {shown.map((r) => {
          const sev = SEVERITY[r.severity] || SEVERITY.standard
          const k = r.seenBy?.length || 0
          const strength = k >= 2 ? 'border-green-200 bg-green-50 text-green-900' : 'border-amber-200 bg-amber-50 text-amber-900'
          return (
            <li key={r.alert} className="flex flex-col rounded-lg border border-gray-200 p-3">
              <div className="flex items-start justify-between gap-2">
                <button type="button" onClick={() => onPick(r.disease)} className={`rounded text-left text-sm font-bold text-gray-900 hover:underline ${FOCUS}`}>{r.name}</button>
                <span className={`shrink-0 rounded-full px-2 py-0.5 text-[11px] font-semibold ${sev.cls}`}>{sev.label}</span>
              </div>
              <p className="mt-0.5 text-sm text-gray-900">
                {r.subCounty} · {weekLabel(r.week)}: {cases(r.cases)}{r.usual != null ? `, usual ${Math.round(r.usual * 10) / 10}` : ''}
              </p>
              <p className="mt-1.5">
                <span className={`inline-flex rounded-full border px-2.5 py-0.5 text-xs font-semibold ${strength}`}
                  title={k ? `Seen in: ${r.seenBy.join(', ')}` : 'No source has reports for this place in the last two weeks'}>
                  {k === 1 ? `Only seen in ${r.seenBy[0]}` : `Seen by ${k} of ${r.sourceCount} sources`}
                </span>
                {k >= 2 && <span className="ml-2 text-xs text-gray-700">{joinList(r.seenBy)}</span>}
              </p>
              <div className="mt-2 pt-1">
                {r.openEvent
                  ? <Link to={`/alerts-signals/${encodeURIComponent(r.openEvent)}`} className={`inline-flex items-center gap-1 rounded text-sm font-semibold text-red-700 hover:underline ${FOCUS}`}>Open {r.openEvent}<ArrowRight className="h-3.5 w-3.5" aria-hidden="true" /></Link>
                  : <Link to={`/epi-trends/${encodeURIComponent(r.alert)}`} className={`inline-flex items-center gap-1 rounded text-sm font-semibold text-red-700 hover:underline ${FOCUS}`}>Review and start investigation<ArrowRight className="h-3.5 w-3.5" aria-hidden="true" /></Link>}
              </div>
            </li>
          )
        })}
      </ul>
      {rising.length > 6 && (
        <button type="button" onClick={() => setAll((v) => !v)} className={`mt-3 rounded text-sm font-semibold text-red-700 hover:underline ${FOCUS}`}>
          {all ? 'Show fewer' : `Show all ${rising.length}`}
        </button>
      )}
    </section>
  )
}

// why a rise was flagged, in words, with a link to the details
export function RiseReasons({ item, weeks }) {
  const seen = new Set()
  const rows = []
  item.flags.forEach((fl, i) => fl.forEach((x) => {
    if (seen.has(x.alert)) return
    seen.add(x.alert)
    const reasons = [...new Set((x.rules || []).map((r) => RULE_WORDS[r]).filter(Boolean))]
    rows.push({ alert: x.alert, place: x.subCounty, week: weeks[i], reasons })
  }))
  if (!rows.length) return null
  return (
    <ul className="mt-3 space-y-1 text-sm text-gray-900">
      {rows.slice(0, 3).map((r) => (
        <li key={r.alert}>
          <span style={{ color: RISE }} aria-hidden="true">▲ </span>
          <b>Why {weekLabel(r.week)} in {r.place} was flagged:</b> {r.reasons.length ? `${joinList(r.reasons)}.` : 'see the details.'}{' '}
          <Link to={`/epi-trends/${encodeURIComponent(r.alert)}`} className={`font-semibold text-red-700 hover:underline rounded ${FOCUS}`}>See details</Link>
        </li>
      ))}
      {rows.length > 3 && <li className="text-gray-700">and {rows.length - 3} more flagged rises in this period.</li>}
    </ul>
  )
}

// so a quiet week is not read as "no cases"
export function Completeness({ data }) {
  const w = data?.workers, f = data?.facilities
  if (!w && !f) return null
  const missing = w && w.reported < w.total
  return (
    <p className="mt-3 rounded-lg bg-gray-50 px-3 py-2 text-sm text-gray-900">
      <b>Reporting this week:</b>{' '}
      {w ? `${w.reported} of ${w.total} CHPs and CHVs sent a case or zero report` : ''}
      {w && f ? '; ' : ''}
      {f ? `${f.reported} of ${f.total} facilities sent their latest MOH 505 week (${weekLabel(f.week)}, ${weekRange(f.week)})` : ''}.
      {missing ? ' Some have not reported yet, so a low count may be missing reports rather than fewer cases.' : ''}
    </p>
  )
}

// cases per sub-county in the latest week, numbers only: community reports and facility records (MOH 505, EMR)
export function PlaceTable({ item, week }) {
  const rows = item.byPlace || []
  if (!rows.length) return null
  const TH = 'border border-gray-200 px-3 py-2 text-left font-bold text-gray-900'
  const TD = 'border border-gray-200 px-3 py-2 text-gray-900 tabular-nums'
  return (
    <div className="mt-4">
      <h3 className="text-sm font-bold text-gray-900">
        Cases by sub-county, {weekLabel(week)}{week ? ` (${weekRange(week)})` : ''}
      </h3>
      <div className="mt-1.5 overflow-x-auto">
        <table className="w-full min-w-[360px] border-collapse border border-gray-200 text-sm">
          <thead>
            <tr className="bg-gray-50">
              <th scope="col" className={TH}>Sub-county</th>
              <th scope="col" className={TH}>Community</th>
              <th scope="col" className={TH}>Facility (MOH 505, EMR)</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((p) => (
              <tr key={p.name}>
                <th scope="row" className="border border-gray-200 px-3 py-2 text-left font-semibold text-gray-900">{p.name}</th>
                <td className={TD}>{fmtNum(p.community.latest)}</td>
                <td className={TD}>{p.facility.latest == null ? <span className="text-gray-600">Not reported</span> : fmtNum(p.facility.latest)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}
