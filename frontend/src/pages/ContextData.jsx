import { useState, useEffect, useMemo, useCallback } from 'react'
import { useSearchParams } from 'react-router-dom'
import { Bar } from 'react-chartjs-2'
import { Droplets, Users, CloudRain, Plus, X, Loader2, Trash2, RefreshCw, XCircle, Info, CalendarDays } from 'lucide-react'
import AppShell from '../components/layout/AppShell'
import { CHART_FONT } from '../charts/chartSetup'
import {
  getSubCounties, getContextOptions, getWashAssessments, saveWashAssessment, getPopulationFigures,
  savePopulationFigure, getHolidays, getHolidayReminders, saveHoliday, deleteContextRecord, getWeatherStatus, getWeatherSeries, refreshWeather, getAreaContext,
} from '../api/frappe'
import { Dot, TH, TD } from '../components/context/ContextPanel'

const TABS = [
  { key: 'overview', label: 'Overview', icon: Info },
  { key: 'wash', label: 'WASH assessments', icon: Droplets },
  { key: 'population', label: 'Population', icon: Users },
  { key: 'holidays', label: 'Holidays', icon: CalendarDays },
  { key: 'weather', label: 'Weather', icon: CloudRain },
]
const field = 'w-full bg-white border border-gray-200 rounded-lg px-3.5 py-2.5 text-sm focus:outline-none focus:ring-2 focus:ring-red-500/20 focus:border-red-500'
const label = 'block text-sm font-medium text-gray-700 mb-1.5'
const todayIso = () => new Date().toISOString().slice(0, 10)

function fmtDate(v) {
  if (!v) return '—'
  const d = new Date(String(v).slice(0, 10))
  return isNaN(d) ? '—' : d.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' })
}

export default function ContextData() {
  const [params, setParams] = useSearchParams()
  const tab = TABS.some((t) => t.key === params.get('tab')) ? params.get('tab') : 'overview'
  const [subCounties, setSubCounties] = useState([])
  const [options, setOptions] = useState(null)

  useEffect(() => {
    getSubCounties('').then(setSubCounties).catch(() => setSubCounties([]))
    getContextOptions().then(setOptions).catch(() => setOptions(null))
  }, [])

  return (
    <AppShell>
      <div className="mb-6">
        <h2 className="text-xl font-bold text-brand-navy">Context Data</h2>
        <p className="text-sm text-gray-400">Weather, population, WASH conditions and holidays per sub-county. Shown to officers as background on alerts; never used by the alert engine.</p>
      </div>

      <div className="flex w-full gap-1 bg-white border border-gray-100 rounded-2xl p-1.5 mb-6 overflow-x-auto">
        {TABS.map((t) => (
          <div key={t.key} className="flex flex-1 justify-center">
            <button onClick={() => setParams({ tab: t.key })}
              className={['flex items-center justify-center gap-2 px-4 py-2 rounded-full text-sm font-medium transition-colors whitespace-nowrap',
                tab === t.key ? 'bg-red-600 text-white' : 'text-gray-900 hover:bg-gray-50'].join(' ')}>
              <t.icon className="w-4 h-4" /> {t.label}
            </button>
          </div>
        ))}
      </div>

      {tab === 'overview' && <OverviewTab />}
      {tab === 'wash' && <WashTab subCounties={subCounties} options={options} />}
      {tab === 'population' && <PopulationTab subCounties={subCounties} options={options} />}
      {tab === 'holidays' && <HolidaysTab subCounties={subCounties} options={options} />}
      {tab === 'weather' && <WeatherTab canManage={!!options?.canManage} />}
    </AppShell>
  )
}

/* ---------------- Overview: current conditions per sub-county ---------------- */

