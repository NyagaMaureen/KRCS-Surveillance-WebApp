import { useState, useEffect, useRef, useCallback, useMemo } from 'react'
import { Link, useNavigate, useSearchParams, useLocation } from 'react-router-dom'
import { Search, RefreshCw, ShieldAlert, X } from 'lucide-react'
import AppShell from '../components/layout/AppShell'
import { PageSizeSelect } from '../components/common/Pager'
import { getReviewEvents, getDiseaseOptions, getMyArea } from '../api/frappe'
import { useCapabilities } from '../context/CapabilitiesContext'
import { statusLabel, parseDate, relTime, TARGET_HOURS, PRIORITY, priorityOf } from '../data/eventHelpers'
import { RiskPill } from '../components/risk/RiskScore'
import { FOCUS, BTN_SECONDARY, EmptyState } from '../components/surveillance/ui'

const SEVERITY_RANK = { critical: 0, high: 1, standard: 2 }
const SEVERITIES = [
  { key: 'Very high', label: 'Risk 75 and above' },
  { key: 'High', label: 'Risk 50 to 74' },
  { key: 'Medium', label: 'Risk 25 to 49' },
  { key: 'Low', label: 'Risk below 25' },
]
// The channel is where each report came from: Mobile, WhatsApp, Web, SMS, USSD, or CBS / EMR for those feeds
const channelsOf = (e) => (e.channels && e.channels.length ? e.channels : (e.sources || []).map((x) => (x === 'Field' ? 'Field report' : x)))
const WAITING_STATUSES = ['New']

const TABS = [
  { key: 'new', label: 'To review', statuses: ['New'] },
  { key: 'verified', label: 'Verified', statuses: ['Verified'] },   // Confirm and save done: waiting for AI triage
  { key: 'investigating', label: 'In the field', statuses: ['Investigating'] },
  { key: 'confirmed', label: 'Confirmed', statuses: ['Confirmed', 'Closed'], match: (e) => e.status === 'Confirmed' || (e.status === 'Closed' && e.outcome === 'Responded') },   // confirmed events, still open or already closed
  { key: 'escalated', label: 'Escalated', statuses: ['Escalated'] },
  { key: 'closed', label: 'Closed', statuses: ['Closed'], outcome: (o) => o !== 'Discarded' },   // responded, not confirmed, referred
  { key: 'discarded', label: 'Discarded', statuses: ['Closed'], outcome: (o) => o === 'Discarded' },   // false signals, discarded at verification
  { key: 'all', label: 'All', statuses: null },
]

const SORTS = [
  { key: 'priority', label: 'Priority (Act now first)' },
  { key: 'risk', label: 'Highest risk first' },
  { key: 'urgent', label: 'Most urgent first' },
  { key: 'newest', label: 'Newest first' },
  { key: 'oldest', label: 'Oldest first' },
]

const EMPTY_TEXT = {
  new: 'No events waiting. New reports arrive every hour.',
  verifying: 'No events are being verified right now.',
  investigating: 'No field investigations under way.',
  confirmed: 'No confirmed events, open or closed.',
  escalated: 'No escalated events.',
  closed: 'No closed events.',
  discarded: 'No discarded signals.',
  all: 'No events yet.',
}

/** Is this event in the tab? A tab is a status, and for Closed also the outcome (Discarded has its own tab). */
const inTab = (t, e) => (t.match ? t.match(e) : t.statuses.includes(e.status) && (!t.outcome || t.outcome(e.outcome)))

const closedInWeek = (e) => e.status === 'Closed' && time(e.closedAt) >= Date.now() - 7 * 24 * 3600 * 1000   // closed or discarded in the last 7 days

const REFRESH_MS = 5 * 60 * 1000
const time = (v) => parseDate(v)?.getTime() || 0

/** How long an event has been waiting, compared with its target. */
function waitInfo(e) {
  if (!WAITING_STATUSES.includes(e.status)) return null
  const hours = e.openHours || 0
  const target = TARGET_HOURS[e.severity] || 72
  const text = hours < 1 ? '<1 h' : hours < 48 ? `${Math.round(hours)} h` : `${Math.floor(hours / 24)} d`
  const state = hours > target ? 'over' : hours > target * 0.75 ? 'near' : 'ok'
  return { hours, target, text, state }
}

