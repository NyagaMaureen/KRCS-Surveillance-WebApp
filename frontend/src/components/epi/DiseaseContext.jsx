import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { getDiseaseContext } from '../../api/frappe'
import { Sentences, Shows, MarksKey, TH, TD } from '../context/ContextPanel'
import { FOCUS } from './TrendChart'

// Epi Trends: where the trend is being seen (data triangulation) and what rainfall, water and sanitation, holidays and
// population mean for this disease, as short sentences per sub-county, with the next step. Same fixed rules as the event page (surveillance/context.py). (KRCS 16 Dec 2026)
const total = (a) => (a || []).reduce((x, v) => x + (v || 0), 0)
const cases = (n) => `${n.toLocaleString()} case${n === 1 ? '' : 's'}`
const join = (parts) => (parts.length > 1 ? `${parts.slice(0, -1).join(', ')} and ${parts[parts.length - 1]}` : parts[0] || '')
const KIND = {
  confirmed: 'border-green-200 bg-green-50 text-green-800',
  open: 'border-amber-200 bg-amber-50 text-amber-900',
  discarded: 'border-gray-200 bg-gray-50 text-gray-700',
}

// "Seen by 2 of 3 sources" from the numbers already on the page, plus the Review Queue events behind the trend
export function Triangulation({ item, emrConnected }) {
  const c = item.community?.bySource || {}, f = item.facility?.bySource || {}
  const cbs = total(c.CBS)
  const channels = [['Mobile', c.Mobile], ['WhatsApp', c.WhatsApp], ['Web', c.Web]].map(([k, a]) => [k, total(a)]).filter(([, n]) => n)
  const reports = channels.reduce((a, [, n]) => a + n, 0)
  const facility = total(f.IDSR) + total(f.EMR)
  const lanes = [
    { key: 'USSD', n: cbs, text: `USSD (${cases(cbs)})` },
    { key: 'Case Reports', n: reports, text: `Case Reports (${cases(reports)}${channels.length > 1 ? `: ${channels.map(([k, n]) => `${k} ${n}`).join(', ')}` : channels.length === 1 ? `, ${channels[0][0]}` : ''})` },
    { key: 'facility records', n: facility, text: `facility records (${cases(facility)})` },
  ]
  const seen = lanes.filter((l) => l.n), unseen = lanes.filter((l) => !l.n)
  const ev = item.events || { total: 0, items: [] }
  const words = [['confirmed', 'confirmed'], ['open', 'still open'], ['discarded', 'discarded']].filter(([k]) => ev[k]).map(([k, w]) => `${ev[k]} ${w}`)
  return (
    <div className="mt-3 text-sm text-gray-900">
      <p>
        <b>{seen.length ? `Seen by ${seen.length} of ${lanes.length} sources in this period: ${join(seen.map((l) => l.text))}.` : 'Not seen by any source in this period.'}</b>
        {unseen.length > 0 && seen.length > 0 ? ` Not seen in ${join(unseen.map((l) => l.key))}.` : ''}
        {!facility ? ' Facility data arrives weekly and late, so a gap there does not rule it out.' : ''}
        {!emrConnected ? ' Facility records are the weekly MOH 505 files for now; EMR visits will be added once connected.' : ''}
      </p>
      <p className="mt-1">
        {ev.total
          ? `${ev.total} event${ev.total === 1 ? '' : 's'} for this disease in the Review Queue in this period${words.length ? ` (${words.join(', ')})` : ''}.`
          : 'No events for this disease in the Review Queue in this period.'}
      </p>
      {ev.items?.length > 0 && (
        <span className="mt-1.5 flex flex-wrap gap-1.5">
          {ev.items.map((i) => (
            <Link key={i.id} to={`/alerts-signals/${encodeURIComponent(i.id)}`}
              className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-semibold hover:underline ${KIND[i.kind] || KIND.open} ${FOCUS}`}>
              <span className="font-mono">{i.id}</span><span className="font-normal">{i.status}</span>
            </Link>
          ))}
        </span>
      )}
    </div>
  )
}

// one sub-county as sentences: what stands out, then the next step
function PlaceSentences({ place }) {
  return (
    <div className="rounded-lg border border-gray-200 p-3">
      <h4 className="text-sm font-bold text-gray-900">{place.subCountyName}</h4>
      <Sentences rows={place.rows} />
    </div>
  )
}

export default function DiseaseContext({ item, emrConnected, disease, subCounty, risePlaces = [], startOpen }) {
  const [open, setOpen] = useState(!!startOpen)
  const [data, setData] = useState(null)
  const [error, setError] = useState('')

  useEffect(() => {
    if (!open || !disease || disease === 'unclassified-illness') return
    let cancelled = false
    setData(null)
    getDiseaseContext(disease, subCounty || risePlaces.join('|'))
      .then((d) => { if (!cancelled) { setData(d); setError('') } })
      .catch((e) => { if (!cancelled) setError(e.message || 'Could not load context') })
    return () => { cancelled = true }
  }, [open, disease, subCounty, risePlaces.join('|')])   // eslint-disable-line react-hooks/exhaustive-deps

  if (!disease || disease === 'unclassified-illness') return null
  if (!open) {
    return (
      <button type="button" onClick={() => setOpen(true)} className={`mt-4 rounded text-sm font-semibold text-gray-900 underline underline-offset-2 ${FOCUS}`}>
        Show context (where it is seen, rainfall, water and sanitation, holidays, population)
      </button>
    )
  }
  const places = data?.places || []
  const compact = places.slice(0, subCounty || risePlaces.length ? 6 : 3)
  const marks = [...new Set(places.flatMap((p) => p.rows.map((r) => r.mark)))]
  return (
    <div className="mt-5 border-t border-gray-200 pt-4">
      <div className="flex items-start justify-between gap-3">
        <div>
          <h3 className="text-[15px] font-bold text-gray-900">Context for {data?.diseaseName || item?.name || 'this disease'}</h3>
          <p className="mt-0.5 text-sm text-gray-900">
            {subCounty ? 'This sub-county.'
              : risePlaces.length ? `Where a rise was flagged in this period. To see another sub-county, choose it in the list at the top.`
              : 'No rise was flagged in this period, so the sub-counties in your area are shown.'}
            {data?.notShown ? ` ${data.notShown}` : ''}
          </p>
        </div>
        {!startOpen && <button type="button" onClick={() => setOpen(false)} className={`shrink-0 rounded text-sm text-gray-700 underline underline-offset-2 ${FOCUS}`}>Hide</button>}
      </div>
      {item && <Triangulation item={item} emrConnected={emrConnected} />}
      {error ? <p className="mt-2 text-sm text-red-700">{error}</p>
        : !data ? <p className="mt-2 text-sm text-gray-600">Loading context…</p>
        : !places.length ? <p className="mt-2 text-sm text-gray-900">No sub-counties in your area to show.</p>
        : (
          <>
            <div className="mt-3 grid gap-3 md:grid-cols-2 xl:grid-cols-3">
              {compact.map((p) => <PlaceSentences key={p.subCounty} place={p} />)}
            </div>
          </>
        )}
    </div>
  )
}
