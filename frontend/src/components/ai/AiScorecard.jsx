import { Fragment, useState } from 'react'
import { Info } from 'lucide-react'

// AI performance, kept simple (KRCS 30 Nov 2026): one row per AI part with its result against the target from the
// system design, and the details below it. Used on AI Performance, the Data & AI Admin dashboard, the HQ
// dashboard's System Performance tab and Monitoring Reports R38. Data: monitoring.ai_measures (each measure has key,
// part, measure, value, unit, targetText, target, status, based, how).

const FOCUS = 'focus:outline-none focus-visible:ring-2 focus-visible:ring-offset-1 focus-visible:ring-gray-400'

// the one measure that stands for each AI part, in this order
const HEADLINE = [
  ['top_suggestion', 'Disease suggestions'],
  ['priority_caught', 'Priority diseases caught'],
  ['voice', 'Voice notes'],
  ['wer', 'Speech to text'],
  ['answer_rate', 'Data Assistant'],
  ['alerts_real', 'Epi Trends alerts'],
  ['risk_agree', 'Risk score'],
  ['images', 'Image classification'],
]
const WITH_DATA = ['Meets target', 'Below target', 'Above target']
// the other measures, shown under their AI part so the page has one table (KRCS 30 Nov 2026)
const UNDER = { in_suggestions: 'top_suggestion', ack_time: 'risk_agree', helpful: 'answer_rate' }

const headlineRows = (measures = []) =>
  HEADLINE.map(([key, title]) => { const m = measures.find((x) => x.key === key); return m && { ...m, title } }).filter(Boolean)

const fmt = (m) => (m.value == null ? '—' : `${m.value}${m.unit || '%'}`)

// "3 of 4 AI parts with data meet their target." as the headline, like the other reports (KRCS 30 Nov 2026)
export function TargetLine({ measures, className = '' }) {
  const rows = headlineRows(measures).filter((m) => WITH_DATA.includes(m.status))
  if (!rows.length) return <p className={`text-lg font-bold text-gray-900 ${className}`}>No AI part has enough data yet to compare with its target.</p>
  const met = rows.filter((m) => m.status === 'Meets target').length
  return <p className={`text-lg font-bold text-gray-900 ${className}`}>{met} of {rows.length} AI parts with data meet their target.</p>
}

// white stat cards, the same as the other Monitoring Reports: how many AI parts meet, miss, have no data, are not in use
export function AiStatCards({ measures, className = '' }) {
  const rows = headlineRows(measures)
  const n = (test) => rows.filter(test).length
  const cards = [
    { key: 'met', label: 'Meet their target', value: n((m) => m.status === 'Meets target'), note: 'AI parts' },
    { key: 'below', label: 'Miss their target', value: n((m) => m.status === 'Below target' || m.status === 'Above target'),
      note: rows.filter((m) => m.status === 'Below target' || m.status === 'Above target').map((m) => m.title).join(', ') || 'none' },
    { key: 'nodata', label: 'No data yet', value: n((m) => m.status === 'Not enough data yet'),
      note: rows.filter((m) => m.status === 'Not enough data yet').map((m) => m.title).join(', ') || 'none' },
    { key: 'later', label: 'Not in use yet', value: n((m) => m.status === 'Not in use yet'),
      note: rows.filter((m) => m.status === 'Not in use yet').map((m) => m.title).join(', ') || 'none' },
  ]
  return (
    <div className={`grid grid-cols-2 gap-3 lg:grid-cols-4 ${className}`}>
      {cards.map((c) => (
        <div key={c.key} className="rounded-xl border border-gray-200 bg-white p-4">
          <p className="text-sm text-gray-700">{c.label}</p>
          <p className="mt-1 text-2xl font-bold tabular-nums text-gray-900">{c.value}</p>
          <p className="mt-0.5 text-xs text-gray-700">{c.note}</p>
        </div>
      ))}
    </div>
  )
}