function sortEvents(list, sort) {
  const out = [...list]
  if (sort === 'priority') out.sort((a, b) => (priorityOf(a)?.rank ?? 3) - (priorityOf(b)?.rank ?? 3) || (b.risk?.score ?? -1) - (a.risk?.score ?? -1) || (b.openHours || 0) - (a.openHours || 0))
  else if (sort === 'risk') out.sort((a, b) => (b.risk?.score ?? -1) - (a.risk?.score ?? -1) || (b.openHours || 0) - (a.openHours || 0))
  else if (sort === 'oldest') out.sort((a, b) => time(a.firstSeen) - time(b.firstSeen))
  else if (sort === 'newest') out.sort((a, b) => time(b.lastSeen) - time(a.lastSeen))
  else {
    // urgent: overdue first, then severity, then longest waiting
    const rank = (e) => {
      const w = waitInfo(e)
      return w?.state === 'over' ? 0 : w?.state === 'near' ? 1 : 2
    }
    out.sort((a, b) => rank(a) - rank(b) || (SEVERITY_RANK[a.severity] ?? 3) - (SEVERITY_RANK[b.severity] ?? 3) || (b.openHours || 0) - (a.openHours || 0))
  }
  return out
}

const SELECT_SOFT = `h-9 bg-white border border-gray-200 rounded-lg px-3 text-sm text-gray-700 ${FOCUS}`

const STATUS_STYLE = {
  New: 'bg-red-600 text-white',
  Verified: 'bg-emerald-100 text-emerald-800',
  Investigating: 'bg-gray-200 text-gray-700',
  Confirmed: 'bg-sky-100 text-sky-800',
  Escalated: 'bg-red-100 text-red-700',
  Closed: 'bg-green-600 text-white',
}
function StatusPill({ status, outcome }) {
  const style = status === 'Closed' && outcome === 'Discarded' ? 'bg-gray-100 text-gray-700' : STATUS_STYLE[status] || 'bg-gray-100 text-gray-700'
  return <span className={`inline-block rounded-full px-2.5 py-0.5 text-xs font-medium whitespace-nowrap ${style}`}>{statusLabel(status, outcome)}</span>
}

function SkeletonRows() {
  return [0, 1, 2, 3, 4].map((i) => (
    <tr key={i} className="animate-pulse border-t border-gray-100">
      {[16, 24, 14, 20, 18, 12, 14, 22].map((w, j) => (
        <td key={j} className="px-3 py-4"><div className="h-3 bg-gray-100 rounded" style={{ width: `${w * 4}px` }} /></td>
      ))}
    </tr>
  ))
}

