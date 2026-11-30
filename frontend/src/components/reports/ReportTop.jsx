import { Activity, AlertTriangle, CalendarDays, ClipboardCheck, Clock, Gauge, MapPin, Smartphone, Sparkles } from 'lucide-react'
import { weekDates } from '../../charts/chartSetup'

// The top of a Monitoring Report summary (KRCS 30 Nov 2026): the headline, white stat cards, grey highlight cards (the
// 'most' facts) and, on Integration Health, a table of the integrations. Used by Monitoring Reports and the Data & AI Admin
// dashboard tabs, so both look the same. s: the report's summary (inShort, cards, highlights, integrations).

const HIGHLIGHT_ICONS = { disease: Activity, place: MapPin, channel: Smartphone, week: CalendarDays, wait: Clock, risk: Gauge,
  task: ClipboardCheck, issue: AlertTriangle }
// integration status in words (a tick for working), never colour alone
const INTEGRATION_STATUS = {
  OK: { label: '✓ Working', cls: 'text-emerald-700' },
  Warning: { label: 'Needs a look', cls: 'text-amber-700' },
  Down: { label: 'Down', cls: 'text-red-700' },
  'Not set up': { label: 'Not set up yet', cls: 'text-gray-700' },
}

function fmtWhen(v) {
  const d = new Date(String(v).replace(' ', 'T'))
  return isNaN(d) ? v : d.toLocaleString('en-GB', { day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' })
}

export default function ReportTop({ s, headline = true }) {
  return (
    <>
    {/* headline, white stat cards, grey highlight cards (the 'most' facts), integration cards on R40, then the charts
        (KRCS 30 Nov 2026) */}
    {headline && s.inShort?.length > 0 && <p className="mb-3 text-lg font-bold text-gray-900">{s.inShort[0]}</p>}
    {s.cards.length > 0 && (
      <div className={`grid grid-cols-2 gap-3 ${s.cards.length >= 4 ? 'lg:grid-cols-4' : 'lg:grid-cols-3'}`}>
        {s.cards.map((c) => (
          <div key={c.key} className="rounded-xl border border-gray-200 bg-white p-4">
            <p className="text-sm text-gray-700">{c.label}</p>
            <p className="mt-1 text-2xl font-bold tabular-nums text-gray-900">{typeof c.value === 'number' ? c.value.toLocaleString() : c.value}</p>
            {c.note && <p className="mt-0.5 text-xs text-gray-700">{c.note}</p>}
          </div>
        ))}
      </div>
    )}
    {s.highlights?.length > 0 && (
      <div className={`mt-3 grid grid-cols-1 gap-3 sm:grid-cols-2 ${s.highlights.length >= 4 ? 'lg:grid-cols-4' : s.highlights.length === 3 ? 'lg:grid-cols-3' : ''}`}>
        {s.highlights.map((h) => {
          const Icon = HIGHLIGHT_ICONS[h.icon] || Sparkles
          return (
            <div key={h.key} className="rounded-xl bg-gray-100 p-4">
              <p className="flex items-center gap-1.5 text-xs text-gray-700"><Icon className="h-3.5 w-3.5" aria-hidden="true" />{h.label}</p>
              <p className="mt-1 break-words text-sm font-bold text-gray-900">{h.value}</p>
              {(h.sub || weekDates(String(h.value).split(' · ')[0])) && (
                <p className={`mt-0.5 break-words text-xs text-gray-600 ${h.subMono ? 'font-mono' : ''}`}>{h.sub || weekDates(String(h.value).split(' · ')[0])}</p>
              )}
            </div>
          )
        })}
      </div>
    )}
    {s.integrations?.length > 0 && (
      <div className="mt-3 overflow-x-auto">
        <table className="w-full border-collapse text-sm">
          <thead>
            <tr className="text-left">
              {['Integration', 'Status', 'Last data received', 'Notes'].map((h) => (
                <th key={h} className="border border-gray-200 bg-gray-50 px-3 py-2 font-bold text-gray-900">{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {s.integrations.map((x) => {
              const st = INTEGRATION_STATUS[x.status] || INTEGRATION_STATUS['Not set up']
              return (
                <tr key={x.name} className="align-top">
                  <td className="whitespace-nowrap border border-gray-200 px-3 py-2.5 font-bold text-gray-900">{x.name}</td>
                  <td className={`whitespace-nowrap border border-gray-200 px-3 py-2.5 font-semibold ${st.cls}`}>{st.label}</td>
                  <td className="whitespace-nowrap border border-gray-200 px-3 py-2.5 text-gray-900">{x.lastData && x.lastData !== 'never' ? fmtWhen(x.lastData) : 'No data yet'}</td>
                  <td className="border border-gray-200 px-3 py-2.5 text-gray-900">{x.note || '—'}</td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
    )}
    <div className="mb-5" />
    </>
  )
}