// Meets target / Below target / No data yet / Not in use yet, in words (a ✓ for met), never colour alone
export function StatusText({ status, className = '' }) {
  if (!status) return <span className={`text-sm text-gray-700 ${className}`}>No target set</span>   // a measure KRCS set no target for (KRCS 1 Dec 2026)
  const met = status === 'Meets target'
  const off = status === 'Below target' || status === 'Above target'
  const text = status === 'Not enough data yet' ? 'No data yet' : status
  return (
    <span className={`text-sm ${met ? 'font-semibold text-emerald-700' : off ? 'font-semibold text-red-700' : 'text-gray-700'} ${className}`}>
      {met ? '✓ ' : ''}{text}
    </span>
  )
}

// one row per AI part. compact: for narrow panels (result and status stacked on the right)
export function AiScorecard({ measures, compact = false }) {
  const rows = headlineRows(measures)
  if (compact) {
    return (
      <ul className="divide-y divide-gray-200 rounded-lg border border-gray-200">
        {rows.map((m) => (
          <li key={m.key} className="flex items-center justify-between gap-3 px-4 py-2.5">
            <div className="min-w-0 flex-1">
              <p className="text-sm font-bold text-gray-900">{m.title}</p>
              <p className="text-xs text-gray-900">{m.plain || m.measure}</p>
            </div>
            <div className="shrink-0 text-right">
              <span className="block text-lg font-bold tabular-nums text-gray-900">{fmt(m)}</span>
              <span className="block text-[11px] text-gray-700">{m.targetText ? `target ${m.targetText}` : ''}</span>
              <StatusText status={m.status} className="block text-xs" />
            </div>
          </li>
        ))}
      </ul>
    )
  }
  return <AiTable rows={rows} measures={measures} />
}

// one table: each AI part's main measure, the other measures under it, (i) for how each is worked out
function AiTable({ rows, measures }) {
  const [info, setInfo] = useState('')
  const line = (m, main) => (
    <Fragment key={m.key}>
      <tr className="align-middle">
        <td className="px-4 py-3">
          <p className="font-bold text-gray-900">
            {main ? m.title : m.measure}
            {(m.based || m.how) && (
              <button type="button" onClick={() => setInfo(info === m.key ? '' : m.key)} aria-expanded={info === m.key}
                aria-label={`How ${m.measure.toLowerCase()} is measured`} className={`ml-1.5 inline-flex rounded align-middle text-gray-500 hover:text-gray-900 ${FOCUS}`}>
                <Info className="h-3.5 w-3.5" aria-hidden="true" />
              </button>
            )}
          </p>
          <p className="text-xs text-gray-900">{m.plain || m.measure}</p>
        </td>
        <td className="px-4 py-3 text-right text-lg font-bold tabular-nums text-gray-900">{fmt(m)}</td>
        <td className="hidden px-4 py-3 text-right tabular-nums text-gray-900 sm:table-cell">{m.targetText || '—'}</td>
        <td className="px-4 py-3">
          <StatusText status={m.status} />
          {m.targetText && <span className="block text-xs text-gray-700 sm:hidden">target {m.targetText}</span>}
        </td>
      </tr>
      {info === m.key && (
        <tr>
          <td colSpan={4} className="bg-gray-50 px-4 py-2 text-xs text-gray-900">
            {m.based && <p><b>Based on:</b> {m.based}</p>}
            {m.how && <p className="mt-0.5"><b>How it is measured:</b> {m.how}</p>}
          </td>
        </tr>
      )}
    </Fragment>
  )
  return (
    <div className="overflow-hidden rounded-lg border border-gray-200">
      <table className="w-full border-collapse text-sm">
        <thead>
          <tr className="border-b border-gray-200 bg-gray-50 text-left">
            <th className="px-4 py-2 font-bold text-gray-900">AI part</th>
            <th className="w-24 px-4 py-2 text-right font-bold text-gray-900">Result</th>
            <th className="hidden w-24 px-4 py-2 text-right font-bold text-gray-900 sm:table-cell">Target</th>
            <th className="w-40 px-4 py-2 font-bold text-gray-900">Status</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-gray-200">
          {rows.map((m) => (
            <Fragment key={m.key}>
              {line(m, true)}
              {measures.filter((x) => UNDER[x.key] === m.key).map((x) => line(x, false))}
            </Fragment>
          ))}
        </tbody>
      </table>
    </div>
  )
}