function OverviewTab() {
  const [rows, setRows] = useState(null)
  useEffect(() => { getAreaContext().then(setRows).catch(() => setRows([])) }, [])
  return (
    <div className="bg-white rounded-2xl border border-gray-200 p-5 sm:p-6">
      <h3 className="text-base font-bold text-gray-900">Current conditions</h3>
      <p className="text-sm text-gray-900 mt-0.5 mb-4">Each sub-county in your area. "Diseases to watch" lists the diseases these conditions are known to favour. Open an event or Epi Trends to see what to check next for one disease.</p>
      {rows === null ? (
        <p className="text-sm text-gray-600">Loading…</p>
      ) : !rows.length ? (
        <p className="text-sm text-gray-900">No sub-counties in your area yet.</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[900px] border-collapse border border-gray-200 text-sm">
            <thead>
              <tr>
                {['Sub-county', 'Rainfall, last 4 weeks', 'Temperature, last 7 days', 'Water and sanitation', 'Population', 'Diseases to watch'].map((h) => (
                  <th key={h} className={TH}>{h}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((c) => <OverviewRow key={c.subCounty} c={c} />)}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}

function OverviewRow({ c }) {
  const w = c.weather, p = c.population, wash = c.wash
  const poor = wash ? wash.items.filter((i) => i.rating === 'poor') : []
  return (
    <tr>
      <td className={`${TD} font-bold`}>{c.subCountyName}<div className="text-xs font-normal text-gray-600">{c.county}</div></td>
      <td className={TD}>
        {w ? (<>
          <b>{w.headline}</b>{w.usualMm != null && w.level !== 'dry' ? ` (${w.rainfallMm} mm, usual ${w.usualMm} mm)` : w.usualMm == null ? ' in the last 4 weeks; no earlier years to compare yet' : ''}
          <div className="text-xs text-gray-600">Up to {fmtDate(w.lastDate)}</div>
        </>) : <><Dot mark="check" />No weather data yet</>}
      </td>
      <td className={TD}>
        {w && w.last7TempC != null ? <>{w.last7TempC}°C average{w.maxTempC != null ? `, ${w.maxTempC}°C highest in 4 weeks` : ''}</> : '—'}
      </td>
      <td className={TD}>
        {wash ? (<>
          {poor.length ? <><b>{poor.length} of 5 poor</b>: {poor.map((i) => i.value.toLowerCase()).join(', ')}</> : 'None poor'}
          <div className="text-xs text-gray-600">{fmtDate(wash.date)}{wash.site ? `, ${wash.site}` : ''}{wash.stale ? <b> · {Math.round(wash.ageDays / 30)} months old</b> : ''}</div>
        </>) : <><Dot mark="check" />No assessment recorded</>}
      </td>
      <td className={TD}>
        {p ? (<>
          {p.population.toLocaleString()}
          <div className="text-xs text-gray-600">{p.source}, {fmtDate(p.asOf)}{p.stale ? <b> · over a year old</b> : ''}</div>
        </>) : <><Dot mark="check" />No figure recorded</>}
      </td>
      <td className={TD}>
        {c.watch?.length ? c.watch.map((g) => (
          <div key={g.reason} className="mb-1 last:mb-0"><b>{g.reason[0].toUpperCase() + g.reason.slice(1)}:</b> {g.diseases.join(', ')}</div>
        )) : !w && !wash ? 'Not enough data to say' : 'Nothing stands out'}
      </td>
    </tr>
  )
}

function SubCountyFilter({ subCounties, value, onChange }) {
  return (
    <select value={value} onChange={(e) => onChange(e.target.value)} className="border border-gray-200 rounded-lg px-3 py-2 text-sm text-gray-600 bg-gray-50">
      <option value="">All sub-counties</option>
      {subCounties.map((s) => <option key={s.name} value={s.name}>{s.sub_county_name} · {s.county}</option>)}
    </select>
  )
}

function Modal({ title, subtitle, icon: Icon, onClose, children, footer }) {
  useEffect(() => {
    const onKey = (e) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])
  return (
    <div className="fixed inset-0 bg-black/50 flex items-center justify-center z-50 p-4" onClick={(e) => { if (e.target === e.currentTarget) onClose() }}>
      <div className="bg-white rounded-2xl w-full max-w-2xl shadow-xl overflow-hidden flex flex-col max-h-[90vh]">
        <div className="flex items-start justify-between px-6 py-4 border-b border-gray-100">
          <div className="flex items-center gap-3">
            <div className="w-10 h-10 rounded-full bg-red-50 flex items-center justify-center"><Icon className="w-5 h-5 text-red-700" /></div>
            <div><h3 className="font-bold text-gray-900">{title}</h3><p className="text-xs text-gray-400">{subtitle}</p></div>
          </div>
          <button onClick={onClose} className="text-gray-400 hover:text-gray-700"><X className="w-5 h-5" /></button>
        </div>
        <div className="px-6 py-5 overflow-y-auto">{children}</div>
        <div className="flex justify-end gap-3 px-6 py-4 bg-gray-50 border-t border-gray-100">{footer}</div>
      </div>
    </div>
  )
}

function ErrorNote({ children }) {
  return <div className="flex items-start gap-2 border rounded-lg px-3 py-2 text-xs bg-red-50 border-red-200 text-red-700 mt-4"><XCircle className="w-4 h-4 shrink-0 mt-0.5" /><div>{children}</div></div>
}

/* ---------------- WASH ---------------- */

function WashTab({ subCounties, options }) {
  const [filter, setFilter] = useState('')
  const [rows, setRows] = useState([])
  const [loading, setLoading] = useState(true)
  const [adding, setAdding] = useState(false)
  const canManage = !!options?.canManage

  const load = useCallback(() => {
    setLoading(true)
    getWashAssessments(filter).then(setRows).catch(() => setRows([])).finally(() => setLoading(false))
  }, [filter])
  useEffect(load, [load])

  async function remove(r) {
    if (!confirm(`Delete the ${fmtDate(r.assessment_date)} assessment for ${r.sub_county_name}? Use this only for mistakes.`)) return
    await deleteContextRecord('Camp WASH Assessment', r.name)
    load()
  }

  const keys = options ? Object.keys(options.wash) : []

  return (
    <div className="bg-white rounded-2xl border border-gray-200 overflow-hidden">
      <div className="flex items-center justify-between gap-4 px-5 py-4 border-b border-gray-100 flex-wrap">
        <div>
          <h3 className="text-base font-semibold text-gray-900">WASH assessments</h3>
          <p className="text-xs text-gray-400">Each assessment is kept as history. Officers see the latest one for the area.</p>
        </div>
        <div className="flex items-center gap-2">
          <SubCountyFilter subCounties={subCounties} value={filter} onChange={setFilter} />
          {canManage && (
            <button onClick={() => setAdding(true)} className="bg-red-600 hover:bg-red-700 text-white rounded-lg px-4 py-2 text-sm font-semibold flex items-center gap-2">
              <Plus className="w-4 h-4" /> New assessment
            </button>
          )}
        </div>
      </div>
      <div className="divide-y divide-gray-50">
        {loading ? <p className="px-5 py-10 text-center text-sm text-gray-400">Loading…</p>
          : !rows.length ? <p className="px-5 py-10 text-center text-sm text-gray-400">No assessments yet.</p>
          : rows.map((r) => (
            <div key={r.name} className="px-5 py-4 flex items-start gap-4">
              <div className="w-40 shrink-0">
                <div className="text-sm font-semibold text-gray-900">{r.sub_county_name}</div>
                <div className="text-xs text-gray-400">{fmtDate(r.assessment_date)}{r.site_name ? ` · ${r.site_name}` : ''}</div>
                <div className="text-[11px] text-gray-400">{r.assessed_by || ''}</div>
              </div>
              <div className="flex-1 min-w-0">
                <table className="w-full border-collapse border border-gray-200 text-sm">
                  <tbody>
                    {keys.filter((k) => r[k]).map((k) => (
                      <tr key={k}>
                        <td className="w-48 border border-gray-200 px-3 py-1.5 font-bold text-gray-900">{options.washLabels[k]}</td>
                        <td className="border border-gray-200 px-3 py-1.5 text-gray-900">{r[k]}</td>
                        <td className={['w-20 border border-gray-200 px-3 py-1.5 capitalize', r.ratings[k] === 'poor' ? 'font-bold text-red-700' : 'text-gray-900'].join(' ')}>{r.ratings[k] || ''}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                {r.narrative_notes && <p className="text-sm text-gray-900 mt-2">{r.narrative_notes}</p>}
              </div>
              {canManage && <button onClick={() => remove(r)} className="text-gray-300 hover:text-red-700" title="Delete (mistakes only)"><Trash2 className="w-4 h-4" /></button>}
            </div>
          ))}
      </div>
      {adding && <WashModal subCounties={subCounties} options={options} defaultSubCounty={filter}
        onClose={() => setAdding(false)} onSaved={() => { setAdding(false); load() }} />}
    </div>
  )
}

function WashModal({ subCounties, options, defaultSubCounty, onClose, onSaved }) {
  const [form, setForm] = useState({ sub_county: defaultSubCounty || '', assessment_date: todayIso(), site_name: '', narrative_notes: '',
    ...Object.fromEntries(Object.keys(options.wash).map((k) => [k, ''])) })
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')

  async function save() {
    setError('')
    if (!form.sub_county || !form.assessment_date) { setError('Sub-county and assessment date are required.'); return }
    if (!Object.keys(options.wash).some((k) => form[k])) { setError('Fill in at least one indicator.'); return }
    setSaving(true)
    try { await saveWashAssessment(form); onSaved() } catch (e) { setError(e.message || 'Could not save.') } finally { setSaving(false) }
  }

  return (
    <Modal title="New WASH assessment" subtitle="Saved as a new dated record; earlier assessments stay as history" icon={Droplets} onClose={onClose}
      footer={<>
        <button onClick={onClose} className="border border-gray-200 bg-white rounded-lg px-5 py-2.5 text-sm font-semibold">Cancel</button>
        <button onClick={save} disabled={saving} className="bg-red-600 hover:bg-red-700 text-white rounded-lg px-5 py-2.5 text-sm font-semibold flex items-center gap-2 disabled:opacity-60">
          {saving && <Loader2 className="w-4 h-4 animate-spin" />} Save assessment
        </button>
      </>}>
      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        <div>
          <label className={label}>Sub-county <span className="text-red-700">*</span></label>
          <select value={form.sub_county} onChange={(e) => setForm({ ...form, sub_county: e.target.value })} className={field}>
            <option value="">Select a sub-county</option>
            {subCounties.map((s) => <option key={s.name} value={s.name}>{s.sub_county_name} · {s.county}</option>)}
          </select>
        </div>
        <div>
          <label className={label}>Assessment date <span className="text-red-700">*</span></label>
          <input type="date" max={todayIso()} value={form.assessment_date} onChange={(e) => setForm({ ...form, assessment_date: e.target.value })} className={field} />
        </div>
        <div className="md:col-span-2">
          <label className={label}>Camp / site <span className="font-normal text-gray-400">(optional)</span></label>
          <input value={form.site_name} onChange={(e) => setForm({ ...form, site_name: e.target.value })} className={field} placeholder="e.g. Ifo, Kalobeyei Village 2" />
        </div>
        {Object.entries(options.wash).map(([k, opts]) => (
          <div key={k}>
            <label className={label}>{options.washLabels[k]}</label>
            <select value={form[k]} onChange={(e) => setForm({ ...form, [k]: e.target.value })} className={field}>
              <option value="">Not assessed</option>
              {opts.map((o) => <option key={o} value={o}>{o}</option>)}
            </select>
          </div>
        ))}
        <div className="md:col-span-2">
          <label className={label}>Notes <span className="font-normal text-gray-400">(optional)</span></label>
          <textarea rows={3} value={form.narrative_notes} onChange={(e) => setForm({ ...form, narrative_notes: e.target.value })} className={field}
            placeholder="Observations only. No names or personal details." />
        </div>
      </div>
      {error && <ErrorNote>{error}</ErrorNote>}
    </Modal>
  )
}

/* ---------------- Population ---------------- */

function PopulationTab({ subCounties, options }) {
  const [filter, setFilter] = useState('')
  const [rows, setRows] = useState([])
  const [loading, setLoading] = useState(true)
  const [adding, setAdding] = useState(false)
  const canManage = !!options?.canManage

  const load = useCallback(() => {
    setLoading(true)
    getPopulationFigures(filter).then(setRows).catch(() => setRows([])).finally(() => setLoading(false))
  }, [filter])
  useEffect(load, [load])

  async function remove(r) {
    if (!confirm(`Delete the ${fmtDate(r.reporting_period)} figure for ${r.sub_county_name}? Use this only for mistakes.`)) return
    await deleteContextRecord('Population Bulletin Import', r.name)
    load()
  }

  return (
    <div className="bg-white rounded-2xl border border-gray-200 overflow-hidden">
      <div className="flex items-center justify-between gap-4 px-5 py-4 border-b border-gray-100 flex-wrap">
        <div>
          <h3 className="text-base font-semibold text-gray-900">Population figures</h3>
          <p className="text-xs text-gray-400">From published bulletins (UNHCR, IOM, KNBS). The latest figure is used for cases per 10,000 people.</p>
        </div>
        <div className="flex items-center gap-2">
          <SubCountyFilter subCounties={subCounties} value={filter} onChange={setFilter} />
          {canManage && (
            <button onClick={() => setAdding(true)} className="bg-red-600 hover:bg-red-700 text-white rounded-lg px-4 py-2 text-sm font-semibold flex items-center gap-2">
              <Plus className="w-4 h-4" /> Add figure
            </button>
          )}
        </div>
      </div>
      <table className="w-full text-sm">
        <thead>
          <tr className="text-left text-gray-400 text-xs bg-gray-50 border-b border-gray-100">
            <th className="px-5 py-3 font-medium">Sub-county</th>
            <th className="px-5 py-3 font-medium">As of</th>
            <th className="px-5 py-3 font-medium text-right">Population</th>
            <th className="px-5 py-3 font-medium">Source</th>
            <th className="px-5 py-3 font-medium">Entered</th>
            <th className="px-5 py-3"></th>
          </tr>
        </thead>
        <tbody>
          {loading ? <tr><td colSpan={6} className="px-5 py-10 text-center text-gray-400">Loading…</td></tr>
            : !rows.length ? <tr><td colSpan={6} className="px-5 py-10 text-center text-gray-400">No population figures yet.</td></tr>
            : rows.map((r) => (
              <tr key={r.name} className="border-b border-gray-50">
                <td className="px-5 py-3 text-gray-900">{r.sub_county_name}{r.site_name && <div className="text-xs text-gray-400">{r.site_name}</div>}</td>
                <td className="px-5 py-3 text-gray-700">{fmtDate(r.reporting_period)}</td>
                <td className="px-5 py-3 text-right font-semibold text-gray-900">{Number(r.population_count).toLocaleString()}</td>
                <td className="px-5 py-3 text-gray-700">{r.source}{r.bulletin_reference && <div className="text-xs text-gray-400 truncate max-w-[220px]" title={r.bulletin_reference}>{r.bulletin_reference}</div>}</td>
                <td className="px-5 py-3 text-gray-500 text-xs">{fmtDate(r.import_date)}<div>{r.entered_by || ''}</div></td>
                <td className="px-5 py-3 text-right">{canManage && <button onClick={() => remove(r)} className="text-gray-300 hover:text-red-700" title="Delete (mistakes only)"><Trash2 className="w-4 h-4" /></button>}</td>
              </tr>
            ))}
        </tbody>
      </table>
      {adding && <PopulationModal subCounties={subCounties} sources={options.populationSources} defaultSubCounty={filter}
        onClose={() => setAdding(false)} onSaved={() => { setAdding(false); load() }} />}
    </div>
  )
}

function PopulationModal({ subCounties, sources, defaultSubCounty, onClose, onSaved }) {
  const [form, setForm] = useState({ sub_county: defaultSubCounty || '', reporting_period: todayIso(), population_count: '',
    source: sources[0] || '', bulletin_reference: '', site_name: '' })
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')

  async function save() {
    setError('')
    if (!form.sub_county || !form.reporting_period || !form.population_count || !form.source) { setError('Sub-county, date, population and source are required.'); return }
    if (!(Number(form.population_count) > 0)) { setError('Population must be a positive number.'); return }
    setSaving(true)
    try { await savePopulationFigure(form); onSaved() } catch (e) { setError(e.message || 'Could not save.') } finally { setSaving(false) }
  }

  return (
    <Modal title="Add population figure" subtitle="From a published bulletin; saved as a new record" icon={Users} onClose={onClose}
      footer={<>
        <button onClick={onClose} className="border border-gray-200 bg-white rounded-lg px-5 py-2.5 text-sm font-semibold">Cancel</button>
        <button onClick={save} disabled={saving} className="bg-red-600 hover:bg-red-700 text-white rounded-lg px-5 py-2.5 text-sm font-semibold flex items-center gap-2 disabled:opacity-60">
          {saving && <Loader2 className="w-4 h-4 animate-spin" />} Save figure
        </button>
      </>}>
      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        <div>
          <label className={label}>Sub-county <span className="text-red-700">*</span></label>
          <select value={form.sub_county} onChange={(e) => setForm({ ...form, sub_county: e.target.value })} className={field}>
            <option value="">Select a sub-county</option>
            {subCounties.map((s) => <option key={s.name} value={s.name}>{s.sub_county_name} · {s.county}</option>)}
          </select>
        </div>
        <div>
          <label className={label}>Figures as of <span className="text-red-700">*</span></label>
          <input type="date" value={form.reporting_period} onChange={(e) => setForm({ ...form, reporting_period: e.target.value })} className={field} />
        </div>
        <div>
          <label className={label}>Population <span className="text-red-700">*</span></label>
          <input type="number" min="1" value={form.population_count} onChange={(e) => setForm({ ...form, population_count: e.target.value })} className={field} placeholder="e.g. 382000" />
        </div>
        <div>
          <label className={label}>Source <span className="text-red-700">*</span></label>
          <select value={form.source} onChange={(e) => setForm({ ...form, source: e.target.value })} className={field}>
            {sources.map((s) => <option key={s} value={s}>{s}</option>)}
          </select>
        </div>
        <div>
          <label className={label}>Camp / site <span className="font-normal text-gray-400">(optional)</span></label>
          <input value={form.site_name} onChange={(e) => setForm({ ...form, site_name: e.target.value })} className={field} placeholder="Leave empty for the whole sub-county" />
        </div>
        <div>
          <label className={label}>Bulletin reference / link</label>
          <input value={form.bulletin_reference} onChange={(e) => setForm({ ...form, bulletin_reference: e.target.value })} className={field} placeholder="e.g. UNHCR Kenya stats, 30 Sep 2026" />
        </div>
      </div>
      {error && <ErrorNote>{error}</ErrorNote>}
    </Modal>
  )
}

/* ---------------- Holidays ---------------- */

function HolidaysTab({ subCounties, options }) {
  const [rows, setRows] = useState([])
  const [loading, setLoading] = useState(true)
  const [adding, setAdding] = useState(null)   // null = closed, {} = blank form, {…} = prefilled from a reminder
  const [reminders, setReminders] = useState([])
  const canManage = !!options?.canManage

  const load = useCallback(() => {
    setLoading(true)
    getHolidays().then(setRows).catch(() => setRows([])).finally(() => setLoading(false))
    getHolidayReminders().then(setReminders).catch(() => setReminders([]))
  }, [])
  useEffect(load, [load])

  async function remove(r) {
    if (!confirm(`Delete ${r.holiday_name}? It will stop showing in decision support.`)) return
    await deleteContextRecord('Context Holiday', r.name)
    load()
  }

  return (
    <div className="bg-white rounded-2xl border border-gray-200 overflow-hidden">
      <div className="flex items-center justify-between gap-4 px-5 py-4 border-b border-gray-100 flex-wrap">
        <div>
          <h3 className="text-base font-semibold text-gray-900">Holidays and gatherings</h3>
          <p className="text-xs text-gray-400">Shown in the context table next to alerts and events from two weeks before until a week after. Good Friday and Easter Monday are worked out every year. Add the ones set by the moon or an announcement (Eid, Ramadan, Diwali) each year once the date is known.</p>
        </div>
        {canManage && (
          <button onClick={() => setAdding({})} className="bg-red-600 hover:bg-red-700 text-white rounded-lg px-4 py-2 text-sm font-semibold flex items-center gap-2">
            <Plus className="w-4 h-4" /> Add holiday
          </button>
        )}
      </div>
      {reminders.length > 0 && (
        <div className="px-5 py-3 bg-amber-50 border-b border-amber-100 text-sm text-amber-900">
          <b>Dates to add</b>
          {reminders.map((r) => (
            <div key={`${r.holiday_name}-${r.sub_county}`} className="flex items-center justify-between gap-3 mt-1.5 flex-wrap">
              <span>No {r.holiday_name} date is set for {r.year} yet. Last one was {fmtDate(r.last_date)}.</span>
              {canManage && (
                <button onClick={() => setAdding({ holiday_name: r.holiday_name, holiday_type: r.holiday_type, expected_effect: r.expected_effect, sub_county: r.sub_county })}
                  className="text-amber-900 font-semibold underline">Add {r.year} date</button>
              )}
            </div>
          ))}
        </div>
      )}
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead>
            <tr className="text-left text-gray-400 text-xs bg-gray-50 border-b border-gray-100">
              <th className="px-5 py-3 font-medium">Holiday</th>
              <th className="px-5 py-3 font-medium">Date</th>
              <th className="px-5 py-3 font-medium">Where</th>
              <th className="px-5 py-3 font-medium">What to expect</th>
              <th className="px-5 py-3"></th>
            </tr>
          </thead>
          <tbody>
            {loading ? <tr><td colSpan={5} className="px-5 py-10 text-center text-gray-400">Loading…</td></tr>
              : !rows.length ? <tr><td colSpan={5} className="px-5 py-10 text-center text-gray-400">No holidays yet.</td></tr>
              : rows.map((r) => (
                <tr key={r.name} className="border-b border-gray-50">
                  <td className="px-5 py-3 text-gray-900 font-medium">{r.holiday_name}<div className="text-xs text-gray-400">{r.holiday_type}</div></td>
                  <td className="px-5 py-3 text-gray-700">
                    {r.follows_easter ? <>{r.easter_offset === 0 ? 'Easter Sunday' : `${Math.abs(r.easter_offset)} day${Math.abs(r.easter_offset) === 1 ? '' : 's'} ${r.easter_offset < 0 ? 'before' : 'after'} Easter`}, every year{r.next_date && <div className="text-xs text-gray-400">Next: {fmtDate(r.next_date)}</div>}</>
                    : r.repeats_yearly ? `${fmtDate(r.from_date).replace(/ \d{4}$/, '')}${r.to_date ? ` to ${fmtDate(r.to_date).replace(/ \d{4}$/, '')}` : ''}, every year`
                      : `${fmtDate(r.from_date)}${r.to_date ? ` to ${fmtDate(r.to_date)}` : ''}`}
                  </td>
                  <td className="px-5 py-3 text-gray-700">{r.sub_county_name || 'Everywhere'}</td>
                  <td className="px-5 py-3 text-gray-700">{r.expected_effect}{r.notes && <div className="text-xs text-gray-400 max-w-[260px]">{r.notes}</div>}</td>
                  <td className="px-5 py-3 text-right">{canManage && <button onClick={() => remove(r)} className="text-gray-300 hover:text-red-700" title="Delete"><Trash2 className="w-4 h-4" /></button>}</td>
                </tr>
              ))}
          </tbody>
        </table>
      </div>
      {adding && <HolidayModal initial={adding} subCounties={subCounties} options={options} onClose={() => setAdding(null)} onSaved={() => { setAdding(null); load() }} />}
    </div>
  )
}

function HolidayModal({ initial = {}, subCounties, options, onClose, onSaved }) {
  const [form, setForm] = useState({ holiday_name: '', holiday_type: options?.holidayTypes?.[0] || 'Public holiday', from_date: todayIso(), to_date: '',
    repeats_yearly: false, sub_county: '', expected_effect: options?.holidayEffects?.[0] || 'Gatherings, travel and fewer reports', notes: '', ...initial })
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')

  async function save() {
    setError('')
    if (!form.holiday_name.trim() || !form.from_date) { setError('Name and start date are required.'); return }
    if (form.to_date && form.to_date < form.from_date) { setError('The end date cannot be before the start date.'); return }
    setSaving(true)
    try { await saveHoliday({ ...form, repeats_yearly: form.repeats_yearly ? 1 : 0 }); onSaved() } catch (e) { setError(e.message || 'Could not save.') } finally { setSaving(false) }
  }

  return (
    <Modal title="Add holiday" subtitle="Shown to officers as context near this date" icon={CalendarDays} onClose={onClose}
      footer={<>
        <button onClick={onClose} className="border border-gray-200 bg-white rounded-lg px-5 py-2.5 text-sm font-semibold">Cancel</button>
        <button onClick={save} disabled={saving} className="bg-red-600 hover:bg-red-700 text-white rounded-lg px-5 py-2.5 text-sm font-semibold flex items-center gap-2 disabled:opacity-60">
          {saving && <Loader2 className="w-4 h-4 animate-spin" />} Save holiday
        </button>
      </>}>
      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        <div>
          <label className={label}>Name <span className="text-red-700">*</span></label>
          <input value={form.holiday_name} onChange={(e) => setForm({ ...form, holiday_name: e.target.value })} className={field} placeholder="e.g. Eid al-Fitr" />
        </div>
        <div>
          <label className={label}>Type</label>
          <select value={form.holiday_type} onChange={(e) => setForm({ ...form, holiday_type: e.target.value })} className={field}>
            {(options?.holidayTypes || []).map((t) => <option key={t} value={t}>{t}</option>)}
          </select>
        </div>
        <div>
          <label className={label}>From <span className="text-red-700">*</span></label>
          <input type="date" value={form.from_date} onChange={(e) => setForm({ ...form, from_date: e.target.value })} className={field} />
        </div>
        <div>
          <label className={label}>To <span className="font-normal text-gray-400">(empty for one day)</span></label>
          <input type="date" value={form.to_date} min={form.from_date} onChange={(e) => setForm({ ...form, to_date: e.target.value })} className={field} />
        </div>
        <div>
          <label className={label}>Where</label>
          <select value={form.sub_county} onChange={(e) => setForm({ ...form, sub_county: e.target.value })} className={field}>
            <option value="">Everywhere</option>
            {subCounties.map((s) => <option key={s.name} value={s.name}>{s.sub_county_name} · {s.county}</option>)}
          </select>
        </div>
        <div>
          <label className={label}>What to expect</label>
          <select value={form.expected_effect} onChange={(e) => setForm({ ...form, expected_effect: e.target.value })} className={field}>
            {(options?.holidayEffects || []).map((t) => <option key={t} value={t}>{t}</option>)}
          </select>
        </div>
        <label className="flex items-center gap-2 text-sm text-gray-700 md:col-span-2">
          <input type="checkbox" checked={form.repeats_yearly} onChange={(e) => setForm({ ...form, repeats_yearly: e.target.checked })} />
          Same date every year (do not tick for Eid, Ramadan or Diwali)
        </label>
        <div className="md:col-span-2">
          <label className={label}>Notes <span className="font-normal text-gray-400">(optional, shown to officers)</span></label>
          <input value={form.notes} onChange={(e) => setForm({ ...form, notes: e.target.value })} className={field} placeholder="e.g. Large gatherings expected at the camp markets" />
        </div>
      </div>
      {error && <ErrorNote>{error}</ErrorNote>}
    </Modal>
  )
}

/* ---------------- Weather ---------------- */

function WeatherTab({ canManage }) {
  const [status, setStatus] = useState([])
  const [selected, setSelected] = useState('')
  const [series, setSeries] = useState([])
  const [refreshing, setRefreshing] = useState(false)
  const [message, setMessage] = useState('')

  const loadStatus = useCallback(() => {
    getWeatherStatus().then((s) => { setStatus(s); if (!selected && s.length) setSelected(s[0].subCounty) }).catch(() => setStatus([]))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])
  useEffect(loadStatus, [loadStatus])
  useEffect(() => { if (selected) getWeatherSeries(selected, 90).then(setSeries).catch(() => setSeries([])) }, [selected])

  async function refresh() {
    setRefreshing(true); setMessage('')
    try {
      const r = await refreshWeather()
      setMessage(`Updated ${r.saved} days.` + (r.failed?.length ? ` Failed: ${r.failed.join(', ')}.` : ''))
      loadStatus()
      if (selected) getWeatherSeries(selected, 90).then(setSeries)
    } catch (e) { setMessage(e.message || 'Refresh failed.') } finally { setRefreshing(false) }
  }

  const tickFont = { family: CHART_FONT.family, size: 11 }
  const chartData = useMemo(() => ({
    labels: series.map((d) => new Date(d.date).toLocaleDateString('en-GB', { day: 'numeric', month: 'short' })),
    datasets: [{ label: 'Rainfall (mm)', data: series.map((d) => d.rainfall_mm), backgroundColor: '#3B82F6', borderRadius: 2 }],
  }), [series])

  return (
    <div className="space-y-6">
      <div className="bg-white rounded-2xl border border-gray-200 overflow-hidden">
        <div className="flex items-center justify-between gap-4 px-5 py-4 border-b border-gray-100 flex-wrap">
          <div>
            <h3 className="text-base font-semibold text-gray-900">Weather import</h3>
            <p className="text-xs text-gray-400">Daily rainfall and temperature from Open-Meteo, imported automatically every day. Only sub-county coordinates are sent.</p>
          </div>
          {canManage && (
            <button onClick={refresh} disabled={refreshing} className="border border-gray-200 rounded-lg px-4 py-2 text-sm font-medium text-gray-700 hover:bg-gray-50 flex items-center gap-2 disabled:opacity-60">
              {refreshing ? <Loader2 className="w-4 h-4 animate-spin" /> : <RefreshCw className="w-4 h-4" />} Refresh now
            </button>
          )}
        </div>
        {message && <p className="px-5 py-2 text-xs text-gray-600 bg-gray-50 border-b border-gray-100">{message}</p>}
        <table className="w-full text-sm">
          <thead>
            <tr className="text-left text-gray-400 text-xs bg-gray-50 border-b border-gray-100">
              <th className="px-5 py-3 font-medium">Sub-county</th>
              <th className="px-5 py-3 font-medium">Latest day</th>
              <th className="px-5 py-3 font-medium">Days stored</th>
              <th className="px-5 py-3 font-medium">Last import</th>
            </tr>
          </thead>
          <tbody>
            {status.map((s) => (
              <tr key={s.subCounty} onClick={() => setSelected(s.subCounty)}
                className={['border-b border-gray-50 cursor-pointer', selected === s.subCounty ? 'bg-red-50/40' : 'hover:bg-gray-50'].join(' ')}>
                <td className="px-5 py-3 text-gray-900">{s.subCountyName} <span className="text-xs text-gray-400">· {s.county}</span></td>
                <td className="px-5 py-3 text-gray-700">{s.hasCoordinates ? fmtDate(s.lastDate) : <span className="text-amber-700 text-xs">No coordinates set</span>}</td>
                <td className="px-5 py-3 text-gray-700">{s.days.toLocaleString()}</td>
                <td className="px-5 py-3 text-gray-500 text-xs">{s.lastImport ? new Date(s.lastImport.replace(' ', 'T').slice(0, 19)).toLocaleString('en-GB', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : '—'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {selected && (
        <div className="bg-white rounded-2xl border border-gray-200 p-5">
          <h3 className="text-base font-semibold text-gray-900 mb-1">Daily rainfall, last 90 days</h3>
          <p className="text-xs text-gray-400 mb-4">{status.find((s) => s.subCounty === selected)?.subCountyName}</p>
          <div className="h-64">
            {series.length ? (
              <Bar data={chartData} options={{ responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false } },
                scales: { x: { grid: { display: false }, ticks: { font: tickFont, maxTicksLimit: 12 } }, y: { beginAtZero: true, ticks: { font: tickFont } } } }} />
            ) : <p className="h-full flex items-center justify-center text-sm text-gray-400"><Info className="w-4 h-4 mr-2" />No weather data yet.</p>}
          </div>
        </div>
      )}
    </div>
  )
}
