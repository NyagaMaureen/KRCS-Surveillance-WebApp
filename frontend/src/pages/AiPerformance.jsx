import { useEffect, useMemo, useState } from 'react'
import { Cpu, BarChart3 } from 'lucide-react'
import '../charts/chartSetup'
import AppShell from '../components/layout/AppShell'
import DownloadMenu from '../components/dashboard/DownloadMenu'
import { Chart } from './MonitoringReports'
import { getAdminTab, getAdminModels, exportCsv } from '../api/frappe'
import { AiScorecard, TargetLine, AiStatCards, Fold } from '../components/ai/AiScorecard'

// AI Performance (KRCS 26 Nov 2026): System settings menu for the System Administrator (and anyone given View AI
// Performance). How often each AI part agreed with what people decided, and the models in use. Plain tables with grid
// lines, black text and bold labels. Data: system_admin.get_tab('R38') and system_admin.get_models.

const FOCUS = 'focus:outline-none focus-visible:ring-2 focus-visible:ring-offset-1 focus-visible:ring-gray-400'
const SELECT = `h-9 rounded-lg border border-gray-200 bg-white px-3 text-sm text-gray-900 ${FOCUS}`
const TH = 'border border-gray-200 bg-gray-50 px-3 py-2 text-left font-bold text-gray-900'
const TD = 'border border-gray-200 px-3 py-2.5 align-top text-gray-900'
const PERIODS = [['4w', 'Last 4 weeks', 28], ['8w', 'Last 8 weeks', 56], ['12w', 'Last 12 weeks', 84], ['6m', 'Last 6 months', 182], ['12m', 'Last 12 months', 364]]
const iso = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`

function range(period) {
  const days = (PERIODS.find((p) => p[0] === period) || PERIODS[0])[2]
  const from = new Date()
  from.setDate(from.getDate() - (days - 1))
  return { from: iso(from), to: iso(new Date()) }
}

function when(v) {
  if (!v) return '—'
  const d = new Date(String(v).replace(' ', 'T'))
  return isNaN(d) ? v : d.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' })
}

export default function AiPerformance() {
  const [period, setPeriod] = useState('4w')
  const [got, setGot] = useState(null)   // {key, tab, models, error} for the period last loaded
  const r = useMemo(() => range(period), [period])
  const label = (PERIODS.find((p) => p[0] === period) || PERIODS[0])[1]
  const key = `${r.from}|${r.to}`

  useEffect(() => {
    let off = false
    Promise.all([getAdminTab('R38', r.from, r.to), getAdminModels(r.from, r.to)])
      .then(([t, m]) => { if (!off) setGot({ key, tab: t, models: m }) })
      .catch((e) => { if (!off) setGot({ key, error: e.message || 'Could not load AI Performance' }) })
    return () => { off = true }
  }, [r.from, r.to, key])

  const current = got?.key === key ? got : null
  const tab = current?.tab
  const models = current?.models
  const error = current?.error || ''
  const s = tab?.summary

  async function download(kind) {
    if (kind === 'pdf') { window.print(); return }
    await exportCsv(`ai-performance-${r.to}.csv`, s?.measures || [], [
      { label: 'AI part', value: (m) => m.part }, { label: 'Measure', value: (m) => m.measure },
      { label: 'Value', value: (m) => (m.value == null ? 'No data yet' : `${m.value}${m.unit || '%'}`) },
      { label: 'Target', value: (m) => m.targetText || '' }, { label: 'Status', value: (m) => m.status || '' }, { label: 'In words', value: (m) => m.plain || '' },
      { label: 'Based on', value: (m) => m.based }, { label: 'How it is measured', value: (m) => m.how },
    ], { page: '/ai-performance', title: 'AI Performance', filters: [{ label: 'Period', value: `${label} (${r.from} to ${r.to})` }] })
  }

  return (
    <AppShell>
      <div className="mb-6 flex flex-wrap items-end justify-between gap-3">
        <div>
          <h2 className="text-xl font-bold text-gray-900">AI Performance</h2>
          <p className="text-sm text-gray-900">How each AI part did against its target. People always make the final decision.</p>
        </div>
        <div className="flex flex-wrap items-center gap-2 print:hidden">
          <label className="text-sm font-bold text-gray-900" htmlFor="ai-period">Period</label>
          <select id="ai-period" className={SELECT} value={period} onChange={(e) => setPeriod(e.target.value)}>
            {PERIODS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
          </select>
          <DownloadMenu formats={['csv', 'pdf']} onPick={download} busy={!s ? 'loading' : ''} />
        </div>
      </div>

      {error ? <p className="rounded-lg border border-red-200 px-4 py-3 text-sm text-red-700">{error}</p> : !s ? (
        <div className="space-y-4">{[0, 1, 2].map((i) => <div key={i} className="h-32 animate-pulse rounded-2xl bg-gray-100" />)}</div>
      ) : (
        <div className="flex flex-col gap-3">
          {/* one row per AI part against its target, then every measure, the models and the charts (KRCS 30 Nov 2026) */}
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <TargetLine measures={s.measures} />
            <span className="text-sm text-gray-900">{tab.period}</span>
          </div>
          <AiStatCards measures={s.measures} />
          <AiScorecard measures={s.measures} />
          <p className="text-xs text-gray-700">Targets are the proposed starting points in the system design, to confirm with the Public Health Specialist. A dash means there is no target. Tap ⓘ to see how a measure is worked out.</p>
          <div className="mt-3 flex flex-col gap-3">
            <AiFolds s={s} models={models?.models} />
          </div>
        </div>
      )}
    </AppShell>
  )
}

// ---------- shared with the Data & AI Admin dashboard's AI Performance tab ----------

export { AiScorecard, TargetLine, AiStatCards, StatusText, MeasuresTable, Fold } from '../components/ai/AiScorecard'

export function ModelsTable({ models }) {
  if (!models?.length) return <p className="text-sm text-gray-900">No model measures yet. They appear when the AI server sends them.</p>
  return (
      <div className="overflow-x-auto">
        <table className="w-full border-collapse text-sm">
          <thead><tr><th className={TH}>Model</th><th className={TH}>Version</th><th className={TH}>Latest measures</th><th className={TH}>Used in the period</th><th className={TH}>Last updated</th></tr></thead>
          <tbody>
            {models.map((m) => (
              <tr key={m.model}>
                <td className={TD}><b>{m.model}</b><span className="block text-xs">{m.source}</span></td>
                <td className={TD}>{m.version || '—'}</td>
                <td className={TD}>
                  {m.measures.length ? m.measures.map((x) => (
                    <span key={x.metric} className="mr-4 inline-block"><b>{x.metric}</b> {x.value}{x.target && <span className="text-gray-700"> (target {x.target})</span>}</span>
                  )) : '—'}
                  {m.note && <span className="block text-xs text-amber-800">{m.note}</span>}
                </td>
                <td className={`${TD} tabular-nums`}>{m.used == null ? '—' : `${m.used.toLocaleString()} predictions`}</td>
                <td className={TD}>{when(m.lastUsed || m.updated)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
  )
}


// below the scorecard: every measure, the models and the charts
export function AiFolds({ s, models }) {
  const charts = s.charts || []
  return (
    <>
      <Fold title="Models in use" icon={Cpu} count={models ? models.length : null}>
        {!models ? <div className="h-20 animate-pulse rounded-lg bg-gray-100" /> : <ModelsTable models={models} />}
      </Fold>
      {charts.length > 0 && (
        <Fold title="Charts" icon={BarChart3} count={charts.length}>
          <div className="grid gap-6 xl:grid-cols-2">
            {charts.map((c) => (
              <div key={c.key}>
                <h4 className="text-sm font-bold text-gray-900">{c.title}</h4>
                {c.note && <p className="mt-0.5 text-xs text-gray-900">{c.note}</p>}
                <div className="relative mt-2" style={{ height: c.type === 'hbar' ? Math.max(240, c.labels.length * 34) : 260 }}><Chart chart={c} /></div>
              </div>
            ))}
          </div>
        </Fold>
      )}
    </>
  )
}