// a section that is always open (KRCS 30 Nov 2026: nothing to click to see the values, columns or charts).
// keepMounted is kept so older callers still work.
// eslint-disable-next-line no-unused-vars
export function Fold({ title, icon: Icon, count, children, action, keepMounted }) {   // count is no longer shown (KRCS 30 Nov 2026)
  return (
    <section className="rounded-xl border border-gray-200 bg-white">
      <div className="flex items-center justify-between gap-3 px-4 py-3">
        <h3 className="flex min-w-0 items-center gap-2 text-sm font-bold text-gray-900">
          {Icon && <Icon className="h-4 w-4 shrink-0 text-red-700" aria-hidden="true" />}
          <span>{title}</span>
        </h3>
        {action}
      </div>
      <div className="border-t border-gray-200 p-4">{children}</div>
    </section>
  )
}

// every measure: measure, result, target, status; what it is based on and how it is measured behind (i)
export function MeasuresTable({ measures = [] }) {
  const [info, setInfo] = useState('')
  const parts = []
  measures.forEach((m) => {
    const g = parts.find((x) => x.part === m.part) || (parts.push({ part: m.part, rows: [] }), parts[parts.length - 1])
    g.rows.push(m)
  })
  return (
    <div className="overflow-hidden rounded-lg border border-gray-200">
      <table className="w-full border-collapse text-sm">
        <thead>
          <tr className="border-b border-gray-200 bg-gray-50 text-left">
            <th className="px-3 py-2 font-bold text-gray-900">Measure</th>
            <th className="w-20 px-3 py-2 text-right font-bold text-gray-900">Result</th>
            <th className="hidden w-20 px-3 py-2 text-right font-bold text-gray-900 sm:table-cell">Target</th>
            <th className="w-32 px-3 py-2 font-bold text-gray-900">Status</th>
          </tr>
        </thead>
        {parts.map((g) => (
          <tbody key={g.part} className="divide-y divide-gray-200 border-b border-gray-200">
            <tr><th colSpan={4} scope="rowgroup" className="bg-gray-50 px-3 py-1.5 text-left text-xs font-bold text-gray-900">{g.part}</th></tr>
            {g.rows.map((m) => (
              <MeasureRow key={m.key} m={m} open={info === m.key} onInfo={() => setInfo(info === m.key ? '' : m.key)} />
            ))}
          </tbody>
        ))}
      </table>
    </div>
  )
}

function MeasureRow({ m, open, onInfo }) {
  return (
    <>
      <tr>
        <td className="px-3 py-2 text-gray-900">
          <span className="inline-flex items-center gap-1.5">
            {m.measure}
            {(m.based || m.how) && (
              <button type="button" onClick={onInfo} aria-expanded={open} aria-label={`How ${m.measure.toLowerCase()} is measured`}
                className={`rounded text-gray-500 hover:text-gray-900 ${FOCUS}`}>
                <Info className="h-3.5 w-3.5" aria-hidden="true" />
              </button>
            )}
          </span>
          {m.plain && m.plain !== 'No data yet' && <span className="block text-xs text-gray-700">{m.plain}</span>}
        </td>
        <td className="whitespace-nowrap px-3 py-2 text-right font-bold tabular-nums text-gray-900">{fmt(m)}</td>
        <td className="hidden whitespace-nowrap px-3 py-2 text-right tabular-nums text-gray-900 sm:table-cell">{m.targetText || '—'}</td>
        <td className="whitespace-nowrap px-3 py-2"><StatusText status={m.status} /></td>
      </tr>
      {open && (
        <tr>
          <td colSpan={4} className="bg-gray-50 px-3 py-2 text-xs text-gray-900">
            {m.based && <p><b>Based on:</b> {m.based}</p>}
            {m.how && <p className="mt-0.5"><b>How it is measured:</b> {m.how}</p>}
          </td>
        </tr>
      )}
    </>
  )
}