export default function AlertsSignalsQueue() {
  const location = useLocation()
  const [notice, setNotice] = useState(location.state?.notice || '')   // e.g. EVT-00012 closed (from the event page)
  useEffect(() => {
    if (!notice) return undefined
    window.history.replaceState({ ...window.history.state, usr: undefined }, '')   // not shown again on refresh
    const t = setTimeout(() => setNotice(''), 6000)
    return () => clearTimeout(t)
  }, [notice])
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()

  // the county MOH (County MOH / PHEOC) sees the cases escalated to them first (KRCS 17 Nov 2026)
  const { primaryRole, workspace, has } = useCapabilities()
  const isMoh = primaryRole === 'County MOH / PHEOC'
  // the CHA verifies signals without being told the suspected disease (KRCS 19 Nov 2026)
  // set in Roles & Permissions: working the queue without See AI Triage and Diseases gives the CHA view
  const isCha = workspace === 'cha' || (has(['view_review_queue', 'act_on_events', 'step_signal', 'step_verification']) && !has('ai_triage'))
  // officers start on Verified: the signals a CHA has checked, waiting for AI triage (KRCS 19 Nov 2026)
  const defaultTab = isMoh ? 'escalated' : isCha ? 'new' : 'verified'
  const tabParam = TABS.some((t) => t.key === params.get('tab')) ? params.get('tab') : null
  const sort = SORTS.some((s) => s.key === params.get('sort')) ? params.get('sort') : 'priority'
  const q = params.get('q') || ''
  const disease = params.get('disease') || ''
  const channel = params.get('channel') || ''
  const unit = params.get('unit') || ''   // Community Health Unit (KRCS 17 Nov 2026)
  const scParam = params.get('sc')   // sub-county; 'all' = every one the user can see (KRCS 19 Nov 2026)
  const sevFilter = SEVERITIES.some((s) => s.key === params.get('sev')) ? params.get('sev') : ''
  const overdueOnly = params.get('overdue') === '1'
  const priFilter = PRIORITY[params.get('pri')] ? params.get('pri') : ''   // Act now / Today / Routine
  const weekOnly = params.get('wk') === '1'   // the "this week" cards open the list of exactly those events

  const [events, setEvents] = useState([])
  const [counts, setCounts] = useState(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [forbidden, setForbidden] = useState(false)
  const [updatedAt, setUpdatedAt] = useState(null)
  const [diseases, setDiseases] = useState([])
  const [area, setArea] = useState({ locked: false, subCounties: [] })   // officers, FHWs and CHAs: where they work
  useEffect(() => { getMyArea().then(setArea).catch(() => {}) }, [])
  // pre-selected to their assigned sub-county (Elizabeth, 19 Nov 2026)
  const subCounty = scParam === 'all' ? '' : scParam || (area.locked ? area.subCounties[0]?.name || '' : '')
  const [searchText, setSearchText] = useState(q)
  const reqId = useRef(0)

  const setParam = useCallback(
    (updates) => {
      setParams(
        (prev) => {
          const next = new URLSearchParams(prev)
          Object.entries(updates).forEach(([k, v]) => {
            if (v === '' || v == null) next.delete(k)
            else next.set(k, v)
          })
          return next
        },
        { replace: true }
      )
    },
    [setParams]
  )

  useEffect(() => {
    getDiseaseOptions().then((d) => setDiseases(d || [])).catch(() => {})
  }, [])

  useEffect(() => {
    const t = setTimeout(() => {
      if (searchText !== q) setParam({ q: searchText.trim() === '' ? '' : searchText })
    }, 300)
    return () => clearTimeout(t)
  }, [searchText, q, setParam])


  const load = useCallback(
    ({ silent = false } = {}) => {
      const mine = ++reqId.current
      if (!silent) {
        setLoading(true)
        setError('')
      }
      return getReviewEvents({ status: 'All', disease, search: q, limit: 500 })
        .then((res) => {
          if (mine !== reqId.current) return
          setEvents(res?.events || [])
          setCounts(res?.counts || null)
          setUpdatedAt(new Date())
          setForbidden(false)
          setError('')
        })
        .catch((e) => {
          if (mine !== reqId.current) return
          if (e.status === 403) setForbidden(true)
          else if (!silent) setError(e.message || 'We could not load events.')
        })
        .finally(() => {
          if (mine === reqId.current && !silent) setLoading(false)
        })
    },
    [disease, q]
  )

  useEffect(() => {
    load()
  }, [load])

  useEffect(() => {
    const timer = setInterval(() => {
      if (document.visibilityState === 'visible') load({ silent: true })
    }, REFRESH_MS)
    return () => clearInterval(timer)
  }, [load])

  const scKey = (x) => String(x || '').trim().toLowerCase()
  // an event may hold the sub-county's name or its id (KRCS 20 Nov 2026)
  const scMatch = useMemo(() => {
    const hit = area.subCounties.find((x) => scKey(x.name) === scKey(subCounty))
    return new Set([scKey(subCounty), hit ? scKey(hit.id) : ''].filter(Boolean))
  }, [area, subCounty])
  const scEvents = useMemo(() => (subCounty ? events.filter((e) => scMatch.has(scKey(e.subCounty))) : events), [events, subCounty, scMatch])
  // nothing verified yet: officers start on To review, so they never think there is nothing to check (KRCS 27 Nov 2026)
  const tab = tabParam || (defaultTab === 'verified' && updatedAt && !scEvents.some((e) => e.status === 'Verified') ? 'new' : defaultTab)
  const activeTab = TABS.find((t) => t.key === tab)
  const subCountyOptions = useMemo(() => (area.locked ? area.subCounties.map((x) => x.name)
    : [...new Set(events.map((e) => e.subCounty).filter(Boolean))].sort()), [area, events])
  const overdueCount = useMemo(() => scEvents.filter((e) => waitInfo(e)?.state === 'over').length, [scEvents])

  const visibleEvents = useMemo(() => {
    let list = scEvents
    if (activeTab.statuses) list = list.filter((e) => inTab(activeTab, e))
    if (sevFilter) list = list.filter((e) => e.risk?.level === sevFilter)
    if (channel) list = list.filter((e) => channelsOf(e).includes(channel))
    if (unit) list = list.filter((e) => (e.units || []).some((u) => u.id === unit))
    if (overdueOnly) list = list.filter((e) => waitInfo(e)?.state === 'over')
    if (priFilter) list = list.filter((e) => priorityOf(e)?.key === priFilter)
    if (weekOnly && (tab === 'closed' || tab === 'discarded')) list = list.filter(closedInWeek)
    const sorted = sortEvents(list, sort)
    // officers: verified signals first in any list (they are waiting for AI triage)
    if (sort === 'priority') return sorted   // priority order first; verified-first would break it
    return isCha ? sorted : [...sorted.filter((e) => e.status === 'Verified'), ...sorted.filter((e) => e.status !== 'Verified')]
  }, [scEvents, activeTab, tab, weekOnly, sevFilter, channel, unit, overdueOnly, priFilter, sort, isCha])
  // how many open events are Act now / Today / Routine in this tab, for the chips above the list
  const priCounts = useMemo(() => {
    const out = { now: 0, today: 0, routine: 0 }
    scEvents.filter((e) => !activeTab.statuses || inTab(activeTab, e)).forEach((e) => { const k = priorityOf(e)?.key; if (k) out[k] += 1 })
    return out
  }, [scEvents, activeTab])
  const channelOptions = useMemo(() => [...new Set(scEvents.flatMap(channelsOf))].sort(), [scEvents])
  const unitOptions = useMemo(() => {   // only the health units in the chosen sub-county (Elizabeth, 19 Nov 2026)
    const seen = new Map()
    scEvents.forEach((e) => (e.units || []).forEach((u) => seen.set(u.id, u.name)))
    return [...seen].map(([id, name]) => ({ id, name })).sort((a, b) => a.name.localeCompare(b.name))
  }, [scEvents])

  const tabCount = (t) => (t.statuses ? scEvents.filter((e) => inTab(t, e)).length : scEvents.length)

  const filtersActive = !!(q || disease || channel || unit || sevFilter || overdueOnly || priFilter || scParam)
  const clearFilters = () => {
    setSearchText('')
    setParam({ q: '', disease: '', channel: '', unit: '', sev: '', overdue: '', pri: '', sc: '' })
  }
  // View details opens on Signal captured (KRCS 19 Nov 2026); the queue's filters come along for the Back link
  const detailsSearch = (step = 1) => {
    const p = new URLSearchParams(location.search)
    p.set('step', String(step))
    return `?${p}`
  }
  // every event opens on Signal captured, so officers go through the steps in order (KRCS 23 Nov 2026)
  const open = (ev) => navigate({ pathname: `/alerts-signals/${encodeURIComponent(ev.id)}`, search: detailsSearch(1) })

  const [page, setPage] = useState(0)
  useEffect(() => setPage(0), [tab, q, disease, channel, unit, sevFilter, overdueOnly, priFilter, sort])
  const [PAGE, setPAGE] = useState(10)
  const lastPage = Math.max(0, Math.ceil(visibleEvents.length / PAGE) - 1)
  const pageRows = visibleEvents.slice(page * PAGE, page * PAGE + PAGE)
  const closedThisWeek = scEvents.filter((e) => closedInWeek(e) && e.outcome !== 'Discarded').length
  const discardedThisWeek = scEvents.filter((e) => closedInWeek(e) && e.outcome === 'Discarded').length
  const stats = [
    { key: 'all', label: 'All statuses', value: scEvents.length },
    { key: 'new', label: 'To review', value: tabCount(TABS[0]) },
    { key: 'verified', label: 'Verified', value: tabCount(TABS[1]) },
    { key: 'investigating', label: 'In the field', value: tabCount(TABS[2]) },
    { key: 'closed', label: 'Closed this week', value: closedThisWeek },
    { key: 'discarded', label: 'Discarded this week', value: discardedThisWeek },
    { key: 'overdue', label: 'Overdue', value: overdueCount },
  ]
  if (!isCha && !isMoh) {   // officers: Verified right after All (KRCS 19 Nov 2026)
    for (const [key, at] of [['verified', 1]]) {
      const v = stats.findIndex((x) => x.key === key)
      if (v >= 0) stats.splice(at, 0, ...stats.splice(v, 1))
    }
  }
  if (isMoh) {   // county MOH: Escalated to MOH instead of Overdue (verification targets are KRCS's)
    stats.splice(1, 0, { key: 'escalated', label: 'Escalated to MOH', value: tabCount(TABS.find((x) => x.key === 'escalated')) })
    stats.pop()
  }
  const card = 'bg-white rounded-xl border border-gray-100'
  const pageBtn = `h-9 px-4 rounded-lg border border-gray-200 text-sm text-gray-700 hover:bg-gray-50 disabled:text-gray-300 disabled:hover:bg-white ${FOCUS}`
  const title = overdueOnly ? 'Overdue events' : tab === 'all' ? 'All events' : TABS.find((t) => t.key === tab).label

  return (
    <AppShell>
      <div className="flex items-start justify-between gap-4 flex-wrap mb-5">
        <div className="w-full max-w-none">
          <h1 className="text-xl font-semibold text-brand-navy">Review Queue</h1>
          <p className="text-sm text-gray-500 mt-0.5">{isCha
            ? 'Signals from CHPs and CBS in your area. Call the reporter, check the symptoms and answer the questions, then Confirm and save so the surveillance officer can take it on.'
            : 'Individual reports of priority diseases from CHPs and CBS. Each one needs an officer to verify it, investigate if needed, and record a decision.'}</p>
          {!isCha && <Link to="/epi-trends" className={`inline-block text-xs text-gray-500 hover:text-gray-900 underline underline-offset-2 mt-1 rounded ${FOCUS}`}>Looking for diseases rising over several weeks? See Epi Trends</Link>}
          {notice && <p role="status" className="mt-2 text-sm font-semibold text-emerald-800">{notice}</p>}
        </div>
        {!forbidden && (
          <button onClick={() => load()} disabled={loading} className={`h-9 inline-flex items-center gap-1.5 px-3.5 rounded-lg bg-red-600 hover:bg-red-700 text-white text-sm font-medium ${FOCUS}`}>
            <RefreshCw className={`w-4 h-4 ${loading ? 'animate-spin' : ''}`} aria-hidden="true" /> Refresh
          </button>
        )}
      </div>

      {forbidden ? (
        <div className={`${card} p-10 text-center`}>
          <ShieldAlert className="w-8 h-8 text-gray-300 mx-auto mb-3" aria-hidden="true" />
          <p className="text-sm text-gray-500">You don't have access to the Review Queue.</p>
        </div>
      ) : (
        <div className="flex flex-col gap-4">
          {priCounts.now + priCounts.today + priCounts.routine > 0 && (
            <div role="group" aria-label="Priority" className="grid grid-cols-1 sm:grid-cols-3 gap-3">
              {[['now', 'Very high risk, or past its target time', 'border-red-600', 'text-red-700'],
                ['today', 'High risk, or close to its target time', 'border-amber-500', 'text-amber-700'],
                ['routine', 'Nothing urgent flagged', 'border-gray-300', 'text-gray-700']].map(([k, rule, border, text]) => (
                <button key={k} type="button" aria-pressed={priFilter === k} onClick={() => setParam({ pri: priFilter === k ? '' : k })}
                  className={`bg-white rounded-xl border border-gray-100 border-l-4 ${border} px-4 py-3 text-left ${priFilter === k ? 'ring-2 ring-gray-900' : 'hover:bg-gray-50'} ${FOCUS}`}>
                  <span className="flex items-baseline justify-between gap-3">
                    <span className={`text-sm font-bold ${text}`}>{PRIORITY[k].label}</span>
                    <span className="text-2xl font-bold tabular-nums text-gray-900">{loading ? '–' : priCounts[k]}</span>
                  </span>
                  <span className="mt-0.5 block text-xs text-gray-700">{rule}</span>
                </button>
              ))}
            </div>
          )}
          <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-7 gap-3">
            {stats.map(({ key, label, value }) => {
              const on = key === 'overdue' ? overdueOnly : tab === key && !overdueOnly
              const alarm = key === 'overdue' && value > 0
              return (
                <button key={key} aria-pressed={on}
                  onClick={() => key === 'overdue' ? setParam({ overdue: overdueOnly ? '' : '1', tab: 'all', wk: '' }) : setParam({ tab: key, overdue: '', wk: key === 'closed' || key === 'discarded' ? '1' : '' })}
                  className={`rounded-xl text-center px-4 py-3 text-white ${on ? 'bg-red-700 ring-2 ring-red-300' : 'bg-red-600 hover:bg-red-700'} ${FOCUS}`}>
                  <span className="block text-[11px] font-bold uppercase tracking-wide">{label}{alarm && <span className="ml-1.5 rounded bg-white/25 px-1 normal-case">act now</span>}</span>
                  <span className="block text-2xl font-bold tabular-nums mt-1">{loading ? '–' : value}</span>
                </button>
              )
            })}
          </div>

          <div className={`${card} p-3 flex items-center gap-2 flex-wrap`}>
            <div className="relative flex-1 min-w-[200px]">
              <Search className="w-4 h-4 text-gray-400 absolute left-3 top-1/2 -translate-y-1/2" aria-hidden="true" />
              <input value={searchText} onChange={(e) => setSearchText(e.target.value)} type="text" aria-label="Search events" placeholder="Search by disease, place or ID"
                className={`w-full h-9 bg-gray-50 border border-gray-100 rounded-lg pl-9 pr-3 text-sm ${FOCUS}`} />
            </div>
            <select aria-label="Status" value={overdueOnly ? 'all' : tab} onChange={(e) => setParam({ tab: e.target.value, overdue: '', wk: '' })} className={SELECT_SOFT}>
              {TABS.map((t) => <option key={t.key} value={t.key}>{t.key === 'all' ? 'All statuses' : t.label}</option>)}
            </select>
            <select aria-label="Disease" value={disease} onChange={(e) => setParam({ disease: e.target.value })} className={SELECT_SOFT}>
              <option value="">All diseases</option>
              {diseases.filter((d) => d.active || d.key === 'unclassified-illness').map((d) => <option key={d.key} value={d.key}>{d.name}</option>)}
            </select>
            <select aria-label="Channel" value={channel} onChange={(e) => setParam({ channel: e.target.value })} className={SELECT_SOFT}>
              <option value="">All channels</option>
              {channelOptions.map((x) => <option key={x} value={x}>{x}</option>)}
            </select>
            {subCountyOptions.length > 0 && (
              <select aria-label="Sub-county" value={subCounty} onChange={(e) => setParam({ sc: e.target.value || 'all', unit: '' })} className={SELECT_SOFT}>
                <option value="">{area.locked ? (area.subCounties.length > 1 ? 'All my sub-counties' : 'All, incl. no location') : 'All sub-counties'}</option>
                {subCountyOptions.map((x) => <option key={x} value={x}>{x}</option>)}
              </select>
            )}
            <select aria-label="Health unit" value={unit} onChange={(e) => setParam({ unit: e.target.value })} className={SELECT_SOFT}>
              <option value="">All health units</option>
              {unitOptions.map((u) => <option key={u.id} value={u.id}>{u.name}</option>)}
            </select>
            {filtersActive && (
              <button onClick={clearFilters} className={`inline-flex items-center gap-1 text-sm text-gray-500 hover:text-gray-900 rounded ${FOCUS}`}>
                <X className="w-4 h-4" aria-hidden="true" /> Clear
              </button>
            )}
          </div>

          <div className={`${card} p-4`}>
            <div className="flex items-center justify-between gap-3 mb-3">
              <h2 className="text-sm font-medium text-gray-900">{title}{weekOnly && (tab === 'closed' || tab === 'discarded') ? ' · last 7 days' : ''}</h2>
              {weekOnly && (tab === 'closed' || tab === 'discarded') && (
                <button type="button" onClick={() => setParam({ wk: '' })} className={`text-xs font-semibold text-red-700 hover:underline ${FOCUS}`}>Show all {tab === 'closed' ? 'closed' : 'discarded'}</button>
              )}
              <select aria-label="Sort" value={sort} onChange={(e) => setParam({ sort: e.target.value === 'priority' ? '' : e.target.value })} className={`${SELECT_SOFT} h-8`}>
                {SORTS.map((x) => <option key={x.key} value={x.key}>{x.label}</option>)}
              </select>
            </div>
            <div className="overflow-x-auto">
              <table className="red-head w-full text-sm">
                <thead>
                  <tr className="text-left text-xs text-gray-900">
                    <th className="px-3 py-2.5 font-medium w-10 text-gray-900">#</th>
                    <th className="px-3 py-2.5 font-medium">Event ID</th>
                    <th className="px-3 py-2.5 font-medium">Disease</th>
                    <th className="px-3 py-2.5 font-medium hidden lg:table-cell">Channel</th>
                    <th className="px-3 py-2.5 font-medium hidden lg:table-cell">Health unit</th>
                    <th className="px-3 py-2.5 font-medium hidden md:table-cell">Location</th>
                    <th className="px-3 py-2.5 font-medium">Risk</th>
                    <th className="px-3 py-2.5 font-medium">Status</th>
                    <th className="px-3 py-2.5 font-medium rounded-r-lg"><span className="sr-only">Actions</span></th>
                  </tr>
                </thead>
                <tbody>
                  {loading ? (
                    <SkeletonRows />
                  ) : error ? (
                    <tr><td colSpan={9}><EmptyState title="Couldn't load the queue" body={error} action={<button onClick={() => load()} className={BTN_SECONDARY}>Try again</button>} /></td></tr>
                  ) : visibleEvents.length === 0 ? (
                    <tr><td colSpan={9}>
                      <EmptyState title={filtersActive ? 'No events match your filters' : 'Nothing here'} body={filtersActive ? null : EMPTY_TEXT[tab]}
                        action={filtersActive && <button onClick={clearFilters} className={BTN_SECONDARY}>Clear filters</button>} />
                    </td></tr>
                  ) : (
                    pageRows.map((ev, i) => {
                      const place = [ev.area, ev.subCounty].filter(Boolean).join(', ')
                      const w = waitInfo(ev)
                      const pr = priorityOf(ev)
                      const extra = [
                        ev.reports > 1 && `${ev.reports} reports`,
                        (!pr || pr.key === 'routine') && ev.relatedCount > 0 && `${ev.relatedCount} related`,
                        ev.overdueTasks > 0 ? `${ev.overdueTasks} task${ev.overdueTasks === 1 ? '' : 's'} overdue` : ev.openTasks > 0 && `${ev.openTasks} open task${ev.openTasks === 1 ? '' : 's'}`,
                      ].filter(Boolean).join(' · ')
                      return (
                        <tr key={ev.id} onClick={() => open(ev)} className={`border-b border-gray-50 last:border-0 cursor-pointer ${pr?.key === 'now' ? 'bg-red-50/60 hover:bg-red-50' : 'hover:bg-gray-50/60'}`}>
                          <td className={`px-3 py-3.5 text-gray-400 tabular-nums ${pr?.key === 'now' ? 'shadow-[inset_2px_0_0_#dc2626]' : pr?.key === 'today' ? 'shadow-[inset_2px_0_0_#f59e0b]' : ''}`}>{page * PAGE + i + 1}</td>
                          <td className="px-3 py-3.5 text-gray-500 whitespace-nowrap">{ev.id}</td>
                          <td className="px-3 py-3.5">
                            <span className="font-medium text-gray-900">{ev.diseaseName || ev.title}</span>
                            {pr && pr.key !== 'routine' && (
                              <span className="block text-xs text-gray-700 mt-0.5">
                                <b className={pr.key === 'now' ? 'text-red-700' : 'text-amber-700'}>{pr.label}</b>{pr.reasons.length > 0 && ` · ${pr.reasons.slice(0, 4).join(' · ')}`}{pr.reasons.length > 4 && <span className="text-gray-400" title={pr.reasons.join(' · ')}> · +{pr.reasons.length - 4} more</span>}
                              </span>
                            )}
                            {(extra || (ev.deaths > 0 && (!pr || pr.key === 'routine'))) && (
                              <span className="block text-xs text-gray-400 mt-0.5">
                                {ev.deaths > 0 && (!pr || pr.key === 'routine') && <span className="text-red-700">{ev.deaths} death{ev.deaths === 1 ? '' : 's'}</span>}
                                {ev.deaths > 0 && (!pr || pr.key === 'routine') && extra && ' · '}
                                {extra}
                              </span>
                            )}
                          </td>
                          <td className="px-3 py-3.5 hidden lg:table-cell text-gray-500 whitespace-nowrap">{channelsOf(ev).join(', ') || '—'}</td>
                          <td className="px-3 py-3.5 hidden lg:table-cell text-gray-500 whitespace-nowrap" title={(ev.units || []).map((u) => u.name).join(', ')}>
                            {ev.units?.length ? `${ev.units[0].name}${ev.units.length > 1 ? ` +${ev.units.length - 1}` : ''}` : '—'}
                          </td>
                          <td className="px-3 py-3.5 hidden md:table-cell text-gray-600">{place || <span className="text-amber-600">Location missing</span>}</td>
                          <td className="px-3 py-3.5 whitespace-nowrap">
                            <span className="inline-flex items-center gap-1.5 flex-nowrap">
                              <RiskPill risk={ev.risk} />   {/* CHAs too (KRCS 23 Nov 2026) */}
                            </span>
                            {w && w.state !== 'ok' && (
                              <span className={`block text-xs mt-1 ${w.state === 'over' ? 'text-red-700' : 'text-amber-600'}`} title={`Target: start verification within ${w.target} h`}>
                                {w.state === 'over' ? `Overdue ${w.text}` : `Waiting ${w.text}`}
                              </span>
                            )}
                          </td>
                          <td className="px-3 py-3.5"><StatusPill status={ev.status} outcome={ev.outcome} />
                            {ev.escalation && (
                              <span className="block text-xs text-gray-500 mt-1 whitespace-nowrap" title={ev.escalation.reason}>
                                by {ev.escalation.by || '—'}{ev.escalation.on ? ` · ${relTime(ev.escalation.on)}` : ''}
                              </span>
                            )}
                            {ev.discard && (
                              <span className="block max-w-[14rem] text-xs text-gray-700 mt-1" title={ev.discard.reason}>
                                {ev.discard.reason ? <span className="block truncate">Reason: {ev.discard.reason}</span> : null}
                                by {ev.discard.by || '—'}{ev.discard.on ? ` · ${relTime(ev.discard.on)}` : ''}
                              </span>
                            )}
                          </td>
                          <td className="px-3 py-3.5 text-right whitespace-nowrap">
                            <Link to={{ pathname: `/alerts-signals/${encodeURIComponent(ev.id)}`, search: detailsSearch() }} onClick={(e) => e.stopPropagation()}
                              className={`inline-flex items-center h-8 px-3 rounded-lg ${!isCha && ev.status === 'Verified' ? 'bg-red-600 text-white hover:bg-red-700' : 'border border-gray-200 text-gray-700 hover:bg-white'} text-xs font-medium ${FOCUS}`}>
                              View details
                            </Link>
                          </td>
                        </tr>
                      )
                    })
                  )}
                </tbody>
              </table>
            </div>
            {!loading && !error && visibleEvents.length > 0 && (
              <div className="flex items-center justify-between gap-3 flex-wrap mt-4">
                <div className="flex gap-2">
                  <button onClick={() => setPage(0)} disabled={page === 0} className={pageBtn}>First</button>
                  <button onClick={() => setPage(Math.max(0, page - 1))} disabled={page === 0} className={pageBtn}>Previous</button>
                </div>
                <span className="inline-flex items-center gap-2 text-sm text-gray-500">Showing {page * PAGE + 1} to {Math.min(visibleEvents.length, page * PAGE + PAGE)} of {visibleEvents.length}
                  <PageSizeSelect value={PAGE} onChange={(n) => { setPAGE(n); setPage(0) }} /></span>
                <div className="flex gap-2">
                  <button onClick={() => setPage(Math.min(lastPage, page + 1))} disabled={page >= lastPage} className={pageBtn}>Next</button>
                  <button onClick={() => setPage(lastPage)} disabled={page >= lastPage} className={pageBtn}>Last</button>
                </div>
              </div>
            )}
          </div>
        </div>
      )}
    </AppShell>
  )
}
