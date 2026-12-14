import { useEffect, useState } from 'react'
import { ChevronDown, Sparkles } from 'lucide-react'
import { getEventAssessment } from '../../api/frappe'

// "Is this likely to be real?" (Elizabeth, 14 Dec 2026): a short box at the top of the event page that helps an officer
// while verifying: how risky it looks and why, other cases in the area, and the local context and population.
// Built on the server from data the system holds (risk score, Context Data, other events); it supports the decision.
const FOCUS = 'focus:outline-none focus-visible:ring-2 focus-visible:ring-offset-1 focus-visible:ring-gray-400'
const TONE = {
  'Very high': 'bg-red-600 text-white',
  High: 'bg-red-100 text-red-800',
  Medium: 'bg-amber-100 text-amber-900',
  Low: 'bg-gray-100 text-gray-800',
}

export default function EventAssessment({ eventId, stamp }) {
  const [data, setData] = useState(null)
  const [open, setOpen] = useState(true)
  useEffect(() => {
    let live = true
    getEventAssessment(eventId).then((d) => live && setData(d)).catch(() => live && setData(null))
    return () => { live = false }
  }, [eventId, stamp])
  if (!data) return null
  const risk = data.risk
  return (
    <section aria-label="Is this likely to be real?" className="mt-4 overflow-hidden rounded-xl border border-gray-200 bg-white">
      <div className="flex flex-wrap items-center justify-between gap-3 bg-slate-50 px-4 py-3">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <h2 className="flex items-center gap-2 text-base font-bold text-gray-900">
            <Sparkles className="h-5 w-5 text-red-600" aria-hidden="true" />Is this likely to be real?
          </h2>
        </div>
        <div className="flex items-center gap-3">
          {risk && (
            <span className={`rounded-full px-3 py-1 text-xs font-bold ${TONE[risk.level] || TONE.Low}`}>
              Risk {risk.score} · {risk.level}
            </span>
          )}
          <button type="button" aria-expanded={open} onClick={() => setOpen((v) => !v)}
            className={`inline-flex items-center gap-1 rounded text-sm font-semibold text-red-700 hover:underline ${FOCUS}`}>
            {open ? 'Hide' : 'Show'}
            <ChevronDown className={`h-4 w-4 transition-transform ${open ? 'rotate-180' : ''}`} aria-hidden="true" />
          </button>
        </div>
      </div>
      {open && (
        <div className="border-t border-gray-100 px-4 pb-4 pt-3">
          <p className="text-sm leading-relaxed text-gray-900">{data.summary}</p>
          {data.drivers?.length > 0 && (
            <div className="mt-3 flex flex-wrap gap-2">
              {data.drivers.map((d) => (
                <span key={d.label} title={d.why} className="rounded-lg bg-gray-50 px-2.5 py-1 text-xs text-gray-900">
                  <b>{d.label}</b> {d.points % 1 ? d.points.toFixed(1) : d.points}/{d.max}
                </span>
              ))}
            </div>
          )}
          <div className="mt-4 grid gap-4 md:grid-cols-3">
            {data.sections.filter((s) => s.points.length).map((s) => (
              <div key={s.title}>
                <h3 className="mb-1 border-b-2 border-red-600 pb-1 text-sm font-bold text-gray-900">{s.title}</h3>
                <ul className="list-disc space-y-1.5 pl-5 text-sm text-gray-900 marker:text-gray-400">
                  {s.points.map((p, i) => <li key={i}>{p}</li>)}
                </ul>
              </div>
            ))}
          </div>
          <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
            <p className="text-xs text-gray-700">Suggested by the system from the risk score, Context Data and other events. You decide.</p>
          </div>
        </div>
      )}
    </section>
  )
}
