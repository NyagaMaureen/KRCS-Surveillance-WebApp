import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { Check, ChevronDown, Minus, Plug, Sparkles } from 'lucide-react'
import { getEventAssessment } from '../../api/frappe'

// "Is this likely to be real?" (Elizabeth, 14 Dec 2026; triangulation 16 Dec 2026): a short box at the top of the event
// page. First, where else the same signal is showing up (CBS, our own reporters, facility counts, EMR later), with a link
// to each event. Then plain sentences. When no disease is chosen yet, diseases to consider from the reported signs.
// Built on the server from data the system holds; it supports the decision, it does not make it.
const FOCUS = 'focus:outline-none focus-visible:ring-2 focus-visible:ring-offset-1 focus-visible:ring-gray-400'
const TONE = {
  'Very high': 'bg-red-600 text-white',
  High: 'bg-red-100 text-red-800',
  Medium: 'bg-amber-100 text-amber-900',
  Low: 'bg-gray-100 text-gray-800',
}
const KIND = {
  confirmed: 'border-green-200 bg-green-50 text-green-800',
  open: 'border-amber-200 bg-amber-50 text-amber-900',
  discarded: 'border-gray-200 bg-gray-50 text-gray-700',
}

function EventLinks({ items }) {
  if (!items?.length) return null
  return (
    <span className="mt-1.5 flex flex-wrap gap-1.5">
      {items.map((i) => (
        <Link key={i.id} to={`/alerts-signals/${encodeURIComponent(i.id)}`} title={i.refs?.length ? i.refs.join(', ') : undefined}
          className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-semibold hover:underline ${KIND[i.kind] || KIND.open} ${FOCUS}`}>
          <span className="font-mono">{i.id}</span>
          <span className="font-normal">{i.status || i.kind}</span>
        </Link>
      ))}
    </span>
  )
}

function LaneIcon({ state }) {
  if (state === 'seen') return <span className="mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-green-600 text-white" aria-label="Seen"><Check className="h-3.5 w-3.5" aria-hidden="true" /></span>
  if (state === 'off') return <span className="mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full border border-dashed border-gray-400 text-gray-500" aria-label="Not connected"><Plug className="h-3 w-3" aria-hidden="true" /></span>
  return <span className="mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-gray-200 text-gray-600" aria-label="Not seen"><Minus className="h-3.5 w-3.5" aria-hidden="true" /></span>
}

export default function EventAssessment({ event, open, onToggle, onShowContext, stamp }) {
  const eventId = event.id
  const [data, setData] = useState(null)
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
        <h2 className="flex items-center gap-2 text-base font-bold text-gray-900">
          <Sparkles className="h-5 w-5 text-red-600" aria-hidden="true" />Is this likely to be real?
        </h2>
        <div className="flex items-center gap-3">
          {risk && (
            <span className={`rounded-full px-3 py-1 text-xs font-bold ${TONE[risk.level] || TONE.Low}`}>
              Risk {risk.score} · {risk.level}
            </span>
          )}
          <button type="button" aria-expanded={open} onClick={onToggle}
            className={`inline-flex items-center gap-1 rounded text-sm font-semibold text-red-700 hover:underline ${FOCUS}`}>
            {open ? 'Hide' : 'Show'}
            <ChevronDown className={`h-4 w-4 transition-transform ${open ? 'rotate-180' : ''}`} aria-hidden="true" />
          </button>
        </div>
      </div>
      {open && (
        <div className="border-t border-gray-100 px-4 pb-4 pt-3">
          <p className="text-sm leading-relaxed text-gray-900">{data.summary}</p>
          {data.driverText && <p className="mt-1 text-xs text-gray-700">{data.driverText}</p>}

          {data.lanes?.length > 0 && (
            <div className="mt-4">
              <h3 className="text-sm font-bold text-gray-900">Is it showing up elsewhere?</h3>
              {data.verdict && <p className="mt-0.5 text-sm text-gray-900">{data.verdict.text}</p>}
              <ul className="mt-2 grid gap-3 md:grid-cols-3">
                {data.lanes.map((l) => (
                  <li key={l.key} className={`flex gap-3 rounded-lg border px-3 py-2.5 ${l.state === 'seen' ? 'border-green-200 bg-green-50/40' : 'border-gray-200'}`}>
                    <LaneIcon state={l.state} />
                    <div className="min-w-0 text-sm text-gray-900">
                      <b>{l.label}</b>
                      <span className={`block ${l.state === 'seen' ? '' : 'text-gray-700'}`}>{l.text}</span>
                      <EventLinks items={l.items} />
                    </div>
                  </li>
                ))}
              </ul>
            </div>
          )}

          {(data.suggestions?.length > 0 || data.noSuggestion) && (
            <div className="mt-4">
              <h3 className="text-sm font-bold text-gray-900">Diseases to consider</h3>
              {data.noSuggestion ? <p className="mt-1 text-sm text-gray-700">{data.noSuggestion}</p> : (
                <ul className="mt-2 divide-y divide-gray-100 rounded-lg border border-gray-200">
                  {data.suggestions.map((s) => (
                    <li key={s.disease} className="px-3 py-2.5 text-sm text-gray-900">
                      <b>{s.name}</b>
                      <span className={`ml-2 rounded-full px-2 py-0.5 text-xs font-semibold ${s.kind === 'matches' ? 'bg-green-100 text-green-800' : 'bg-gray-100 text-gray-800'}`}>
                        {s.kind === 'matches' ? 'Signs match' : 'Possible'}
                      </span>
                      <span className="block">{s.text}</span>
                      <span className="block text-gray-700">{s.where}</span>
                      <EventLinks items={s.items} />
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}

          {data.points?.length > 0 && (
            <div className="mt-4">
              <h3 className="text-sm font-bold text-gray-900">Context for this event</h3>
              <ul className="mt-1.5 list-disc space-y-1.5 pl-5 text-sm text-gray-900 marker:text-gray-400">
                {data.points.map((p, i) => <li key={i}><b>{p.lead}:</b> {p.text}<EventLinks items={p.items} /></li>)}
              </ul>
            </div>
          )}
          <button type="button" onClick={onShowContext}
            className={`mt-3 inline-flex items-center gap-1 rounded text-sm font-semibold text-red-700 hover:underline ${FOCUS}`}>
            Show full context
          </button>
          <p className="mt-3 text-xs text-gray-700">{data.note}</p>
        </div>
      )}
    </section>
  )
}
