import { Fragment, useState, useEffect, useMemo, useRef, useCallback } from 'react'
import { Link, useParams, useLocation, useNavigate } from 'react-router-dom'
import {
  ArrowLeft, AlertTriangle, Check, Link2, ShieldAlert, Sparkles, X, ExternalLink,
  Camera, Mic, Video, FileText, Paperclip, Phone, Scissors, MapPin, Building2, ChevronDown, CheckCircle2, Info, TrendingUp } from 'lucide-react'
import { MapContainer, TileLayer, CircleMarker, Popup, useMap } from 'react-leaflet'
import L from 'leaflet'
import 'leaflet/dist/leaflet.css'
import { EventTasksProvider, EventTasksPanel, StepTaskLink, useStepTask, OpenTasksNotice, useEventTasks } from '../components/tasks/EventTasks'
import AppShell from '../components/layout/AppShell'
import ContextPanel from '../components/context/ContextPanel'
import { RiskAssessment } from '../components/risk/RiskScore'
import DiseaseInsight from '../components/risk/DiseaseInsight'
import DiseaseChoices from '../components/risk/DiseaseChoices'
import EventAssessment from '../components/risk/EventAssessment'
import VoicePicked from '../components/report/VoicePicked'
import { TILE_URL, TILE_ATTRIBUTION } from '../components/map/MapView'
import {
  getReviewEvent, setEventStatus, getInvestigation, answerVerification, getEscalationPreview,
  setStepOutcome, saveFindings, addEvidence, removeEvidence, uploadFile, checkReport, splitReport, getPlaceContext, mergeEvents, compareEvents, getCbsContact, getTrendCbsReports,
  getReportCandidates, getDiseaseOptions, setSuspectedDisease, retryTranscription,
  getTriage, logTriageCall, answerByPhone, confirmTriageDisease, getReferralPeople, referPatient, getReferralState,
  confirmVerification, getReferenceLabels,
  closeReferralCase, getReferralPatients,
} from '../api/frappe'
import { useCapabilities } from '../context/CapabilitiesContext'
import ConsentQuestion, { consentOk, consentFields } from '../components/report/ConsentQuestion'
import { FOCUS, parseDate, fmtDateTime, relTime, statusLabel, priorityOf } from '../data/eventHelpers'
import { removeEndBracket, afterSaidNo } from '../utils/text'

// Animal events (unusual death/illness of animals) are counted in cases, not people.
const isAnimal = (disease) => String(disease || '').includes('animal')
const countLabel = (n, disease) => `${n ?? 0} ${isAnimal(disease) ? (n === 1 ? 'case' : 'cases') : (n === 1 ? 'person' : 'people')}`

const BANNER = { critical: 'bg-red-600', high: 'bg-amber-500', standard: 'bg-blue-500' }
const STATUS_LABELS = { Investigating: 'In the field' }

const PRIMARY = 'bg-red-600 text-white hover:bg-red-700 border-red-600'
const SECONDARY = 'bg-white text-gray-900 border-gray-200 hover:bg-gray-50'
const BTN = 'border rounded-lg px-5 py-2.5 text-sm font-medium disabled:opacity-50 disabled:cursor-not-allowed'
const INPUT = `w-full border border-gray-200 rounded-lg px-3 py-2.5 text-sm text-gray-700 placeholder:text-gray-300 ${FOCUS}`

const CLOSING = new Set(['close', 'close_unconfirmed', 'discard'])   // these end the event: go back to the queue

const ACTION_LABELS = {
  start: 'Start verification',
  investigate: 'Proceed to field investigation',
  confirm: 'Confirm',
  escalate: 'Escalation',
  discard: 'Discard',
  close: 'Close',
  close_unconfirmed: 'Close: no event found',
  reopen: 'Reopen',
}

// KRCS 19 Nov 2026: Verification (the CHA) comes before AI triage (the officer). A CHA sees steps 1 and 2 only.
const STEPS = [
  { n: 1, label: 'Signal captured' },
  { n: 2, label: 'Verification', sub: 'CHA' },
  { n: 3, label: 'AI triage', sub: 'Officer' },
  { n: 4, label: 'Field investigation', sub: 'Officer' },
  { n: 5, label: 'Decision', sub: 'Officer' },
  { n: 6, label: 'Response & close', sub: 'Team' },
]

const OUTCOMES = [
  { value: 'Done', label: 'Done' },
  { value: 'Not done', label: 'Not done' },
  { value: 'Not applicable', label: 'N/A' },
]

const card = 'bg-white rounded-2xl border border-gray-100 p-6 sm:p-7'

function computeSteps(event, inv) {
  const status = event.status
  const canConfirm = !!inv?.gates?.canConfirm
  const states = ['future', 'future', 'future', 'future', 'future', 'future']
  const mark = (upTo) => { for (let i = 0; i < upTo; i++) states[i] = 'done' }
  let current = 3
  const verified = !!inv?.verificationDone   // step 2 confirmed (Confirm and save), or an older event already triaged

  const discarded = status === 'Closed' && event.outcome === 'Discarded'
  if (event.pathway === 'Referral' && !discarded) {   // non-priority disease: the referral is sent from AI triage and
    mark(2)                                          // closes the case; steps 4 to 6 are not needed (KRCS 20 Nov 2026)
    states[2] = status === 'Closed' ? 'done' : 'current'
    states[3] = states[4] = states[5] = 'skipped'
    current = 3
  } else if (status === 'New' && !verified) {
    mark(1)
    states[1] = 'current'
    current = 2
  } else if (status === 'New' || status === 'Verified') {
    mark(2)
    states[2] = 'current'
    current = 3
  } else if (status === 'Investigating') {
    if (canConfirm) { mark(4); states[4] = 'current'; current = 5 } else { mark(3); states[3] = 'current'; current = 4 }
  } else if (status === 'Escalated') {
    // escalated: handed to the County MOH / PHEOC, who work on steps 4 to 6; the officer's page stops at AI triage
    // (KRCS 23 Nov 2026)
    mark(3)
    states[3] = states[4] = states[5] = inv?.isMoh ? 'mine' : 'moh'
    current = inv?.isMoh ? 4 : 3
  } else if (status === 'Confirmed') {
    mark(5)
    states[5] = 'current'
    current = 6
  } else if (status === 'Closed' && inv?.decision?.decision === 'Not confirmed') {
    mark(5)
    states[5] = 'disabled'
    current = 5
  } else if (status === 'Closed') {
    mark(6)
    current = 6
  } else if (discarded) {
    mark(1)
    const investigated = (inv?.investigationSteps || []).some((s) => s.outcome) || !!inv?.findings || (inv?.evidence || []).length > 0
    const at = investigated ? 4 : verified ? 3 : 2
    mark(at - 1)
    states[at - 1] = 'discarded'
    for (let i = at; i < 6; i++) states[i] = 'disabled'
    current = 6
  }
  return { states, current }
}

function Tracker({ event, states, openStep, onSelect, steps = STEPS, verifiedBy, bare = false }) {
  const sources = (event.channels?.length ? event.channels : (event.sources || [])).join(', ')
  return (
    <nav aria-label="Investigation progress" className={bare ? 'overflow-x-auto' : 'bg-white rounded-2xl border border-gray-100 px-4 sm:px-6 py-4 overflow-x-auto'}>
      <ol className={`flex items-start ${steps.length > 3 ? 'min-w-[560px]' : ''}`}>
        {steps.map((s, i) => {
          const state = states[s.n - 1]
          const isOpen = openStep === s.n
          const info = false
          const clickable = !info && (state === 'done' || state === 'current' || state === 'discarded' || state === 'mine')
          // Red = the step on screen. Green with its number = finished (KRCS 19 Nov 2026). Everything else grey.
          const circle =
            isOpen ? 'bg-red-600 text-white'
              : state === 'done' ? 'bg-emerald-500 text-white'
                : state === 'current' || state === 'mine' ? 'bg-white text-gray-700 ring-1 ring-gray-300'
                  : 'bg-gray-100 text-gray-400'
          const text = isOpen ? 'text-red-700 font-semibold' : state === 'done' || state === 'current' || state === 'mine' ? 'text-gray-800' : 'text-gray-400'
          const sub = s.n === 2 && verifiedBy && state === 'done' ? `Verified by ${verifiedBy}` : state === 'discarded' ? 'Discarded' : state === 'skipped' ? 'Not needed' : state === 'moh' ? 'With county MOH' : state === 'mine' ? 'Handed to you' : s.n === 1 ? sources || 'Reports'
            : state === 'current' && !isOpen ? 'Next step' : ''
          return (
            <li key={s.n} className="flex-1 relative">
              {i > 0 && <span className={`absolute top-3.5 right-1/2 w-full h-0.5 ${state === 'done' || isOpen || state === 'current' ? 'bg-gray-300' : 'bg-gray-100'}`} aria-hidden="true" />}
              <button
                type="button"
                disabled={!clickable}
                tabIndex={info ? -1 : undefined}
                aria-label={`Step ${s.n}: ${s.label}${state === 'discarded' ? ', discarded' : ''}`}
                aria-current={isOpen ? 'step' : undefined}
                onClick={() => onSelect(s.n)}
                className={`relative z-10 w-full flex flex-col items-center gap-1.5 rounded-lg px-1 ${info ? 'cursor-default' : 'disabled:cursor-not-allowed'} ${FOCUS}`}
              >
                <span className={`w-7 h-7 rounded-full flex items-center justify-center text-xs font-semibold ${circle}`}>
                  {state === 'discarded' ? <X className="w-4 h-4" aria-hidden="true" /> : s.n}
                </span>
                <span className={`text-xs text-center leading-tight ${text}`}>{s.label}</span>
                {sub && <span className={`text-[11px] -mt-1 ${s.n === 2 && verifiedBy && state === 'done' ? 'font-semibold text-emerald-700' : 'text-gray-400'}`}>{sub}</span>}
              </button>
            </li>
          )
        })}
      </ol>
    </nav>
  )
}

function Seg({ options, value, onChange, disabled, label }) {
  return (
    <div role="group" aria-label={label} className="flex flex-wrap gap-2">
      {options.map((o) => {
        const selected = value === o.value
        return (
          <button
            key={o.value}
            type="button"
            disabled={disabled}
            aria-pressed={selected}
            aria-label={`${label}: ${o.label}`}
            onClick={() => onChange(o.value)}
            className={`border rounded-md px-3 py-1 text-xs font-medium disabled:opacity-50 disabled:cursor-not-allowed ${selected ? (o.value === 'Done' ? 'bg-emerald-600 border-emerald-600 text-white' : 'bg-gray-800 border-gray-800 text-white') : 'bg-white border-gray-200 text-gray-600 hover:bg-gray-50'} ${FOCUS}`}
          >
            {o.label}
          </button>
        )
      })}
    </div>
  )
}

function PanelHeader({ title, sub }) {
  return (
    <div className="mb-5">
      <h2 className="text-xl font-semibold text-gray-900">{title}</h2>
      {sub && <p className="text-sm text-gray-500 mt-0.5">{sub}</p>}
    </div>
  )
}

const SUGGESTION_STYLES = {
  critical: 'border-red-300 bg-red-50 text-red-700',
  high: 'border-amber-300 bg-amber-50 text-amber-700',
  medium: 'border-slate-300 bg-slate-50 text-slate-700',
  low: 'border-gray-200 bg-gray-50 text-gray-600',
  info: 'border-gray-200 bg-gray-50 text-gray-600',
}

function SuggestionBox({ suggestion }) {
  if (!suggestion) return null
  const cls = SUGGESTION_STYLES[suggestion.level] || SUGGESTION_STYLES.info
  const reasons = suggestion.reasons || []
  return (
    <div className={`rounded-xl border p-4 ${cls}`}>
      <p className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide">
        <Sparkles className="w-4 h-4" aria-hidden="true" /> Suggestion (rule-based)
      </p>
      <p className="text-sm mt-1.5">{suggestion.text}</p>
      {reasons.length > 0 && (
        <details className="mt-2 text-sm">
          <summary className={`cursor-pointer font-medium rounded ${FOCUS}`}>Why</summary>
          <ul className="list-disc pl-5 mt-1 space-y-0.5">
            {reasons.map((r, i) => <li key={i}>{r}</li>)}
          </ul>
        </details>
      )}
    </div>
  )
}

function MiniSeg({ options, value, onChange, disabled, label }) {
  return (
    <div role="group" aria-label={label} className="inline-flex rounded-lg border border-gray-200 overflow-hidden">
      {options.map((o, i) => {
        const selected = value === o
        return (
          <button
            key={o}
            type="button"
            disabled={disabled}
            aria-pressed={selected}
            aria-label={`${label}: ${o}`}
            onClick={() => onChange(o)}
            className={`px-2.5 py-1 text-xs font-medium whitespace-nowrap disabled:opacity-50 disabled:cursor-not-allowed ${i ? 'border-l border-gray-200' : ''} ${selected ? 'bg-red-600 text-white' : 'bg-white text-gray-700 hover:bg-gray-50'} ${FOCUS}`}
          >
            {o}
          </button>
        )
      })}
    </div>
  )
}

function ReportCheckRow({ s, canVerify, canAct, canSplit, saving, onCheck, onSplit }) {
  const [noteOpen, setNoteOpen] = useState(false)
  const [note, setNote] = useState('')
  const reached = s.check?.reached || null
  const meets = s.check?.meetsCaseDefinition || null
  const notCase = checkStatus(s) === 'Not a case'
  const save = (r, m, n = '') => onCheck(s, r, m, n)
  const strike = notCase ? 'line-through text-gray-400' : ''
  return (
    <>
      <tr className={`border-t border-gray-100 align-top ${notCase ? 'bg-gray-50' : ''} ${saving ? 'opacity-60' : ''}`}>
        <td className="px-3 py-3 whitespace-nowrap">
          <div className="text-sm font-medium text-gray-900">{s.channel || s.source}</div>
          {s.source === 'Field' && s.ref ? (
            <Link to={`/reports/${encodeURIComponent(s.ref)}`} className={`font-mono text-xs text-red-700 hover:underline rounded ${FOCUS}`}>{s.ref}</Link>
          ) : (
            <div className="font-mono text-xs text-gray-500">{s.ref || '—'}</div>
          )}
          <div className="text-xs text-gray-400" title={fmtDateTime(s.date)}>{relTime(s.date)}</div>
        </td>
        <td className={`px-3 py-3 text-sm text-gray-700 min-w-[180px] ${strike}`}>
          <div>{s.area || '—'} · {countLabel(s.people, s.disease)}</div>
          <div className="text-xs text-gray-500 mt-0.5">{s.reported || '—'}</div>
          {notCase && <div className="text-xs text-gray-400 no-underline">Not counted in the totals</div>}
        </td>
        <td className="px-3 py-3 text-sm min-w-[150px]"><ReporterContact signal={s} canAct={canAct} /></td>
        <td className="px-3 py-3">
          {canVerify ? (
            <MiniSeg label={`Reporter reached, ${s.ref || s.source}`} options={['Yes', 'No']} value={reached} disabled={saving} onChange={(v) => save(v, meets)} />
          ) : <span className="text-sm text-gray-700">{reached || '—'}</span>}
        </td>
        <td className="px-3 py-3">
          {canVerify ? (
            <MiniSeg label={`Meets case definition, ${s.ref || s.source}`} options={['Yes', 'No', 'Not sure']} value={meets} disabled={saving} onChange={(v) => save(reached, v)} />
          ) : <span className="text-sm text-gray-700">{meets || '—'}</span>}
        </td>
        <td className="px-3 py-3"><CheckPill signal={s} /></td>
        <td className="px-3 py-3 whitespace-nowrap text-right">
          {canVerify && (
            <button type="button" aria-label="Add note to this check" title="Add note" onClick={() => setNoteOpen((v) => !v)} className={`rounded-lg border border-gray-200 p-1.5 text-gray-500 hover:bg-gray-50 hover:text-gray-900 ${FOCUS}`}>
              <FileText className="w-4 h-4" aria-hidden="true" />
            </button>
          )}
          {canSplit && (
            <button type="button" aria-label="Split into its own event" title="Split into its own event" onClick={() => onSplit(s)} className={`ml-1.5 rounded-lg border border-gray-200 p-1.5 text-gray-500 hover:bg-gray-50 hover:text-gray-900 ${FOCUS}`}>
              <Scissors className="w-4 h-4" aria-hidden="true" />
            </button>
          )}
        </td>
      </tr>
      {noteOpen && (
        <tr className="bg-gray-50">
          <td colSpan={7} className="px-3 py-3">
            <div className="flex gap-2 items-start">
              <input value={note} onChange={(e) => setNote(e.target.value)} aria-label="Note" placeholder="Note about this check (kept in the Audit Log)" className={INPUT} />
              <button type="button" disabled={saving || !note.trim()} onClick={() => { save(reached, meets, note.trim()); setNote(''); setNoteOpen(false) }} className={`${BTN} ${PRIMARY} ${FOCUS}`}>Save</button>
            </div>
          </td>
        </tr>
      )}
    </>
  )
}

function KeyCheckLine({ check }) {
  if (!check || !check.total) return null
  const tone = check.met ? 'text-emerald-700' : check.failed ? 'text-red-700' : 'text-gray-600'
  return (
    <p className={`mb-3 text-sm ${tone}`}>
      <span className="font-medium">Key questions: {check.yes} of {check.total} Yes</span>
      <span className="text-gray-500"> · at least {check.needed} needed to start the field investigation</span>
    </p>
  )
}

const DISCARD_REASONS = ['Known false alarm', 'Duplicate of another report', 'Does not meet the case definition']

function DiscardBox({ busy, initial = '', onDiscard, onCancel }) {
  const [reason, setReason] = useState(initial)
  return (
    <div className="mt-3 rounded-xl border border-gray-200 p-4 flex flex-col gap-3">
      <label className="block">
        <span className="block text-sm font-medium text-gray-900 mb-1.5">Why discard? <span className="text-red-700">*</span></span>
        <textarea rows={2} value={reason} onChange={(e) => setReason(e.target.value)} className={INPUT} />
      </label>
      <div className="flex flex-wrap gap-1.5">
        {DISCARD_REASONS.map((r) => (
          <button key={r} type="button" onClick={() => setReason(r)} className={`rounded-full border border-gray-200 px-2.5 py-1 text-xs text-gray-600 hover:bg-gray-50 ${FOCUS}`}>{r}</button>
        ))}
      </div>
      <p className="text-xs text-gray-500">Field reporters get a thank-you note saying it was checked and closed. The event stays in the history as Discarded.</p>
      <div className="flex gap-2">
        <button type="button" disabled={busy || !reason.trim()} onClick={() => onDiscard(reason.trim())} className={`${BTN} ${PRIMARY} ${FOCUS}`}>Discard signal</button>
        <button type="button" disabled={busy} onClick={onCancel} className={`${BTN} ${SECONDARY} ${FOCUS}`}>Cancel</button>
      </div>
    </div>
  )
}

// One field report's disease decision, inside the event (Review Queue). Same panel as the Reports page.
function ReportDiseaseChoice({ reportId, onDecided, onError }) {
  const [cands, setCands] = useState(null)
  const [options, setOptions] = useState([])
  const [saving, setSaving] = useState(false)
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    let live = true
    getReportCandidates(reportId).then((c) => live && setCands(c)).catch(() => live && setFailed(true))
    getDiseaseOptions().then((o) => live && setOptions(o || [])).catch(() => {})
    return () => { live = false }
  }, [reportId])
  async function choose(key) {
    setSaving(true)
    try {
      const r = await setSuspectedDisease(reportId, key)
      // show the new choice on the cards straight away (they were still marking the previous one as Chosen)
      setCands((c) => (c ? { ...c, current: r.suspected_disease || key || null, decidedBy: key ? 'Officer' : 'Rules' } : c))
      getReportCandidates(reportId).then(setCands).catch(() => {})
      onDecided(r)
    } catch (e) {
      onError(e.message || 'Could not save the disease')
    } finally {
      setSaving(false)
    }
  }
  if (failed) return <p className="text-sm text-gray-500">Suggestions could not be loaded just now.</p>
  if (!cands) return <p className="text-sm text-gray-400">Loading suggestions...</p>
  return (
    <DiseaseChoices
      cands={cands}
      current={cands.decidedBy === 'Officer' ? cands.current : null}
      saving={saving}
      onChoose={choose}
      options={options}
      hasCurrent={!!cands.current}
      title={false}
      oneColumn
    />
  )
}

// AI triage step: "Which disease is it?" for the event's field reports (replaces the read-only disease check).
function EventDiseaseDecision({ reports, onDecided, onError }) {
  const [open, setOpen] = useState(reports[0] || null)
  return (
    <section aria-label="Which disease is it" className="rounded-xl border border-gray-200 p-4 sm:p-5">
      <h3 className="text-sm font-semibold text-gray-900">Which disease is it?</h3>
      <p className="text-xs text-gray-500 mt-0.5 mb-4">Case definitions come first, then priority diseases to check, then the AI model's suggestions. Your choice is saved on the report.</p>
      {reports.length === 1 ? (
        <ReportDiseaseChoice reportId={reports[0]} onDecided={(r) => onDecided(r, reports[0])} onError={onError} />
      ) : (
        <div className="divide-y divide-gray-100">
          {reports.map((ref) => (
            <div key={ref} className="py-3 first:pt-0">
              <button type="button" aria-expanded={open === ref} onClick={() => setOpen(open === ref ? null : ref)}
                className={`flex w-full items-center justify-between text-left text-sm font-medium text-gray-900 rounded ${FOCUS}`}>
                <span>Report <span className="font-mono">{ref}</span></span>
                <span className="text-xs font-medium text-red-700">{open === ref ? 'Hide' : 'Choose disease'}</span>
              </button>
              {open === ref && <div className="mt-3"><ReportDiseaseChoice reportId={ref} onDecided={(r) => onDecided(r, ref)} onError={onError} /></div>}
            </div>
          ))}
        </div>
      )}
    </section>
  )
}

// Photos and voice notes sent with a field report. Voice notes are transcribed on the AI server in the background as
// soon as the report arrives; if the page opens before that finishes, it checks again every 20 seconds (up to 5 minutes).
const LANG = { en: 'English', sw: 'Kiswahili' }

function VoiceTranscript({ m, canAct, retrying, onRetry }) {
  const [open, setOpen] = useState(false)
  if (m.transcriptStatus === 'Done' && m.transcript) {
    return (
      <div className="mt-2">
        <button type="button" onClick={() => setOpen(!open)} aria-expanded={open} className={`text-sm font-medium text-red-700 hover:underline rounded ${FOCUS}`}>
          {open ? 'Hide transcript' : 'View transcript'}
        </button>
        {open && (
          <div className="mt-2 rounded-lg bg-white px-3 py-2 text-sm leading-6 text-gray-800">
            <p className="whitespace-pre-wrap">{m.transcript}</p>
            <p className="mt-1 text-xs text-gray-400">Transcribed automatically{LANG[m.language] ? ` from ${LANG[m.language]}` : ''}. Check names and numbers against the recording.</p>
          </div>
        )}
      </div>
    )
  }
  if (m.transcriptStatus === 'No speech') return <p className="mt-2 text-xs text-gray-500">No speech was heard in this recording.</p>
  if (m.transcriptStatus === 'Failed') {
    return (
      <p className="mt-2 text-xs text-gray-500">
        Transcript unavailable.
        {canAct && (
          <button type="button" disabled={retrying} onClick={onRetry} className={`ml-2 font-medium text-red-700 hover:underline rounded ${FOCUS}`}>
            {retrying ? 'Trying…' : 'Try again'}
          </button>
        )}
      </p>
    )
  }
  return null   // still being transcribed: the link appears by itself when the text is ready
}

// fromRef: which report the files came with, shown in each label (KRCS 20 Nov 2026)
function SignalMedia({ eventId, signalId, media, canAct, canAdd = canAct, report, onChanged, fromRef }) {
  const from = fromRef ? ` from ${fromRef}` : ''
  const [items, setItems] = useState(media || [])
  const [viewing, setViewing] = useState(null)
  const [retrying, setRetrying] = useState('')
  useEffect(() => { setItems(media || []) }, [media])
  const waiting = items.some((m) => m.type === 'Voice Note' && m.transcriptStatus === 'Queued')
  useEffect(() => {
    if (!waiting) return undefined
    let tries = 0
    const t = setInterval(async () => {
      tries += 1
      try {
        const ev = await getReviewEvent(eventId)
        const sig = (ev.signals || []).find((x) => x.id === signalId)
        if (sig?.media) setItems(sig.media)
      } catch { /* try again next time */ }
      if (tries >= 15) clearInterval(t)
    }, 20000)
    return () => clearInterval(t)
  }, [waiting, eventId, signalId])

  async function retry(m) {
    setRetrying(m.id)
    try {
      await retryTranscription(m.id)
      setItems((prev) => prev.map((x) => (x.id === m.id ? { ...x, transcriptStatus: 'Queued' } : x)))
    } catch { /* the button stays */ }
    setRetrying('')
  }

  const photos = items.filter((m) => m.type === 'Photo')
  const voices = items.filter((m) => m.type === 'Voice Note')
  const videos = items.filter((m) => m.type === 'Video')
  if (!photos.length && !voices.length && !videos.length) return null
  return (
    <div className="space-y-3">
      {voices.map((m, i) => {
        // the voice note and what was picked from it side by side (KRCS 19 Nov 2026)
        const picked = m.transcriptStatus === 'Done' && m.transcript && m.picked
        return (
          <div key={m.id} className={`grid rounded-xl border border-gray-200 ${picked ? 'md:grid-cols-2' : ''}`}>
            <div className="p-3">
              <div className="mb-2 text-xs font-bold text-gray-900">Voice note{voices.length > 1 ? ` ${i + 1}` : ''}{from}</div>
              <audio controls preload="metadata" src={m.url} className="w-full max-w-md" aria-label="Voice note" />
              <VoiceTranscript m={m} canAct={canAct} retrying={retrying === m.id} onRetry={() => retry(m)} />
            </div>
            {picked && (
              <div className="border-t border-gray-200 p-3 md:border-l md:border-t-0">
                <VoicePicked plain picked={m.picked} report={report} canAdd={canAdd} onAdded={onChanged} />
              </div>
            )}
          </div>
        )
      })}
      {videos.map((m, i) => (
        <div key={m.id} className="rounded-xl border border-gray-200 p-3">
          <div className="mb-2 text-xs font-bold text-gray-900">Video{videos.length > 1 ? ` ${i + 1}` : ''}{from}</div>
          <video controls preload="metadata" src={m.url} className="max-h-80 w-full max-w-md rounded-lg bg-black" aria-label="Video sent with the report" />
        </div>
      ))}
      {photos.length > 0 && (
        <div>
          <div className="mb-2 text-xs font-bold text-gray-900">{photos.length === 1 ? 'Photo' : `${photos.length} photos`}{from}</div>
          <div className="flex flex-wrap gap-2">
            {photos.map((m) => (
              <button key={m.id} type="button" onClick={() => setViewing(m)} className={`overflow-hidden rounded-lg border border-gray-100 ${FOCUS}`} aria-label="Open photo">
                <img src={m.url} alt="Photo sent with the report" loading="lazy" className="h-24 w-24 object-cover sm:h-28 sm:w-28" />
              </button>
            ))}
          </div>
        </div>
      )}
      {viewing && (
        <div role="dialog" aria-modal="true" aria-label="Photo" className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4" onClick={() => setViewing(null)}>
          <img src={viewing.url} alt="Photo sent with the report" className="max-h-[85vh] max-w-full rounded-lg bg-white object-contain" />
          <button type="button" onClick={() => setViewing(null)} className={`absolute right-4 top-4 rounded-full bg-white/90 px-3 py-1 text-sm font-medium text-gray-800 ${FOCUS}`}>Close</button>
        </div>
      )}
    </div>
  )
}

// ---------- AI triage by phone (KRCS 17 Nov 2026, flow agreed with Allan; layout reviewed with Maureen) ----------
// Left: the possible diseases for the whole event (every report combined), short rows with "Why / why not".
// Right: one reporter at a time: call them (Reached / No answer), then their questions.
// The disease is chosen once for the event; the call is the verification of the report. When the reports point to
// different diseases the officer splits one off: the priority / higher-risk one is investigated first.
const ANSWER_OPTIONS = ['Yes', 'No']   // "Didn't know" removed (KRCS 19 Nov 2026)
const DOT = ['bg-emerald-500', 'bg-amber-400', 'bg-amber-400', 'bg-gray-300']

// Why / why not in plain words, from the signs only: no reporter names (KRCS 19 and 20 Nov 2026)
const _cap = (x) => { const t = String(x).trim(); return t ? t[0].toUpperCase() + t.slice(1) : t }
const _clean = (x) => removeEndBracket(String(x)).trim()
function _against(x) {   // short: "No fever" (KRCS 27 Nov 2026)
  const m = afterSaidNo(String(x))
  return m !== undefined ? `No ${_clean(m).toLowerCase()}` : _cap(_clean(x))
}

// "15 signs": the names show on hover, or on tap / keyboard focus (KRCS 27 Nov 2026: the signs someone does not
// have are many and rarely needed, so they are out of the way until asked for)
function HoverList({ items, noun = 'signs' }) {
  if (!items.length) return <span>None</span>
  return (
    <span className="group relative inline-block">
      <span tabIndex={0} className={`cursor-help font-semibold underline decoration-dotted underline-offset-4 rounded ${FOCUS}`}>
        {items.length} {items.length === 1 ? noun.replace(/s$/, '') : noun}
      </span>
      <span role="tooltip" className="pointer-events-none invisible absolute left-0 top-full z-30 mt-1 w-72 rounded-lg border border-gray-200 bg-white p-3 text-sm font-normal text-gray-900 shadow-lg group-hover:visible group-focus-within:visible">
        {_cap(items.join(', '))}
      </span>
    </span>
  )
}

// first two points, the rest on hover
function ShortList({ items }) {
  if (!items.length) return <span>Nothing against it</span>
  return (
    <ul className="list-disc space-y-0.5 pl-4">
      {items.slice(0, 2).map((x) => <li key={x}>{x}</li>)}
      {items.length > 2 && <li className="list-none -ml-4"><HoverList items={items.slice(2)} noun="more" /></li>}
    </ul>
  )
}
function diseaseWhy(d) {
  const signs = [...new Set(d.support.flatMap((s) => s.signs.map((x) => String(x).toLowerCase())))]
  const why = []
  if (signs.length) why.push(`Has ${signs.join(', ')}`)
  why.push(d.level)
  if (d.ageFor) why.push(`More common at age ${d.ageFor} in past clinic visits`)
  if (d.record != null) why.push(`The AI model was right about ${d.record} times in 10 for this in past clinic visits`)
  const not = [...new Set(d.against.map(_against))]
  if (d.ageAgainst) not.push(`Less common at age ${d.ageAgainst}`)
  ;[...new Set((d.unknown || []).map((x) => _clean(x).toLowerCase()))].forEach((x) => not.push(`${_cap(x)}: not known`))
  const ask = [...new Set(d.ask.map((x) => _clean(x).toLowerCase()))]
  if (ask.length) not.push(`Not asked yet: ${ask.join(', ')}`)
  if (d.rulesOut.length) not.push(`Would be ruled out by ${d.rulesOut.map((x) => String(x).toLowerCase()).join(', ')}`)
  return { why, not }
}

// Every symptom of the event's reports in one line: reported, added on the call, and the ones the reporter said no to
function symptomsSummary(reports) {
  const low = (x) => String(x || '').toLowerCase()
  const reported = [...new Set(reports.flatMap((r) => (r.symptoms || []).map(low)))]
  const qs = reports.flatMap((r) => r.questions || [])
  const added = [...new Set(qs.filter((q) => q.answer === 'Yes' && q.source === 'phone').map((q) => low(q.name)))].filter((x) => !reported.includes(x))
  const no = [...new Set(qs.filter((q) => q.answer === 'No').map((q) => low(q.name)))].filter((x) => !reported.includes(x) && !added.includes(x))
  return { reported, added, no }
}

function TriageDisease({ d, chosen, picked, canChoose, onPick, top, canAsk, askBusy, onAsk, askLocked, onUnlock }) {
  const w = diseaseWhy(d)
  const all = canAsk ? d.askItems || [] : []   // "not asked yet" signs the officer can answer here
  const items = askLocked ? [] : all   // after Confirm and save the buttons stay hidden until the officer chooses to edit
  const notLines = all.length ? w.not.filter((x) => !x.startsWith('Not asked yet:')) : w.not
  const id = `dz-${d.key}`
  return (
    <tr className={`align-top ${picked ? 'bg-red-50/40' : ''} ${canChoose ? 'cursor-pointer' : ''}`} onClick={canChoose ? onPick : undefined}>
      <td className="w-10 border border-gray-200 p-3 text-center">
        {canChoose ? (
          <input id={id} type="radio" name="triage-disease" checked={picked} onChange={onPick} className="h-4 w-4 accent-red-600" />
        ) : chosen ? <Check className="mx-auto w-4 h-4 text-red-700" aria-label="Chosen" /> : null}
      </td>
      <td className="border border-gray-200 p-3">
        <label htmlFor={id} className={`text-sm font-bold ${d.rank === 3 ? 'text-gray-700' : 'text-gray-900'} ${canChoose ? 'cursor-pointer' : ''}`}>
          <span className={`mr-2 inline-block h-2.5 w-2.5 rounded-full align-middle ${DOT[d.rank] || DOT[3]}`} aria-hidden="true" />{d.name}
        </label>
        {(top || d.priority || chosen) && (
          <span className="mt-0.5 block text-xs font-semibold text-red-700">{[chosen && 'Chosen', top && 'Top suggestion', d.priority && 'Priority'].filter(Boolean).join(' · ')}</span>
        )}
      </td>
      <td className="border border-gray-200 p-3 text-sm text-gray-900">
        <ul className="list-disc space-y-0.5 pl-4">{w.why.map((x) => <li key={x}>{x}</li>)}</ul>
      </td>
      <td className="border border-gray-200 p-3 text-sm text-gray-900" onClick={(e) => { if (all.length) e.stopPropagation() }}>
        <ShortList items={notLines} />
        {askLocked && all.length > 0 && (
          <div className="mt-2">
            <p className="text-xs font-bold text-gray-900">Not asked yet: {all.map((it) => _cap(_clean(it.name).toLowerCase())).join(', ')}</p>
            <button type="button" onClick={onUnlock} className={`mt-1 text-xs font-semibold text-red-700 underline ${FOCUS}`}>Reached the reporter? Edit</button>
          </div>
        )}
        {items.length > 0 && (
          <div className="mt-2">
            <p className="text-xs font-bold text-gray-900">Not asked yet:</p>
            <ul className="mt-1 space-y-1">
              {items.map((it) => (
                <li key={`${it.ref}:${it.symptom}`} className="flex flex-wrap items-center gap-2">
                  <span className="min-w-0">{_cap(_clean(it.name).toLowerCase())}</span>
                  {['Yes', 'No'].map((v) => (
                    <button key={v} type="button" disabled={!!askBusy} onClick={() => onAsk(it, v)} aria-label={`${v}: ${it.name}`}
                      className={`rounded-md border border-gray-300 px-2 py-0.5 text-xs font-semibold text-gray-900 hover:bg-gray-50 disabled:opacity-50 ${FOCUS}`}>
                      {askBusy === `${it.ref}:${it.symptom}` ? '…' : v}
                    </button>
                  ))}
                </li>
              ))}
            </ul>
          </div>
        )}
      </td>
    </tr>
  )
}

// Verification (step 2): one reporter. Call them, then check the symptoms. The questions show straight away;
// answers the reporter gave when reporting are already filled in, and anything recorded here is saved on the report
// (KRCS 19 Nov 2026). The CHA never sees which diseases a question is for.
function answerNote(q, open = true) {
  if (q.source === 'report') return q.answer === 'No' ? 'Reporter said No when reporting' : 'Reported'
  if (q.source === 'phone') return `Asked${q.by ? ` by ${q.by}` : ''}${q.at ? `, ${relTime(q.at)}` : ''}`
  return open ? 'Not asked yet' : 'Not asked'
}

// part: 'call' (tab 1, the call) or 'symptoms' (tab 2, ask about the symptoms) (Elizabeth, 30 Nov 2026)
function TriageReporter({ r, eventId, canAct, open, busy, busyKey, canAnswer, onCall, onAnswer, onChanged, isCha, part = 'call' }) {
  const rep = r.reporter || {}
  const [mediaOpen, setMediaOpen] = useState(false)
  const [adding, setAdding] = useState(false)
  const [labels, setLabels] = useState(null)
  const [allQs, setAllQs] = useState(false)   // the first 3 symptoms, then the rest on request (KRCS 23 Nov 2026)
  const media = r.media || []
  const photos = media.filter((m) => m.type === 'Photo').length
  const voices = media.filter((m) => m.type === 'Voice Note').length
  const videos = media.filter((m) => m.type === 'Video').length
  const lastReach = r.attempts.filter((a) => a.outcome === 'Reached').slice(-1)[0]
  const misses = r.attempts.filter((a) => a.outcome === 'No answer')
  const tries = r.tryChaAfter || 3
  useEffect(() => { if (adding && !labels) getReferenceLabels().then((l) => setLabels(l?.symptoms || {})).catch(() => setLabels({})) }, [adding, labels])
  const listed = new Set(r.questions.map((q) => q.symptom))
  const first = _firstName(rep.name)
  const askable = canAnswer && r.reached   // the symptom answers are what the reporter said on the call (KRCS 20 Nov 2026)
  const addable = labels ? Object.entries(labels).filter(([id]) => !listed.has(id)).sort((x, y) => String(x[1]).localeCompare(String(y[1]))) : []
  return (
    <div className="rounded-xl border border-gray-200">
      <div className="flex flex-wrap items-start justify-between gap-x-6 gap-y-3 border-b border-gray-100 p-4">
        <div className="min-w-0 flex-1 basis-64">
          <p className="text-sm font-semibold text-gray-900">
            {rep.name}{rep.role && <span className="font-normal text-gray-700"> · {rep.role}</span>}{r.unit && <span className="font-normal text-gray-700"> · {r.unit}</span>}
          </p>
          <p className="mt-0.5 text-sm text-gray-900">
            {[r.symptoms.join(', ') || null, r.people ? countLabel(r.people) : null, r.deaths ? `${r.deaths} ${r.deaths === 1 ? 'death' : 'deaths'}` : null, r.ages, r.place].filter(Boolean).join(' · ') || '—'}
          </p>
          {r.notes && <p className="mt-1 text-sm text-gray-700 italic">“{r.notes}”</p>}
          <p className="mt-0.5 text-xs text-gray-700">
            <Link to={`/reports/${encodeURIComponent(r.ref)}`} className={`font-mono text-red-700 hover:underline rounded ${FOCUS}`}>{r.ref}</Link> · {r.channel || 'Field report'} · {relTime(r.date)}
            {media.length > 0 && (
              <button type="button" onClick={() => setMediaOpen((v) => !v)} className={`ml-2 inline-flex items-center gap-1 font-medium text-gray-700 hover:text-gray-900 rounded ${FOCUS}`}>
                {voices > 0 && <><Mic className="w-3 h-3" aria-hidden="true" />{voices} voice note{voices > 1 ? 's' : ''}</>}
                {voices > 0 && photos > 0 && ' · '}
                {photos > 0 && <><Camera className="w-3 h-3" aria-hidden="true" />{photos} photo{photos > 1 ? 's' : ''}</>}
                {videos > 0 && (voices > 0 || photos > 0) && ' · '}
                {videos > 0 && <><Video className="w-3 h-3" aria-hidden="true" />{videos} video{videos > 1 ? 's' : ''}</>}
              </button>
            )}
          </p>
        </div>
      </div>
      {mediaOpen && (
        <div className="border-b border-gray-100 p-4">
          <SignalMedia eventId={eventId} signalId={r.signal} media={media} canAct={canAct} report={r.ref} onChanged={onChanged} />
        </div>
      )}
      {/* tab 1: the call, in plain words (KRCS 20 Nov 2026: Reached / No answer was not clear to CHAs) */}
      {part === 'call' && (<>
      <div className="p-4">
        <p className="text-sm font-bold text-gray-900">
          Call {first}{rep.phone ? <> on <a href={`tel:${rep.phone}`} className={`inline-flex items-center gap-1 tabular-nums text-red-700 hover:underline rounded ${FOCUS}`}><Phone className="w-3.5 h-3.5" aria-hidden="true" />{rep.phone}</a></> : ''}
        </p>
        {!rep.phone && <p className="text-sm text-gray-700">No phone number on the report. Reach {first} another way, for example through the CHU.</p>}
        {r.reached ? (
          <p className="mt-1 inline-flex items-center gap-1.5 text-sm font-semibold text-emerald-700">
            <Check className="w-4 h-4" aria-hidden="true" />You spoke to {first}{lastReach ? ` ${relTime(lastReach.at)}${lastReach.by ? ` (${lastReach.by})` : ''}` : ''}
          </p>
        ) : (
          <>
            <p className="mt-1 text-sm text-gray-900">
              {misses.length >= tries ? `${first} did not answer after ${tries} tries. You can go on to the questions about this signal without them.`
                : misses.length ? `${first} did not answer (${misses.length} of ${tries} tries). Call again, then say what happened.`
                  : `Did you speak to ${first}?`}
            </p>
            {canAct && open && (
              <div className="mt-2 flex flex-wrap gap-2">
                <button type="button" disabled={busy} onClick={() => onCall(r, 'reached')} className={`${BTN} ${PRIMARY} ${FOCUS} px-3 py-1.5`}>Yes, I spoke to {first}</button>
                <button type="button" disabled={busy} onClick={() => onCall(r, 'no_answer')} className={`${BTN} ${SECONDARY} ${FOCUS} px-3 py-1.5`}>
                  {misses.length ? 'No answer again' : 'No, they did not answer'}
                </button>
              </div>
            )}
          </>
        )}
      </div>
      {!isCha && r.tryCha?.length > 0 && (
        <div className="m-4 mb-0 flex items-start gap-2 rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-900">
          <Info className="w-3.5 h-3.5 mt-0.5 shrink-0" aria-hidden="true" />
          <span>Still not reached. Try the CHA of {r.unit}: {r.tryCha.map((c) => `${c.name}${c.phone ? `, ${c.phone}` : ''}`).join('; ')}.</span>
        </div>
      )}
      {!isCha && r.tryCha?.length > 0 && <div className="h-4" />}
      </>)}
      {/* tab 2: ask about the symptoms */}
      {part === 'symptoms' && (
      <div className="p-4">
        <p className="text-sm font-bold text-gray-900">Ask {first} about these symptoms</p>
        {canAnswer && !r.reached && <p className="mb-1 text-sm text-gray-700">{r.noAnswer >= tries ? `${first} did not answer after ${tries} tries, so there is nothing to ask.` : `These open once you have spoken to ${first} (tab 1).`}</p>}
        {r.questions.length === 0 ? (
          <p className="text-sm text-gray-700">No extra symptoms to ask about. Add one below if the reporter mentions it.</p>
        ) : (
          <table className="w-full border-collapse text-sm">
            <tbody>
              {(allQs ? r.questions : r.questions.slice(0, 3)).map((q) => {
                const fromReport = q.source === 'report'
                return (
                  <tr key={q.symptom} className={`border-t border-gray-100 ${fromReport ? 'bg-gray-50' : ''}`}>
                    <td className="py-2 pr-3 text-gray-900">{q.name}{!isCha && q.diseases?.length > 0 && <span className="block text-xs text-gray-500">For: {q.diseases.join(', ')}</span>}</td>
                    <td className="py-2 pr-3 whitespace-nowrap">
                      {canAnswer ? (
                        <MiniSeg label={q.name} options={ANSWER_OPTIONS} value={ANSWER_OPTIONS.includes(q.answer) ? q.answer : null} disabled={!askable || busyKey === `${r.ref}:${q.symptom}`}
                          onChange={(v) => onAnswer(r, q, v === q.answer && q.source === 'phone' ? '' : v)} />
                      ) : <span className="text-gray-900">{q.answer || '—'}</span>}
                    </td>
                    <td className={`py-2 text-xs ${fromReport ? 'font-semibold text-gray-900' : 'text-gray-700'}`}>{answerNote(q, canAnswer)}</td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        )}
        {r.questions.length > 3 && (
          <button type="button" onClick={() => setAllQs((v) => !v)} className={`mt-2 text-sm font-semibold text-red-700 hover:underline rounded ${FOCUS}`}>
            {allQs ? 'Show fewer' : `Show all ${r.questions.length} symptoms`}
          </button>
        )}
        {askable && (adding ? (
          <div className="mt-3 flex flex-wrap items-center gap-2">
            <select autoFocus defaultValue="" aria-label="Add a symptom" disabled={!labels}
              onChange={(e) => { if (e.target.value) { onAnswer(r, { symptom: e.target.value, name: labels[e.target.value] }, 'Yes'); setAdding(false) } }}
              className="w-full sm:w-72 rounded-lg border border-gray-200 bg-white px-3 py-2 text-sm">
              <option value="" disabled>{labels ? 'Select the symptom…' : 'Loading…'}</option>
              {addable.map(([id, name]) => <option key={id} value={id}>{name}</option>)}
            </select>
            <button type="button" onClick={() => setAdding(false)} className="text-sm font-medium text-gray-700 hover:text-gray-900">Cancel</button>
          </div>
        ) : (
          <button type="button" onClick={() => setAdding(true)} className={`mt-3 text-sm font-semibold text-red-700 hover:underline rounded ${FOCUS}`}>+ Add another symptom the reporter mentions</button>
        ))}
      </div>
      )}
    </div>
  )
}
const _firstName = (n) => String(n || 'the reporter').split(' ')[0]

function TriageRisk({ risk, event, open: openProp, onToggle }) {
  const [openOwn, setOpenOwn] = useState(false)
  const open = openProp ?? openOwn   // the header controls it, so only one panel is open at a time
  const setOpen = onToggle || (() => setOpenOwn((v) => !v))
  const btnRef = useRef(null)
  const [pos, setPos] = useState(null)
  // The panel is fixed to the screen and kept inside it: wherever the button sits in the banner, on any screen width,
  // it is never cut off at the right edge (KRCS 16 Dec 2026).
  useEffect(() => {
    if (!open) return undefined
    function place() {
      const el = btnRef.current
      if (!el) return
      const r = el.getBoundingClientRect()
      const width = Math.min(560, window.innerWidth - 32)
      const left = Math.max(16, Math.min(r.left, window.innerWidth - width - 16))
      const top = Math.min(r.bottom + 8, window.innerHeight - 160)
      setPos({ left, top, width, maxHeight: window.innerHeight - top - 16 })
    }
    place()
    window.addEventListener('resize', place)
    window.addEventListener('scroll', place, true)
    return () => { window.removeEventListener('resize', place); window.removeEventListener('scroll', place, true) }
  }, [open])
  if (!risk) return null
  return (
    <div className="relative shrink-0">
      <button ref={btnRef} type="button" aria-expanded={open} onClick={() => setOpen()}
        className={`inline-flex items-center gap-2 rounded-lg border border-gray-200 bg-white px-3 py-1.5 text-sm hover:bg-gray-50 ${FOCUS}`}>
        <span className="text-gray-500">Risk</span><span className="font-semibold tabular-nums text-gray-900">{risk.score}</span>
        <ChevronDown className={`w-4 h-4 text-gray-400 transition-transform ${open ? 'rotate-180' : ''}`} aria-hidden="true" />
      </button>
      {open && pos && (
        // dark text: the banner's is white
        <div style={{ left: pos.left, top: pos.top, width: pos.width, maxHeight: pos.maxHeight }}
          className="fixed z-50 overflow-y-auto rounded-xl border border-gray-200 bg-white p-4 text-gray-900 shadow-lg">
          <ul className="grid gap-3 sm:grid-cols-2">
            {(risk.parts || []).map((p) => (
              <li key={p.key} className="text-sm">
                <div className="flex justify-between gap-3"><span className="font-medium text-gray-900">{p.label}</span><span className="tabular-nums"><b>{p.points % 1 ? p.points.toFixed(1) : p.points}</b><span className="text-gray-400"> / {p.max}</span></span></div>
                <p className="text-xs text-gray-500">{String(p.why || '').split(/;\s+/).filter(Boolean).join(' · ')}</p>
              </li>
            ))}
          </ul>
          {risk.action && <p className="mt-3 rounded-lg bg-gray-50 px-3 py-2 text-sm"><span className="text-xs text-gray-500">Recommended action: </span>{risk.action}</p>}
          <p className="mt-3 text-xs text-gray-700">What the local context means for this disease: open "Is this likely to be real?" and choose Show full context.</p>
        </div>
      )}
    </div>
  )
}

// ---------- Verification (step 2): the CHA, or an officer (KRCS 19 Nov 2026) ----------
// Call each reporter and check the symptoms, answer the questions every signal has, then Confirm and save: the
// officers are told and choose the disease in AI triage. No diseases are shown here.
// Verification and AI triage data, fetched once in the background when the event opens, so those tabs open at once
// (KRCS 20 Nov 2026). Kept for 30 seconds; every change reloads it fresh.
const triageCache = new Map()
function loadTriage(id, fresh = false) {
  const hit = triageCache.get(id)
  if (!fresh && hit && Date.now() - hit.at < 30000) return hit.p
  const p = getTriage(id)
  triageCache.set(id, { at: Date.now(), p })
  p.catch(() => triageCache.delete(id))
  return p
}

// Tabs with a curved top, the open one joined to the page below (Elizabeth, 19 Nov 2026)
function CurvedTabs({ label, tabs, value, onChange }) {
  return (
    <div role="tablist" aria-label={label} className="mb-6 flex gap-1 overflow-x-auto overflow-y-hidden border-b border-gray-300">
      {tabs.map((t) => {
        const on = t.key === value
        return (
          <button key={t.key} type="button" role="tab" aria-selected={on} disabled={t.disabled} title={t.disabled ? t.why : undefined}
            onClick={() => onChange(t.key)}
            className={`-mb-px inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-t-xl border px-4 py-2.5 text-sm ${FOCUS} ${on
              ? 'border-gray-300 border-b-white bg-white font-semibold text-red-700'
              : 'border-transparent font-medium text-gray-700 hover:bg-gray-50 hover:text-gray-900'} disabled:cursor-not-allowed disabled:text-gray-400 disabled:hover:bg-transparent`}>
            {t.done && <Check className="w-3.5 h-3.5 text-emerald-600" aria-hidden="true" />}
            {t.label}
          </button>
        )
      })}
    </div>
  )
}

function VerificationStep({ event, inv, signals, onInv, onSaved, onError, onDiscard, discardBusy, next, onNext }) {
  const [data, setDataRaw] = useState(null)
  const setData = useCallback((d) => { if (d) triageCache.set(event.id, { at: Date.now(), p: Promise.resolve(d) }); setDataRaw(d) }, [event.id])
  const [failed, setFailed] = useState('')
  const [busy, setBusy] = useState(false)
  const [busyKey, setBusyKey] = useState('')
  const [vtab, setVtab] = useState('call')   // 1. call the reporter · 2. ask about the symptoms · 3. questions about this signal (Elizabeth, 30 Nov 2026)
  const [discarding, setDiscarding] = useState(false)
  const load = useCallback(() => getTriage(event.id).then((d) => { triageCache.set(event.id, { at: Date.now(), p: Promise.resolve(d) }); setData(d) })
    .catch((e) => setFailed(e.message || 'Could not load the reports.')), [event.id])
  // first load from what Signal captured already fetched in the background (KRCS 20 Nov 2026)
  useEffect(() => { loadTriage(event.id).then(setData).catch(() => load()) }, [event.id]) // eslint-disable-line react-hooks/exhaustive-deps

  const isCha = !!inv.isCha
  const canVerify = !!inv.canVerify
  const reports = data?.reports || []
  const cbs = signals.filter((s) => s.source === 'CBS')
  const questions = (inv.questions || []).filter((q) => q.stage === 'CHA')
  const chosen = !!data?.locked && reports.length > 0   // the officer chose the disease: answers are kept as they are
  const open = event.status === 'New' && !chosen
  const editable = canVerify && open
  const tries = data?.tryChaAfter || 3
  const waiting = reports.filter((r) => !r.reached && r.noAnswer < tries)
  const unanswered = questions.filter((q) => !q.answer)
  const symptomsLeft = reports.filter((r) => r.reached).reduce((n, r) => n + r.questions.filter((q) => !q.answer).length, 0)
  const ready = waiting.length === 0 && unanswered.length === 0

  async function call(r, outcome) {
    setBusy(true)
    try { setData(await logTriageCall(event.id, r.signal, outcome)); onSaved(false) } catch (e) { onError(e.message || 'Could not save the call') } finally { setBusy(false) }
  }
  async function answerSymptom(r, q, value) {
    setBusyKey(`${r.ref}:${q.symptom}`)
    try { setData(await answerByPhone(event.id, r.ref, q.symptom, value)) } catch (e) { onError(e.message || 'Could not save the answer') } finally { setBusyKey('') }
  }
  async function answerQuestion(n, value) {
    setBusyKey(`q-${n}`)
    try { onInv(await answerVerification(event.id, n, value)) } catch (e) { onError(e.message || 'Could not save the answer') } finally { setBusyKey('') }
  }
  async function confirm() {
    setBusy(true)
    try { setData(await confirmVerification(event.id)); onSaved(true) } catch (e) { onError(e.message || 'Could not confirm') } finally { setBusy(false) }
  }

  if (failed) return <div className={card}><PanelHeader title="Verification" /><p className="text-sm text-red-700">{failed}</p></div>
  if (!data) return <div className={card}><PanelHeader title="Verification" /><p className="text-sm text-gray-700">Loading the reports…</p></div>

  // nothing to do here (verified, or not this user's step): the short read-only view (KRCS 23 Nov 2026)
  if (!editable) return <VerifiedCompact inv={inv} reports={reports} cbs={cbs} cbsCalls={data.cbsCalls} next={next} onNext={onNext} />

  const left = [
    waiting.length ? `speak to ${waiting.map((r) => _firstName(r.reporter?.name)).join(', ')} (or try ${tries} times with no answer)` : null,
    unanswered.length ? `${unanswered.length} question${unanswered.length === 1 ? '' : 's'} left` : null,
  ].filter(Boolean)

  return (
    <div className={card}>
      <PanelHeader title="Verification" />
      {inv.verified && (
        <p className="mb-5 rounded-lg border border-emerald-300 px-4 py-3 text-sm text-gray-900">
          <span className="font-semibold text-emerald-800">✓ Verified</span> by <span className="font-semibold">{inv.verified.by || '—'}</span> on {fmtDateTime(inv.verified.on)}.
          {isCha ? ' Sent to the surveillance officer for AI triage. The answers can no longer change.' : ' The answers below can no longer change.'}
        </p>
      )}

      <CurvedTabs label="Verification" value={vtab} onChange={setVtab} tabs={[
        { key: 'call', label: '1. Call the reporter', done: reports.length > 0 && waiting.length === 0 },
        { key: 'symptoms', label: '2. Ask about the symptoms', done: reports.length > 0 && waiting.length === 0 && symptomsLeft === 0 },
        { key: 'questions', label: '3. Questions about this signal', done: questions.length > 0 && unanswered.length === 0 },
      ]} />

      {vtab === 'call' && (
      <>
      <div className="space-y-3">
        {reports.map((r) => (
          <TriageReporter key={r.ref} r={{ ...r, tryChaAfter: tries }} eventId={event.id} canAct={editable} open={open} busy={busy} busyKey={busyKey}
            canAnswer={editable} onCall={call} onAnswer={answerSymptom} onChanged={load} isCha={isCha} />
        ))}
        {cbs.map((sg) => (
          <div key={sg.id} className="rounded-xl border border-gray-200 p-4">
            <p className="text-sm font-semibold text-gray-900">CBS case {sg.ref || '—'} <span className="font-normal text-gray-700">· CBS volunteer</span></p>
            <p className="mt-0.5 text-sm text-gray-900">{[sg.reported, sg.people ? countLabel(sg.people) : null, sg.area].filter(Boolean).join(' · ') || '—'}</p>
            <div className="mt-2 text-sm"><CbsContact signal={sg} canAct={canVerify} /></div>
            <CbsCall c={data.cbsCalls?.[sg.id]} tries={tries} busy={busy} canAct={editable} onCall={(outcome) => call({ signal: sg.id }, outcome)} />
          </div>
        ))}
      </div>
      <div className="mt-6 flex flex-wrap items-center justify-between gap-3 border-t border-gray-100 pt-5">
        <p className="text-sm text-gray-700">{editable && waiting.length ? `Still to do here: speak to ${waiting.map((r) => _firstName(r.reporter?.name)).join(', ')}, or try ${tries} times with no answer.` : ''}</p>
        <button type="button" onClick={() => setVtab('symptoms')} className={`${BTN} ${PRIMARY} ${FOCUS}`}>Next →</button>
      </div>
      </>
      )}

      {vtab === 'symptoms' && (
      <>
      <div className="space-y-3">
        {reports.map((r) => (
          <TriageReporter key={r.ref} part="symptoms" r={{ ...r, tryChaAfter: tries }} eventId={event.id} canAct={editable} open={open} busy={busy} busyKey={busyKey}
            canAnswer={editable} onCall={call} onAnswer={answerSymptom} onChanged={load} isCha={isCha} />
        ))}
        {reports.length === 0 && <p className="text-sm text-gray-700">No field reports to ask about.</p>}
      </div>
      <div className="mt-6 flex flex-wrap items-center justify-between gap-3 border-t border-gray-100 pt-5">
        <button type="button" onClick={() => setVtab('call')} className={`text-sm font-medium text-gray-700 hover:text-gray-900 underline underline-offset-2 rounded ${FOCUS}`}>← Back to the call</button>
        <div className="flex flex-wrap items-center gap-3">
          <p className="text-sm text-gray-700">{editable && symptomsLeft ? `${symptomsLeft} symptom${symptomsLeft === 1 ? '' : 's'} not asked yet.` : ''}</p>
          <button type="button" onClick={() => setVtab('questions')} className={`${BTN} ${PRIMARY} ${FOCUS}`}>Next →</button>
        </div>
      </div>
      </>
      )}

      {vtab === 'questions' && (
      <>
      <table className="w-full border-collapse text-sm">
        <tbody>
          {questions.map((q, i) => (
            <tr key={q.n} className="border-t border-gray-100">
              <td className="w-14 px-2 py-2.5 text-center align-middle font-semibold text-gray-900">{roman(i + 1)}.</td>
              <td className="px-3 py-2.5 text-gray-900">{q.question}{q.why && <span className="block text-xs text-gray-700">{q.why}</span>}</td>
              <td className="px-3 py-2.5 whitespace-nowrap">
                {editable ? (
                  <MiniSeg label={q.question} options={['Yes', 'No']} value={['Yes', 'No'].includes(q.answer) ? q.answer : null} disabled={busyKey === `q-${q.n}`} onChange={(v) => answerQuestion(q.n, v)} />
                ) : <span className="font-semibold text-gray-900">{q.answer || '—'}</span>}
              </td>
            </tr>
          ))}
        </tbody>
      </table>

      <div className="mt-6 flex flex-wrap items-center justify-between gap-3 border-t border-gray-100 pt-5">
        <button type="button" onClick={() => setVtab('symptoms')} className={`text-sm font-medium text-gray-700 hover:text-gray-900 underline underline-offset-2 rounded ${FOCUS}`}>← Back to the symptoms</button>
        {editable && (
          <div className="flex flex-wrap items-center gap-3">
            <p className="text-sm text-gray-700">
              {ready ? (isCha ? 'Ready. The surveillance officer is emailed when you confirm.' : 'Ready to confirm.') : `Still to do: ${left.join('; ')}.`}
            </p>
            {onDiscard && !discarding && (
              <button type="button" disabled={busy || discardBusy} onClick={() => setDiscarding(true)} className={`text-sm font-medium text-gray-700 hover:text-gray-900 underline underline-offset-2 rounded ${FOCUS}`}>
                Already a known false alarm? Discard signal
              </button>
            )}
            <button type="button" disabled={busy || !ready} onClick={confirm} className={`${BTN} ${PRIMARY} ${FOCUS}`}>
              {busy ? 'Saving…' : 'Confirm and save'}
            </button>
          </div>
        )}
      </div>
      {editable && onDiscard && discarding && <DiscardBox busy={discardBusy} onDiscard={onDiscard} onCancel={() => setDiscarding(false)} />}
      </>
      )}
      {!isCha && inv.verificationDone && (
        <div className="mt-6 flex justify-end border-t border-gray-100 pt-5">
          <span className="text-sm text-gray-700">Next: choose the disease in AI triage (step 3).</span>
        </div>
      )}
    </div>
  )
}

// A short list: the first 3, then the rest on request (KRCS 23 Nov 2026)
// What Verification found, read only and short (KRCS 23 Nov 2026): who verified and whom they spoke to, the
// symptoms asked on the call (first 3, then the rest) and the answer to each question about the signal.
const _redFlagQ = (q) => q.redFlag ?? String(q.kind || '').toLowerCase().includes('red')
// i, ii, iii … for the questions about this signal (KRCS 1 Dec 2026)
function roman(n) {
  return [[10, 'x'], [9, 'ix'], [5, 'v'], [4, 'iv'], [1, 'i']].reduce((out, [v, r]) => { while (n >= v) { out += r; n -= v } return out }, '')
}

// the call to a CBS volunteer, recorded like a CHP's (KRCS 30 Nov 2026); not needed to confirm
function CbsCall({ c, tries, busy, canAct, onCall }) {
  if (!c) return null
  if (c.reached) {
    return (
      <p className="mt-2 inline-flex items-center gap-1.5 text-sm font-semibold text-emerald-700">
        <Check className="w-4 h-4" aria-hidden="true" />You spoke to the CBS volunteer{c.last ? ` ${relTime(c.last.at)}${c.last.by ? ` (${c.last.by})` : ''}` : ''}
      </p>
    )
  }
  return (
    <div className="mt-2">
      <p className="text-sm text-gray-900">
        {c.noAnswer >= tries ? `The CBS volunteer did not answer after ${tries} tries. You can go on without them.`
          : c.noAnswer ? `The CBS volunteer did not answer (${c.noAnswer} of ${tries} tries). Call again, then say what happened.`
            : 'Did you speak to the CBS volunteer?'}
      </p>
      {canAct && c.noAnswer < tries && (
        <div className="mt-2 flex flex-wrap gap-2">
          <button type="button" disabled={busy} onClick={() => onCall('reached')} className={`${BTN} ${PRIMARY} ${FOCUS} px-3 py-1.5`}>Yes, I spoke to them</button>
          <button type="button" disabled={busy} onClick={() => onCall('no_answer')} className={`${BTN} ${SECONDARY} ${FOCUS} px-3 py-1.5`}>
            {c.noAnswer ? 'No answer again' : 'No, they did not answer'}
          </button>
        </div>
      )}
    </div>
  )
}

function VerifiedCompact({ inv, reports, cbs = [], cbsCalls = {}, next, onNext }) {
  const questions = (inv.questions || []).filter((q) => q.stage === 'CHA')
  const one = reports.length === 1 ? reports[0] : null
  const TH = 'w-2/5 border border-gray-200 bg-gray-50 px-3 py-2.5 text-left align-top font-bold text-gray-900'
  const call = (r) => {
    const first = _firstName(r.reporter?.name)
    return r.reached ? `Spoke to ${first}` : r.noAnswer ? `${first} did not answer after ${r.noAnswer} ${r.noAnswer === 1 ? 'try' : 'tries'}` : `${first} not called yet`
  }
  return (
    <div className={card}>
      <h2 className="text-xl font-semibold text-gray-900">Verification</h2>
      <p className="mt-1 mb-4 text-sm text-gray-900">
        {inv.verified ? null : 'Not verified yet. The CHA calls the reporter and answers the questions below.'}
      </p>
      <table className="w-full border-collapse text-sm">
        <tbody>
          {reports.map((r) => {
            const sx = symptomsSummary([r])   // Has / Does not have, the "not" ones on hover (KRCS 27 Nov 2026)
            const ref = one ? '' : ` (${r.ref})`
            return (
              <Fragment key={r.ref}>
                {!one && (
                  <tr><th scope="row" className={TH}>Call ({r.ref})</th><td className={TD}>{call(r)}</td></tr>
                )}
                <tr>
                  <th scope="row" className={TH}>Has{ref}</th>
                  <td className={TD}>{_cap([...sx.reported, ...sx.added].join(', ')) || 'None reported'}</td>
                </tr>
                <tr>
                  <th scope="row" className={TH}>Does not have{ref}</th>
                  <td className={TD}><HoverList items={sx.no} /></td>
                </tr>
              </Fragment>
            )
          })}
          {cbs.map((sg) => (
            <tr key={sg.id}><th scope="row" className={TH}>CBS case {sg.ref || '—'}</th><td className={TD}>{
              cbsCalls?.[sg.id]?.reached ? 'Spoke to the CBS volunteer'
                : cbsCalls?.[sg.id]?.noAnswer ? `The CBS volunteer did not answer after ${cbsCalls[sg.id].noAnswer} ${cbsCalls[sg.id].noAnswer === 1 ? 'try' : 'tries'}`
                  : "Checked through CBS (the volunteer's contact is in CBS)"}</td></tr>
          ))}
          {questions.map((q) => {
            const red = q.answer === 'Yes' && _redFlagQ(q)
            return (
              <tr key={q.n}>
                <th scope="row" className={TH}>{q.question.split('(')[0].replace('?', '').trim()}</th>
                <td className={`${TD} ${red ? 'text-red-700' : ''}`}><b>{q.answer || 'Not answered'}</b>{red && ' · red flag'}</td>
              </tr>
            )
          })}
        </tbody>
      </table>
      {next && (
        <div className="mt-6 flex justify-end">
          <button type="button" onClick={onNext} className={`${BTN} ${PRIMARY} ${FOCUS}`}>{next} →</button>
        </div>
      )}
    </div>
  )
}

// AI triage in four tabs (Elizabeth, 19 Nov 2026): 1. what the CHA found, 2. choose the disease, then for a priority
// disease 3. its questions and 4. the next step (renderPart draws those two from VerificationPanel)
function TriagePanel({ event, canAct, onConfirmed, onNext, onError, onDiscard, onSplit, onReferred, busy: pageBusy, renderPart }) {
  const [data, setDataRaw] = useState(null)
  const setData = useCallback((d) => { if (d) triageCache.set(event.id, { at: Date.now(), p: Promise.resolve(d) }); setDataRaw(d) }, [event.id])
  const [failed, setFailed] = useState('')
  const [busy, setBusy] = useState(false)
  const [pending, setPending] = useState(null)   // {key, name}: waiting for the officer's confirmation
  const [overrideReason, setOverrideReason] = useState('')   // why not the AI's top suggestion (AUD-01)
  const [options, setOptions] = useState([])
  const [other, setOther] = useState(false)
  const [discarding, setDiscarding] = useState(false)
  const [ttab, setTtab] = useState(null)   // null: the tab the event is at
  const [askOpen, setAskOpen] = useState(false)   // the officer chose to edit after Confirm and save
  const [askBusy, setAskBusy] = useState('')   // "report:symptom" being saved from the disease table

  const load = useCallback(() => getTriage(event.id).then((d) => { triageCache.set(event.id, { at: Date.now(), p: Promise.resolve(d) }); setData(d) })
    .catch((e) => setFailed(e.message || 'AI triage could not be loaded.')), [event.id])
  useEffect(() => { loadTriage(event.id).then(setData).catch(() => load()) }, [event.id]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { getDiseaseOptions().then((o) => setOptions(o || [])).catch(() => {}) }, [])

  const reports = data?.reports || []
  const open = ['New', 'Verified'].includes(event.status)
  const queue = new Set(data?.queueDiseases || [])

  async function askAbout(item, value) {   // Yes or No for a sign that was not asked yet (KRCS 14 Dec 2026)
    setAskBusy(`${item.ref}:${item.symptom}`)
    try { setData(await answerByPhone(event.id, item.ref, item.symptom, value)) } catch (e) { onError(e.message || 'Could not save the answer') } finally { setAskBusy('') }
  }

  async function confirm() {
    setBusy(true)
    try {
      const res = await confirmTriageDisease(event.id, picked.key, overriding ? overrideReason.trim() : '')
      setPending(null)
      setOverrideReason('')
      await load()
      if (res.pathway !== 'Referral') setTtab('questions')
      onConfirmed(res)
    } catch (e) { onError(e.message || 'Could not save the disease') } finally { setBusy(false) }
  }

  if (failed) return <div className={card}><PanelHeader title="AI triage" /><p className="text-sm text-red-700">{failed}</p></div>
  if (!data) return <div className={card}><PanelHeader title="AI triage" /><p className="text-sm text-gray-400">Loading the reports and suggestions...</p></div>

  // the disease is chosen once Verification (step 2) is confirmed (KRCS 19 Nov 2026)
  const canChoose = data.canChoose && open && !!data.verificationDone
  const aiTop = (data.diseases || []).find((d) => d.key === data.aiTop)
  // the AI's top suggestion is picked to start with; the officer can pick another row (KRCS 23 Nov 2026)
  const topRow = aiTop || (data.diseases || [])[0]
  // once confirmed, the confirmed disease stays selected when the officer comes back (KRCS 14 Dec 2026)
  const confirmedRow = data.confirmed && data.current
    ? (data.diseases || []).find((d) => d.key === data.current) || options.find((o) => o.key === data.current) : null
  const picked = pending || (data.confirmed && data.current ? { key: data.current, name: confirmedRow?.name || data.current }
    : canChoose && topRow ? { key: topRow.key, name: topRow.name } : null)
  const overriding = !!(picked && data.aiTop && picked.key !== data.aiTop && !(data.confirmed && picked.key === data.current && !pending))
  const conflict = data.conflict
  const priorityChosen = !!data.confirmed && data.pathway !== 'Referral' && !!renderPart
  const referral = !!data.confirmed && data.pathway === 'Referral'   // non-priority disease: refer the person here (KRCS 20 Nov 2026)
  const atTab = priorityChosen ? 'questions' : referral ? 'refer' : 'disease'
  const cur = ttab && (priorityChosen || !['questions', 'decide'].includes(ttab)) && (referral || ttab !== 'refer') ? ttab : atTab
  const nextBtn = (to, label) => (
    <div className="mt-6 flex justify-end border-t border-gray-100 pt-5">
      <button type="button" onClick={() => setTtab(to)} className={`${BTN} ${PRIMARY} ${FOCUS}`}>{label} →</button>
    </div>
  )

  return (
    <div className={`${card} relative`}>
      <div className="mb-5">
        <h2 className="text-xl font-semibold text-gray-900">AI triage</h2>
      </div>

      <CurvedTabs label="AI triage" value={cur} onChange={setTtab} tabs={[
        { key: 'disease', label: '1. Choose the disease', done: !!data.confirmed },
        ...(data.pathway === 'Referral' ? [
          { key: 'refer', label: '2. Refer the person', disabled: !referral, why: 'Choose the disease first', done: event.status === 'Closed' },
        ] : [
          { key: 'questions', label: '2. Answer its questions', disabled: !priorityChosen, why: 'Choose a priority disease first' },
          { key: 'decide', label: '3. Decide the next step', disabled: !priorityChosen, why: 'Choose a priority disease first' },
        ]),
      ]} />

      {cur === 'refer' && referral && <ReferralStep event={event} canAct={canAct} onError={onError} onSent={onReferred} />}
      {cur === 'questions' && priorityChosen && renderPart('questions', () => setTtab('decide'))}
      {cur === 'decide' && priorityChosen && renderPart('decide')}

      {cur === 'disease' && (
      <>
      <section aria-label="Choose the disease">
        {!data.verificationDone && open && (
          <p className="mt-2 text-sm font-semibold text-gray-900">Waiting for verification (step 2). You can choose the disease once the CHA confirms.</p>
        )}
        {conflict && open && (
          <div className="mt-3 flex items-start gap-2 rounded-lg border border-amber-300 px-3 py-2 text-sm text-gray-900">
            <AlertTriangle className="w-4 h-4 mt-0.5 shrink-0 text-amber-600" aria-hidden="true" />
            <div>
              <p>The reports point to different diseases: {conflict.reports.map((x) => `${x.ref} to ${x.disease}`).join(', ')}.
                Split {conflict.split.ref} into its own event: this one is investigated first, then come back to it.</p>
              {canAct && (
                <button type="button" disabled={pageBusy} onClick={() => onSplit(conflict.split)} className={`mt-1 inline-flex items-center gap-1 font-semibold text-red-700 underline underline-offset-2 rounded ${FOCUS}`}>
                  <Scissors className="w-3 h-3" aria-hidden="true" /> Split {conflict.split.ref} into its own event
                </button>
              )}
            </div>
          </div>
        )}
        {data.diseases.length ? (
          <div className="mt-3 overflow-x-auto">
            <table className="w-full border-collapse text-left">
              <thead>
                <tr className="text-sm text-gray-900">
                  <th className="w-10 border border-gray-200 bg-gray-50 p-3"><span className="sr-only">Pick</span></th>
                  <th className="border border-gray-200 bg-gray-50 p-3 font-bold">Disease</th>
                  <th className="border border-gray-200 bg-gray-50 p-3 font-bold">Why</th>
                  <th className="border border-gray-200 bg-gray-50 p-3 font-bold">Why not</th>
                </tr>
              </thead>
              <tbody>
                {data.diseases.map((d) => (
                  <TriageDisease key={d.key} d={d} top={d.key === data.aiTop} chosen={data.current === d.key && data.confirmed}
                    picked={picked?.key === d.key} canChoose={canChoose} onPick={() => setPending({ key: d.key, name: d.name })}
                    canAsk={!!canAct && open} askBusy={askBusy} onAsk={askAbout}
                    askLocked={!!data.verified && !askOpen} onUnlock={() => setAskOpen(true)} />
                ))}
              </tbody>
            </table>
            <p className="mt-2 flex flex-wrap gap-x-4 text-xs text-gray-700">
              <span className="inline-flex items-center gap-1.5"><span className="h-2.5 w-2.5 rounded-full bg-emerald-500" aria-hidden="true" />Meets the case definition</span>
              <span className="inline-flex items-center gap-1.5"><span className="h-2.5 w-2.5 rounded-full bg-amber-400" aria-hidden="true" />Possible, or suggested by the AI model</span>
              <span className="inline-flex items-center gap-1.5"><span className="h-2.5 w-2.5 rounded-full bg-gray-300" aria-hidden="true" />Less likely</span>
            </p>
          </div>
        ) : <p className="mt-3 text-sm text-gray-700">No suggestions yet. Choose from all diseases.</p>}
        {canChoose && (other || !data.diseases.length ? (
          <div className="mt-2 flex flex-wrap items-center gap-2">
            <select autoFocus={other} value={picked && !data.diseases.some((d) => d.key === picked.key) ? picked.key : ''} aria-label="Choose another disease"
              onChange={(e) => { const o = options.find((x) => x.key === e.target.value); if (o) setPending({ key: o.key, name: o.name }) }}
              className="w-full sm:w-72 rounded-lg border border-gray-200 bg-white px-3 py-2 text-sm">
              <option value="" disabled>Select a disease...</option>
              {options.map((o) => <option key={o.key} value={o.key}>{o.name}</option>)}
            </select>
            {data.diseases.length > 0 && <button type="button" onClick={() => { setOther(false); setPending(null) }} className="text-xs font-medium text-gray-700 hover:text-gray-900">Cancel</button>}
          </div>
        ) : (
          <button type="button" onClick={() => setOther(true)} className="mt-2 text-sm font-medium text-red-700 hover:underline">None of these? Choose another disease</button>
        ))}

        {/* the choice and Confirm are always here; a reason is asked only when it is not the top suggestion (KRCS 23 Nov 2026) */}
        {canChoose && (
          <div className="mt-5 border-t border-gray-200 pt-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <p className="text-sm text-gray-900">
                {picked ? <><b>Your choice: {picked.name}</b>{' '}— {queue.has(picked.key) ? 'a priority disease: its questions come next.' : 'not a priority disease: you refer the person next (still counted in Epi Trends).'}</>
                  : 'Pick a disease above.'}
              </p>
              <button type="button" disabled={busy || !picked || (overriding && !overrideReason.trim())} onClick={confirm} className={`${BTN} ${PRIMARY} ${FOCUS}`}>{busy ? 'Saving...' : 'Confirm'}</button>
            </div>
            {overriding && (
              <label className="mt-3 block">
                <span className="block text-sm font-bold text-gray-900">Why not {aiTop?.name || 'the top suggestion'}? <span className="text-red-700">*</span></span>
                <textarea rows={2} value={overrideReason} onChange={(e) => setOverrideReason(e.target.value)} className={`${INPUT} mt-1`}
                  placeholder="Your reason will help in model retraining" />
              </label>
            )}
          </div>
        )}
      </section>

      {priorityChosen && nextBtn('questions', 'Next: answer its questions')}
      {!(data.confirmed && data.pathway !== 'Referral') && (
      <div className="mt-6 flex items-center justify-between gap-3 flex-wrap border-t border-gray-100 pt-4">
        {canAct && open && !discarding ? (
          <button type="button" disabled={pageBusy} onClick={() => setDiscarding(true)} className={`text-sm font-medium text-gray-500 hover:text-gray-900 underline underline-offset-2 rounded ${FOCUS}`}>
            Duplicate, wrong number or not a real case? Discard with a reason
          </button>
        ) : <span />}
        {data.confirmed && data.pathway === 'Referral' ? (
          <button type="button" onClick={() => setTtab('refer')} className={`${BTN} ${PRIMARY} ${FOCUS}`}>Next: refer the person →</button>
        ) : <span />}
      </div>
      )}
      {canAct && open && discarding && <DiscardBox busy={pageBusy} onDiscard={onDiscard} onCancel={() => setDiscarding(false)} />}
      </>
      )}
    </div>
  )
}

// ---------- escalated to the county MOH ----------
// What was decided at the end of AI triage, once it is done (KRCS 23 Nov 2026): no suggestion any more
function DecidedLine({ event, inv }) {
  const esc = event.escalation
  if (event.status === 'Escalated' || inv.decision?.decision === 'Escalated') {
    return (
      <p className="rounded-xl border border-gray-200 p-4 text-sm text-gray-900">
        <b>Decided: escalated to the County MOH / PHEOC</b>
        {esc?.by || inv.decision?.by ? ` by ${esc?.by || inv.decision.by}` : ''}{esc?.on ? `, ${fmtDateTime(esc.on)}` : ''}.
        {(esc?.reason || inv.decision?.reason) && <> Reason: {esc?.reason || inv.decision.reason}</>}
      </p>
    )
  }
  const what = event.status === 'Closed' ? `Closed${event.outcome ? ` (${event.outcome})` : ''}` : 'Sent to field investigation'
  return <p className="rounded-xl border border-gray-200 p-4 text-sm text-gray-900"><b>Decided: {what}.</b></p>
}

function EscalationNotice({ esc, isMoh }) {
  return (
    <section aria-label="Escalated to the county MOH" className="rounded-2xl border border-red-200 bg-red-50/60 px-6 py-5">
      <div className="flex items-start gap-3">
        <ShieldAlert className="w-5 h-5 mt-0.5 shrink-0 text-red-700" aria-hidden="true" />
        <div className="min-w-0">
          <p className="text-sm font-semibold text-gray-900">
            Escalated to the county MOH{esc.by ? ` by ${esc.by}` : ''}{esc.role ? ` (${esc.role})` : ''}{esc.on ? `, ${fmtDateTime(esc.on)}` : ''}
          </p>
          {esc.reason && <p className="mt-1 text-sm text-gray-800"><span className="text-gray-500">Reason:</span> {esc.reason}</p>}
          <p className="mt-1 text-sm text-gray-700">
            {[esc.facility ? `Nearest health facility: ${esc.facility}` : null, esc.phone ? `Escalated by ${esc.by}: ${esc.phone}` : null].filter(Boolean).join(' · ')}
          </p>
          <p className="mt-2 text-xs text-gray-700">{isMoh
            ? 'Handed to you: do the field investigation (step 4) and the response, then close the event in Response & close (step 6).'
            : 'Field investigation, the decision and the response are now with the county MOH.'}</p>
        </div>
      </div>
    </section>
  )
}

// ---------- referral pathway: a non-priority disease, referred from AI triage (KRCS 20 Nov 2026) ----------
// The officer chooses who refers, by when, the instructions and the follow-up; the patients come from the reports;
// the CHP chooses the nearest health facility when they refer. Sending it closes the case (outcome Referred).
const plusDays = (n) => { const d = new Date(); d.setDate(d.getDate() + n); return d.toISOString().slice(0, 10) }

function ReferralStep({ event, canAct, onError, onSent }) {
  if (event.status === 'Closed') {
    return (
      <section aria-label="Referral">
        <p className="text-sm text-gray-900">
          <b>Referred.</b> The case is closed. The CHP chooses the nearest health facility, then updates the referral
          (referred, reached the facility or did not reach). The referral and follow-up are below and on the Referrals page.
        </p>
        <div className="mt-5"><EventTasksPanel /></div>
      </section>
    )
  }
  return canAct ? <ReferralForm event={event} onSent={onSent} onError={onError} />
    : <p className="text-sm text-gray-900">An officer will ask a CHP to refer the person.</p>
}

function ReferralForm({ event, onSent, onError }) {
  const [people, setPeople] = useState(null)
  const [patients, setPatients] = useState(null)
  const [f, setF] = useState({ assigned_to: '', due_date: plusDays(1), instructions: '', followup: true, followup_days: 14 })
  const [saving, setSaving] = useState(false)
  useEffect(() => {
    getReferralPeople(event.id).then((p) => { setPeople(p); setF((x) => (x.assigned_to || !p.length ? x : { ...x, assigned_to: p[0].user })) }).catch(() => setPeople([]))
    getReferralPatients(event.id).then(setPatients).catch(() => setPatients(null))
  }, [event.id])
  const groups = useMemo(() => {
    const out = []
    for (const p of people || []) {
      let g = out.find((x) => x.name === p.group)
      if (!g) { g = { name: p.group, list: [] }; out.push(g) }
      g.list.push(p)
    }
    return out
  }, [people])
  async function send() {
    if (!f.assigned_to) { onError('Choose who refers the person.'); return }
    setSaving(true)
    try {
      await referPatient(event.id, { assigned_to: f.assigned_to, due_date: f.due_date, instructions: f.instructions,
        followup_days: f.followup ? f.followup_days : 0 })
      onSent()
    } catch (e) { onError(e.message || 'Could not send the referral') } finally { setSaving(false) }
  }
  const L = 'block text-sm font-bold text-gray-900 mb-1.5'
  return (
    <section aria-label="Refer the person" className="max-w-3xl">
      <p className="mb-4 text-sm text-gray-900">
        {event.diseaseName || 'This disease'} is not a priority disease: ask a CHP to refer the person to the nearest health facility.
        Sending the referral closes the case; the referral and follow-up carry on with the CHP.
      </p>
      <table className="mb-5 w-full border-collapse border border-gray-200 text-sm">
        <tbody>
          <tr><th scope="row" className="w-48 border border-gray-200 bg-gray-50 px-3 py-2 text-left font-bold text-gray-900">Persons</th>
            <td className="border border-gray-200 px-3 py-2 text-gray-900">{patients ? patients.people : '…'} <span className="text-gray-700">(from the report{patients?.reports?.length > 1 ? 's' : ''})</span></td></tr>
          <tr><th scope="row" className="border border-gray-200 bg-gray-50 px-3 py-2 text-left font-bold text-gray-900">Age group</th>
            <td className="border border-gray-200 px-3 py-2 text-gray-900">{patients ? (patients.ageGroups.join(', ') || 'Not given') : '…'}</td></tr>
          <tr><th scope="row" className="border border-gray-200 bg-gray-50 px-3 py-2 text-left font-bold text-gray-900">Health facility</th>
            <td className="border border-gray-200 px-3 py-2 text-gray-900">The CHP chooses the nearest one when they refer</td></tr>
        </tbody>
      </table>
      <div className="grid gap-4 md:grid-cols-2">
        <div className="md:col-span-2">
          <label className={L} htmlFor="ref-who">Who refers the person</label>
          <select id="ref-who" value={f.assigned_to} onChange={(e) => setF({ ...f, assigned_to: e.target.value })} className={INPUT} disabled={!people}>
            {!people && <option>Loading...</option>}
            {people && !people.length && <option value="">No CHP or CHA found for this area</option>}
            {groups.map((g) => (
              <optgroup key={g.name} label={g.name}>
                {g.list.map((p) => <option key={p.user} value={p.user}>{p.name}{p.role ? ` · ${p.role}` : ''}{p.unit ? ` · ${p.unit}` : ''}{p.phone ? ` · ${p.phone}` : ''}</option>)}
              </optgroup>
            ))}
          </select>
          <p className="mt-1.5 text-xs text-gray-700">They get the referral on their Referrals page, with a notification.</p>
        </div>
        <div>
          <label className={L} htmlFor="ref-due">Refer by</label>
          <input id="ref-due" type="date" value={f.due_date} onChange={(e) => setF({ ...f, due_date: e.target.value })} className={INPUT} />
        </div>
        <div className="md:col-span-2">
          <label className={L} htmlFor="ref-note">Instructions</label>
          <textarea id="ref-note" rows={2} value={f.instructions} onChange={(e) => setF({ ...f, instructions: e.target.value })} placeholder="e.g. take the child to the nearest health facility today; give ORS on the way" className={INPUT} />
        </div>
        <div className="md:col-span-2 rounded-xl border border-gray-200 p-3">
          <label className="flex flex-wrap items-center gap-2 text-sm text-gray-900">
            <input type="checkbox" checked={f.followup} onChange={(e) => setF({ ...f, followup: e.target.checked })} className="h-4 w-4 rounded border-gray-300" />
            Follow up after
            <input type="number" min={1} max={30} value={f.followup_days} disabled={!f.followup} onChange={(e) => setF({ ...f, followup_days: e.target.value })}
              aria-label="Follow-up after days" className="w-16 rounded-md border border-gray-300 px-2 py-0.5 text-sm disabled:opacity-50" /> days
          </label>
          <p className="ml-6 mt-1 text-xs text-gray-700">The same person checks on the person: did they reach the facility, are they better, any new cases nearby?</p>
        </div>
        <div className="md:col-span-2">
          <button type="button" disabled={saving} onClick={send} className={`${BTN} ${PRIMARY} ${FOCUS}`}>{saving ? 'Sending...' : 'Send referral and close the case'}</button>
        </div>
      </div>
    </section>
  )
}

function ReferralPanel({ event, canAct, onToast, onClosed }) {
  const tasksCtx = useEventTasks()
  const [state, setState] = useState(null)
  const [note, setNote] = useState('')
  const [closing, setClosing] = useState(false)
  const load = useCallback(() => getReferralState(event.id).then((s) => { setState(s); setNote((n) => n || s.summary || '') }).catch(() => setState({ ready: false, hasReferral: false })), [event.id])
  const taskCount = tasksCtx?.tasks?.length
  useEffect(() => { load() }, [load, taskCount])
  const closed = event.status === 'Closed'
  async function close() {
    if (!note.trim()) { onToast('Add a closing summary.', true); return }
    setClosing(true)
    try {
      await closeReferralCase(event.id, note.trim())
      onToast('Case closed')
      onClosed()
    } catch (e) { onToast(e.message || 'Could not close the case', true) } finally { setClosing(false) }
  }
  return (
    <div className={card}>
      <PanelHeader title={closed ? 'Referral & close' : state?.hasReferral ? 'Referral & close' : 'Refer the person'}
        sub={`${event.diseaseName || 'This disease'} is not a priority disease: the person is referred to a health facility, followed up, then the case is closed. Verification, investigation and the decision are not needed.`} />
      {!state ? <p className="text-sm text-gray-400">Loading...</p> : closed ? (
        <p className="rounded-xl border border-emerald-100 bg-emerald-50/60 p-4 text-sm text-emerald-900">The case is closed. The referral and follow-up are listed under Tasks below.</p>
      ) : !state.hasReferral ? (
        canAct ? <ReferralForm event={event} onSent={() => { onToast('Referral sent'); tasksCtx?.reload(); load() }} onError={(m) => onToast(m, true)} />
          : <p className="text-sm text-gray-600">An officer will refer the person.</p>
      ) : state.ready ? (
        <div className="max-w-3xl">
          <p className="mb-3 rounded-xl border border-emerald-100 bg-emerald-50/60 p-4 text-sm text-emerald-900">The referral{(tasksCtx?.tasks || []).some((t) => t.type === 'Follow-up') ? ' and follow-up are' : ' is'} done. Ready to close.</p>
          {canAct && (
            <>
              <label className="block text-sm font-medium text-gray-700 mb-1.5" htmlFor="close-note">Closing summary</label>
              <textarea id="close-note" rows={3} value={note} onChange={(e) => setNote(e.target.value)} className={INPUT} />
              <button type="button" disabled={closing} onClick={close} className={`mt-3 ${BTN} ${PRIMARY} ${FOCUS}`}>{closing ? 'Closing...' : 'Close case'}</button>
            </>
          )}
        </div>
      ) : (
        <p className="rounded-xl border border-gray-100 bg-gray-50 p-4 text-sm text-gray-700">
          Referral sent. The case is ready to close once the referral{(tasksCtx?.tasks || []).some((t) => t.type === 'Follow-up') ? ' and follow-up are' : ' is'} marked done. Progress is under Tasks below and on the Referrals page.
        </p>
      )}
    </div>
  )
}

const ANIMAL_LABEL = { 'Bite or scratch': 'Bitten or scratched', 'Handled sick or dead animal': 'Handled a sick or dead animal' }
const fmtDay = (v) => { const d = parseDate(v); return d ? d.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' }) : v }

const TH = 'w-44 border border-gray-200 bg-gray-50 px-3 py-2.5 text-left align-top font-bold text-gray-900'
const TD = 'border border-gray-200 px-3 py-2.5 align-top text-gray-900'

// One report as a table, in the order of the old Case overview (KRCS 23 Nov 2026): what, how many, where, who.
// Only what was reported: symptoms present, not the ones checked and absent.
function ReportTable({ event, s, canAct, canAddVoice, onChanged }) {
  const d = s.details || {}
  const kind = [d.category, d.type].filter(Boolean).join(' · ')
  const media = s.media || []
  const gps = s.lat != null && s.lng != null && (Number(s.lat) || Number(s.lng))
  const affected = [
    countLabel(s.people, s.disease),
    d.ages && `age group ${d.ages}`,
    d.onset && `onset ${fmtDay(d.onset)}`,
  ].filter(Boolean)
  return (
    <table className="w-full border-collapse text-sm">
      <tbody>
        <tr>
          <th scope="row" className={TH}>Report</th>
          <td className={TD}>
            {s.source === 'Field' && s.ref
              ? <Link to={`/reports/${encodeURIComponent(s.ref)}`} className={`font-semibold text-red-700 hover:underline rounded ${FOCUS}`}>{s.ref}</Link>
              : <b>{s.source === 'CBS' ? `CBS case ${s.ref || '—'}` : (s.ref || '—')}</b>}
            {' · '}{s.channel || d.channel || s.source}{' · '}<span title={relTime(s.date)}>{fmtDateTime(s.date)}</span>{kind ? ` · ${kind}` : ''}
          </td>
        </tr>
        <tr>
          <th scope="row" className={TH}>Symptoms present</th>
          <td className={`${TD} font-semibold`}>{String(s.reported || '').split(';').map((x) => x.trim()).filter((x) => x && !x.startsWith('Animal exposure')).join('; ') || '—'}</td>
        </tr>
        <tr>
          <th scope="row" className={TH}>Affected</th>
          <td className={TD}>{affected.join(' · ')}{s.deaths > 0 && <span className="font-semibold text-red-700"> · {s.deaths} {s.deaths === 1 ? 'death' : 'deaths'}</span>}</td>
        </tr>
        {d.animal && (
          <tr>
            <th scope="row" className={TH}>Animal exposure</th>
            <td className={TD}>{ANIMAL_LABEL[d.animal] || d.animal}</td>
          </tr>
        )}
        <tr>
          <th scope="row" className={TH}>Where</th>
          <td className={TD}>
            {d.location || s.area || '—'}
            {gps ? (
              <> ({Number(s.lat).toFixed(5)}, {Number(s.lng).toFixed(5)}){' '}
                <a href={`https://www.google.com/maps?q=${s.lat},${s.lng}`} target="_blank" rel="noopener noreferrer"
                  className={`font-semibold text-red-700 hover:underline rounded ${FOCUS}`}>View on map</a></>
            ) : <span className="text-gray-700"> · no GPS recorded</span>}
          </td>
        </tr>
        <tr>
          <th scope="row" className={TH}>Reported by</th>
          <td className={TD}><ReporterContact signal={s} canAct={canAct} inline /></td>
        </tr>
        {d.notes && (
          <tr>
            <th scope="row" className={TH}>{d.channel === 'WhatsApp' ? 'WhatsApp message' : 'Notes'}</th>
            <td className={`${TD} whitespace-pre-line`}>{d.notes}</td>
          </tr>
        )}
        {media.length > 0 && (
          <tr>
            <th scope="row" className={TH}>Voice notes and photos</th>
            <td className={TD}>
              <SignalMedia eventId={event.id} signalId={s.id} media={media} canAct={canAct} canAdd={canAddVoice}
                report={s.source === 'Field' ? s.ref : null} onChanged={onChanged} fromRef={s.ref} />
            </td>
          </tr>
        )}
      </tbody>
    </table>
  )
}

function SignalCapturePanel({ event, signals, canAct, canAddVoice, next, onNext, onChanged }) {
  const [showAll, setShowAll] = useState(false)
  const [mapOpen, setMapOpen] = useState(false)
  const FIRST = 3
  const rows = showAll ? signals : signals.slice(0, FIRST)
  const intro = signals.length === 1 ? '' : `${signals.length} reports, newest first.`
  return (
    <div className={card}>
      <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-xl font-semibold text-gray-900">Signal captured</h2>
          {(intro || !signals.length) && <p className="mt-0.5 text-sm text-gray-700">{signals.length ? intro : 'No individual reports are linked to this event.'}</p>}
        </div>
        {signals.some(hasGps) && (
          <button type="button" aria-expanded={mapOpen} onClick={() => setMapOpen((v) => !v)}
            className={`inline-flex items-center gap-1.5 rounded-lg border border-gray-200 px-3 py-1.5 text-xs font-medium text-gray-900 hover:bg-gray-50 ${FOCUS}`}>
            <MapPin className="w-3.5 h-3.5" aria-hidden="true" /> {mapOpen ? 'Hide map' : 'Show on map'}
          </button>
        )}
      </div>
      {mapOpen && <div className="mb-4"><ReportsMap signals={signals} /></div>}
      {signals.length === 0 ? (
        event.reason && <p className="text-sm text-gray-900">{event.reason}</p>
      ) : (
        <div className="flex flex-col gap-4">
          {rows.map((s) => (
            <ReportTable key={s.id} event={event} s={s} canAct={canAct} canAddVoice={canAddVoice} onChanged={onChanged} />
          ))}
          {signals.length > FIRST && (
            <button type="button" onClick={() => setShowAll(!showAll)} className={`self-start text-sm font-semibold text-red-700 hover:underline rounded ${FOCUS}`}>
              {showAll ? 'Show fewer' : `Show the other ${signals.length - FIRST} reports`}
            </button>
          )}
        </div>
      )}
      {next && (
        <div className="mt-6 flex justify-end">
          <button type="button" onClick={onNext} className={`${BTN} ${PRIMARY} ${FOCUS}`}>{next.label} →</button>
        </div>
      )}
    </div>
  )
}

// part: 'questions' or 'decide' to show just that part inside the AI triage tabs (KRCS 19 Nov 2026)
function VerificationPanel({ event, inv, editable, busy, busyKey, signals, canVerify, canAct, canSplit, onCheck, onSplit, onAnswer, onProceed, onDecide, onDiscard, part, onNextTab }) {
  const [showAll, setShowAll] = useState(false)
  // field reports are checked by phone in AI triage (the call is their verification), so only the situation is left
  const triaged = signals.some((s) => s.source === 'Field')
  const [tab, setTab] = useState(triaged ? 'B' : 'A')
  const [discarding, setDiscarding] = useState(false)
  const keyCheck = inv.gates?.keyCheck
  const keyFailed = !!keyCheck?.failed
  const [discardReason, setDiscardReason] = useState('')
  useEffect(() => {
    if (keyFailed && !discardReason) {
      setDiscardReason(`Does not meet the criteria for an event: only ${keyCheck.yes} of ${keyCheck.total} key questions answered Yes.`)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [keyFailed])
  const checkedCount = signals.filter((s) => checkStatus(s) !== 'Not checked').length
  const ordered = [
    ...signals.filter((s) => checkStatus(s) === 'Not checked'),
    ...signals.filter((s) => checkStatus(s) !== 'Not checked'),
  ]
  const visible = showAll ? ordered : ordered.slice(0, 5)
  // the chosen disease's own questions; the ones asked in Verification (step 2) are not repeated (KRCS 19 Nov 2026)
  const all = (inv.questions || []).filter((q) => q.stage !== 'CHA')
  const caseQ = all.find((q) => String(q.kind || '').toLowerCase().includes('case'))
  const qText = caseQ?.question || ''
  const definition = qText.includes('?') ? qText.slice(qText.indexOf('?') + 1).trim() : ''
  // field reports: the case-definition question is listed here too. It is filled in from a reporter who was reached
  // in Verification; when none was, the officer answers it (KRCS 19 Nov 2026)
  const autoCase = signals.some((s) => ['Verified', 'Not a case'].includes(checkStatus(s)))
  const questions = triaged ? all : all.filter((q) => q !== caseQ)
  const answered = questions.filter((q) => q.answer).length
  const unanswered = inv.gates?.unansweredQuestions || []
  const open = ['New', 'Verified'].includes(event.status)
  const action = inv.suggestion?.action
  const fromTrend = signals.length === 0 && !!event.fromAlert
  const reportsDone = triaged || (fromTrend ? !!caseQ?.answer : checkedCount > 0)
  const questionsDone = answered === questions.length
  const next = !reportsDone ? (fromTrend ? 'Answer the case definition question in A.' : 'Check at least one report in A.')
    : !questionsDone ? `${questions.length - answered} question${questions.length - answered === 1 ? '' : 's'} left before the field investigation can start.`
      : 'Ready. Read the suggestion and continue.'

  const sub = questions.length ? `${answered} of ${questions.length} answered` : ''
  return (
    <div className={part ? '' : card}>
      {!part && <PanelHeader title={`${triaged ? '3. ' : ''}Questions for ${event.diseaseName || 'this disease'}`} sub={sub} />}
      {part === 'questions' && (
        <div className="mb-4">
          <h3 className="text-base font-bold text-gray-900">Questions for {event.diseaseName || 'this disease'}</h3>
          <p className="text-sm text-gray-900">{sub}</p>
        </div>
      )}

      {!triaged && (
      <div role="tablist" aria-label="Verification steps" className="mb-6 flex gap-1 border-b border-gray-200 overflow-x-auto">
        {[
          { k: 'A', t: fromTrend ? 'Check the trend' : 'Check the reports', d: fromTrend ? (caseQ?.answer ? 1 : 0) : checkedCount, n: fromTrend ? 1 : signals.length },
          { k: 'B', t: 'About the situation', d: answered, n: questions.length },
        ].filter((x) => !(triaged && x.k === 'A')).map((x) => {
          const on = tab === x.k
          const done = x.n > 0 && x.d >= x.n
          return (
            <button
              key={x.k}
              type="button"
              role="tab"
              aria-selected={on}
              onClick={() => setTab(x.k)}
              className={`-mb-px flex items-center gap-2 whitespace-nowrap border-b-2 px-4 py-2.5 text-sm font-medium ${on ? 'border-red-600 text-gray-900' : 'border-transparent text-gray-500 hover:text-gray-900'} ${FOCUS}`}
            >
              <span className={`w-5 h-5 rounded-full flex items-center justify-center text-[11px] font-semibold ${done ? 'bg-emerald-500 text-white' : on ? 'bg-gray-900 text-white' : 'bg-gray-100 text-gray-500'}`}>
                {done ? <Check className="w-3 h-3" aria-hidden="true" /> : x.k}
              </span>
              {x.t}
              <span className="text-xs text-gray-400 tabular-nums">{x.d}/{x.n}</span>
            </button>
          )
        })}
      </div>
      )}

      {tab === 'A' && fromTrend && (
        <section aria-label="Check the trend" className="mb-8">
          <p className="mb-3 text-sm text-gray-500">This investigation was opened from Epi Trends: there are no individual reports. Call the facility or the CHA to check the cases.</p>
          <div className="rounded-xl border border-purple-100 bg-purple-50 p-4 text-sm text-purple-900 mb-3">
            <p>{event.reason}</p>
            <Link to={`/epi-trends/${encodeURIComponent(event.fromAlert)}`} className={`inline-block mt-2 text-xs font-semibold text-purple-700 hover:underline rounded ${FOCUS}`}>
              View the trend and chart
            </Link>
          </div>
          <TrendCbsReports eventId={event.id} />
          {caseQ && (
            <div className="border border-gray-100 rounded-xl px-4 py-3 flex flex-col sm:flex-row sm:items-center gap-2 sm:gap-4">
              <div className="flex-1 min-w-0">
                <p className="text-sm text-gray-900">After speaking to the facility or community, do the cases meet the case definition?</p>
                {definition && <p className="text-xs text-gray-400 mt-0.5">{definition}</p>}
              </div>
              <MiniSeg
                label="Case definition"
                options={['Yes', 'No']}
                value={caseQ.answer}
                disabled={!editable || busy || busyKey === `q-${caseQ.n}`}
                onChange={(v) => onAnswer(caseQ.n, v)}
              />
            </div>
          )}
        </section>
      )}

      {tab === 'A' && !fromTrend && (
      <section aria-label="Check the reports" className="mb-8">
        <p className="mb-3 text-sm text-gray-500">Call each reporter and confirm the case. You need at least one checked report.</p>
        {definition && (
          <p className="mb-3 rounded-lg border border-gray-200 px-3 py-2 text-xs text-gray-900">
            <span className="font-semibold">Case definition:</span> {definition}
          </p>
        )}
        <div className="border border-gray-100 rounded-xl overflow-x-auto">
          <table className="w-full text-left">
            <thead>
              <tr className="text-xs text-gray-400 border-b border-gray-100">
                <th className="px-3 py-2.5 font-medium">Report</th>
                <th className="px-3 py-2.5 font-medium">Where · what was reported</th>
                <th className="px-3 py-2.5 font-medium">Reporter</th>
                <th className="px-3 py-2.5 font-medium whitespace-nowrap">Reached?</th>
                <th className="px-3 py-2.5 font-medium whitespace-nowrap">Meets case definition?</th>
                <th className="px-3 py-2.5 font-medium">Status</th>
                <th className="px-3 py-2.5"><span className="sr-only">Actions</span></th>
              </tr>
            </thead>
            <tbody>
              {visible.map((s, i) => (
                <ReportCheckRow
                  key={s.id || i}
                  s={s}
                  canVerify={canVerify}
                  canAct={canAct}
                  canSplit={canSplit}
                  saving={busyKey === `chk-${s.id}`}
                  onCheck={onCheck}
                  onSplit={onSplit}
                />
              ))}
            </tbody>
          </table>
        </div>
        {ordered.length > 5 && (
          <button type="button" onClick={() => setShowAll(!showAll)} className={`mt-2 text-sm font-medium text-red-700 hover:underline rounded ${FOCUS}`}>
            {showAll ? 'Show fewer' : `Show ${ordered.length - 5} more`}
          </button>
        )}
        <p className="mt-2 text-xs text-gray-500">
          Answers save as you click. Verified = reached and meets the case definition. Not a case = does not meet it (not counted in totals).
        </p>
      </section>

      )}

      {tab === 'A' && reportsDone && (
        <div className="mb-8 flex justify-end">
          <button type="button" onClick={() => setTab('B')} className={`${BTN} ${SECONDARY} ${FOCUS}`}>Next: about the situation →</button>
        </div>
      )}

      {tab === 'B' && part !== 'decide' && (
      <section aria-label="Questions about the situation" className={`${part ? '' : 'mb-8'} ${!reportsDone ? 'opacity-50' : ''}`}>
        {!triaged && <p className="mb-3 text-sm text-gray-700">These are about the whole situation in this place, not one report. Ask the reporter, the facility or the team.</p>}
        {!reportsDone && <p className="mb-3 text-sm text-gray-500">{fromTrend ? 'Answer A first.' : 'Check a report in A first.'}</p>}
        {questions.length === 0 ? (
          <p className="text-sm text-gray-400">No other questions for this event.</p>
        ) : (
          <table className="w-full border border-gray-200 text-sm">
            <tbody>
            {questions.map((q, i) => {
              const rowBusy = busyKey === `q-${q.n}`
              const red = q.redFlag ?? String(q.kind || '').toLowerCase().includes('red')
              const key = q.key ?? q.kind === 'Key question'
              const fixed = q === caseQ && autoCase
              return (
                <tr key={q.n} className={`border-b border-gray-200 last:border-0 align-top ${rowBusy ? 'opacity-60' : ''}`}>
                  <td className="w-10 p-3 font-bold text-gray-900 tabular-nums">{i + 1}</td>
                  <td className="p-3">
                    <p className="font-bold text-gray-900">
                      {q.question}
                      {key && <span className="ml-2 align-middle rounded border border-gray-300 px-1.5 py-0.5 text-[11px] font-semibold text-gray-900">Key</span>}
                      {red && <span className="ml-2 align-middle text-xs font-semibold text-red-700">Red flag</span>}
                    </p>
                    {q.why && <p className="text-sm text-gray-700 mt-0.5">{q.why}</p>}
                  </td>
                  <td className="w-56 p-3">
                    {/* answered or not, and by whom, so an answer is never mistaken for a default (KRCS 27 Nov 2026) */}
                    {q.answer
                      ? <p className="text-sm text-gray-900"><b>✓ {q.answer}</b>
                          <span className="block text-xs text-gray-700">{fixed ? 'From Verification' : q.answeredBy ? `Answered by ${q.answeredBy}` : 'Answered'}{q.answeredOn ? `, ${fmtDateTime(q.answeredOn)}` : ''}</span></p>
                      : <p className="text-sm font-semibold text-gray-700">Not answered yet</p>}
                    {!fixed && editable && (
                      <div className="mt-1.5">
                        <MiniSeg
                          label={`Question ${i + 1}`}
                          options={['Yes', 'No']}
                          value={q.answer}
                          disabled={!reportsDone || rowBusy || busy}
                          onChange={(v) => onAnswer(q.n, v)}
                        />
                      </div>
                    )}
                  </td>
                </tr>
              )
            })}
            </tbody>
          </table>
        )}
      </section>
      )}

      {part === 'questions' && onNextTab && (
        <div className="mt-6 flex flex-wrap items-center justify-between gap-3 border-t border-gray-100 pt-5">
          <p className="text-sm text-gray-700">{questionsDone ? 'All answered.' : `${questions.length - answered} question${questions.length - answered === 1 ? '' : 's'} left.`}</p>
          <button type="button" onClick={onNextTab} className={`${BTN} ${PRIMARY} ${FOCUS}`}>Next →</button>
        </div>
      )}

      {part !== 'questions' && (
      <section aria-label="Decide the next step">
        {!part && <h3 className="mb-3 text-base font-bold text-gray-900">{triaged ? '4. ' : ''}Decide the next step</h3>}
        {!open ? <DecidedLine event={event} inv={inv} /> : (
        <>
        <KeyCheckLine check={inv.gates?.keyCheck} />
        <div className="rounded-xl border border-gray-200">
        {inv.suggestion && (
          <div className="border-b border-gray-200 p-4 text-sm text-gray-900">
            <b className={inv.suggestion.action === 'escalate' || inv.suggestion.level === 'critical' ? 'text-red-700' : 'text-gray-900'}>Suggested: </b>{inv.suggestion.text}
            {(inv.suggestion.reasons || []).length > 0 && (
              <details className="mt-1">
                <summary className={`cursor-pointer text-sm font-semibold text-gray-900 rounded ${FOCUS}`}>Why</summary>
                <ul className="list-disc pl-5 mt-1 space-y-0.5">{inv.suggestion.reasons.map((r, i) => <li key={i}>{r}</li>)}</ul>
              </details>
            )}
          </div>
        )}
        {editable && open && (
          <div className="flex items-center justify-between gap-3 flex-wrap p-4">
            <p className="text-sm text-gray-900">{next}</p>
            <div className="flex items-center gap-3 flex-wrap">
              {!discarding && !(action === 'discard' || keyFailed) && (
                <button type="button" disabled={busy} onClick={() => setDiscarding(true)} className={`text-sm font-medium text-gray-700 hover:text-gray-900 underline underline-offset-2 rounded ${FOCUS}`}>
                  Discard signal
                </button>
              )}
              {(action === 'discard' || keyFailed) && !discarding && (
                <button type="button" disabled={busy} onClick={() => setDiscarding(true)} className={`${BTN} ${keyFailed ? PRIMARY : SECONDARY} ${FOCUS}`}>Discard signal</button>
              )}
              {!keyFailed && (
                <button
                  type="button"
                  disabled={busy || unanswered.length > 0 || !inv.gates?.canStartInvestigation}
                  onClick={onProceed}
                  className={`${BTN} ${action === 'escalate' ? SECONDARY : PRIMARY} ${FOCUS}`}
                >
                  Proceed to field investigation
                </button>
              )}
              {action === 'escalate' && (
                <button type="button" disabled={busy} onClick={() => onDecide('escalate')} className={`${BTN} ${PRIMARY} ${FOCUS}`}>Escalate now</button>
              )}
              {action !== 'escalate' && (
                <button type="button" disabled={busy} onClick={() => onDecide('escalate')} className={`text-sm font-medium text-gray-500 hover:text-gray-900 underline underline-offset-2 rounded ${FOCUS}`}>
                  Escalate instead
                </button>
              )}
            </div>
          </div>
        )}
        {!(editable && open) && !inv.suggestion && <p className="p-4 text-sm text-gray-700">Nothing to decide here.</p>}
        </div>
        </>
        )}
        {editable && open && discarding && <DiscardBox busy={busy} initial={discardReason} onDiscard={onDiscard} onCancel={() => setDiscarding(false)} />}
      </section>
      )}
    </div>
  )
}

function OutcomeRow({ step, phase, editable, busy, onSet }) {
  const [draft, setDraft] = useState(null)
  const [reason, setReason] = useState('')
  const [override, setOverride] = useState(false)
  const done = step.outcome === 'Done'
  const handed = useStepTask(phase, step.n)
  const showButtons = editable && (!handed || override || step.outcome)

  function choose(value) {
    if (step.outcome === value) {
      setDraft(null)
      onSet(step.n, '', '')
      return
    }
    if (value === 'Done') {
      setDraft(null)
      onSet(step.n, 'Done', '')
      return
    }
    setDraft(value)
    setReason(step.reason || '')
  }

  async function save() {
    const ok = await onSet(step.n, draft, reason.trim())
    if (ok) setDraft(null)
  }

  const needsReason = draft === 'Not done'
  return (
    <li className="flex flex-col gap-2">
      <div className="flex items-start gap-3">
        <span className={`mt-0.5 w-6 h-6 shrink-0 rounded-full flex items-center justify-center text-xs font-semibold ${done ? 'bg-emerald-500 text-white' : step.outcome ? 'bg-gray-300 text-white' : handed ? 'bg-sky-100 text-sky-700' : 'bg-gray-100 text-gray-500'}`}>
          {done ? <Check className="w-3.5 h-3.5" aria-hidden="true" /> : step.n}
        </span>
        <div className="min-w-0 flex-1 flex flex-col gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <span className={`text-sm ${done ? 'text-gray-400 line-through' : 'text-gray-900'}`}>{step.step}</span>
            {step.timeframe && <span className="rounded-full bg-gray-100 px-2.5 py-0.5 text-xs text-gray-600">{step.timeframe}</span>}
          </div>
          {phase && !done && <StepTaskLink phase={phase} step={step} />}
          {handed && !step.outcome && (
            <p className="text-xs text-gray-500">
              {handed.status === 'In progress' ? 'In progress' : 'Handed over'}: this step completes itself when {handed.assignedToName.split(' ')[0]} marks the task done.
              {editable && !override && (
                <> <button type="button" onClick={() => setOverride(true)} className={`underline underline-offset-2 hover:text-gray-800 rounded ${FOCUS}`}>Record it yourself</button></>
              )}
            </p>
          )}
          {showButtons && (
            <Seg label={`Step ${step.n}`} options={OUTCOMES} value={step.outcome} disabled={busy} onChange={choose} />
          )}
          {!editable && step.outcome && !done && <p className="text-xs font-medium text-gray-600">{step.outcome}</p>}
          {draft && editable && (
            <div className="flex flex-col sm:flex-row gap-2">
              <input
                type="text"
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                aria-label={`Reason for step ${step.n}${needsReason ? ' (required)' : ''}`}
                placeholder={needsReason ? 'Reason (required)' : 'Reason (optional)'}
                className={INPUT}
              />
              <div className="flex gap-2">
                <button type="button" aria-label={`Save reason for step ${step.n}`} disabled={busy || (needsReason && !reason.trim())} onClick={save} className={`${BTN} ${PRIMARY} ${FOCUS}`}>
                  Save
                </button>
                <button type="button" aria-label="Cancel" disabled={busy} onClick={() => setDraft(null)} className={`${BTN} ${SECONDARY} ${FOCUS}`}>
                  Cancel
                </button>
              </div>
            </div>
          )}
          {step.outcome && (step.by || step.reason) && (
            <p className="text-xs text-gray-400">
              {step.by && <>by {step.by}, <span title={fmtDateTime(step.on)}>{relTime(step.on)}</span></>}
              {step.reason && <>{step.by ? ' · ' : ''}{step.reason}</>}
            </p>
          )}
        </div>
      </div>
    </li>
  )
}

/** Calm progress line above the steps: "3 of 5 recorded", plus a reassuring hint. */
function StepProgress({ steps, open, handed, editable }) {
  if (!steps.length) return null
  const handedHere = steps.filter((s) => !s.outcome && (handed || []).includes(s.n)).length
  const recorded = steps.length - open.length - handedHere
  const pct = Math.round(((steps.length - open.length) / steps.length) * 100)
  return (
    <div className="mb-5">
      <div className="flex items-center justify-between gap-3 text-xs text-gray-500 mb-1.5">
        <span>
          <span className="font-medium text-gray-800">{recorded} of {steps.length}</span> recorded
          {handedHere > 0 && <> · {handedHere} with field workers</>}
        </span>
        {open.length === 0 && <span className="text-emerald-700 font-medium">All steps handled</span>}
      </div>
      <div className="h-1.5 rounded-full bg-gray-100 overflow-hidden" aria-hidden="true">
        <div className="h-full bg-emerald-500 rounded-full transition-all" style={{ width: `${pct}%` }} />
      </div>
      {editable && open.length > 0 && (
        <p className="text-xs text-gray-400 mt-2">
          Tap what happened for each step. Not done and N/A are fine, just add a short reason. You can also hand a step to a field worker.
        </p>
      )}
    </div>
  )
}

function StepList({ steps, editable, busyKey, keyPrefix, onSet }) {
  return (
    <ul className="flex flex-col gap-4">
      {steps.map((s) => (
        <OutcomeRow
          key={s.n}
          step={s}
          phase={keyPrefix === 'inv' ? 'Investigation' : keyPrefix === 'resp' ? 'Response' : null}
          editable={editable}
          busy={busyKey === `${keyPrefix}-${s.n}`}
          onSet={(n, outcome, reason) => onSet(`${keyPrefix}-${n}`, n, outcome, reason)}
        />
      ))}
    </ul>
  )
}

function Lightbox({ src, onClose }) {
  useEffect(() => {
    const onKey = (e) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])
  return (
    <div role="dialog" aria-modal="true" aria-label="Photo" className="fixed inset-0 z-[80] flex items-center justify-center p-4">
      <div className="absolute inset-0 bg-gray-900/80" onClick={onClose} />
      <button type="button" aria-label="Close photo" onClick={onClose} className={`absolute top-4 right-4 rounded-full bg-white p-2 text-gray-900 ${FOCUS}`}>
        <X className="w-5 h-5" aria-hidden="true" />
      </button>
      <img src={src} alt="Evidence" className="relative max-h-full max-w-full rounded-lg" />
    </div>
  )
}

function EvidenceAdder({ busy, onUpload, onText, onError }) {
  const [pending, setPending] = useState(null)
  const [mode, setMode] = useState(null)
  const [text, setText] = useState('')
  const [recording, setRecording] = useState(false)
  const recorder = useRef(null)
  const stream = useRef(null)
  const photoRef = useRef(null)
  const fileRef = useRef(null)
  const audioRef = useRef(null)

  useEffect(() => () => {
    stream.current?.getTracks().forEach((t) => t.stop())
  }, [])

  useEffect(() => () => {
    if (pending?.url) URL.revokeObjectURL(pending.url)
  }, [pending])

  function pick(type, file) {
    if (!file) return
    setPending({ type, file, url: URL.createObjectURL(file) })
  }

  async function startRecording() {
    try {
      const s = await navigator.mediaDevices.getUserMedia({ audio: true })
      stream.current = s
      const rec = new MediaRecorder(s)
      const chunks = []
      rec.ondataavailable = (e) => { if (e.data.size) chunks.push(e.data) }
      rec.onstop = () => {
        const type = rec.mimeType || 'audio/webm'
        const ext = type.includes('mp4') ? 'm4a' : type.includes('ogg') ? 'ogg' : 'webm'
        pick('Voice Note', new File(chunks, `voice-note.${ext}`, { type }))
        s.getTracks().forEach((t) => t.stop())
      }
      rec.start()
      recorder.current = rec
      setPending(null)
      setRecording(true)
    } catch {
      onError('Could not access the microphone. You can pick an audio file instead.')
    }
  }

  function stopRecording() {
    recorder.current?.stop()
    setRecording(false)
  }

  async function upload() {
    const ok = await onUpload(pending.type, pending.file, consentFields(pending.consent || { peopleShown: false }))
    if (ok) { setPending(null); setMode(null) }
  }

  async function addText() {
    const ok = await onText(text.trim())
    if (ok) { setText(''); setMode(null) }
  }

  const tile = `flex flex-col items-center justify-center gap-1.5 rounded-xl border border-gray-200 bg-white p-4 text-sm font-medium text-gray-900 hover:bg-gray-50 disabled:opacity-50 ${FOCUS}`
  return (
    <div className="flex flex-col gap-3">
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
        <button type="button" aria-label="Add photo" disabled={busy} onClick={() => { setMode('photo'); photoRef.current?.click() }} className={tile}>
          <Camera className="w-5 h-5 text-red-700" aria-hidden="true" /> Photo
        </button>
        <button type="button" aria-label="Add voice note" disabled={busy} onClick={() => { setPending(null); setMode('voice') }} className={tile}>
          <Mic className="w-5 h-5 text-red-700" aria-hidden="true" /> Voice note
        </button>
        <button type="button" aria-label="Add text note" disabled={busy} onClick={() => { setPending(null); setMode('text') }} className={tile}>
          <FileText className="w-5 h-5 text-red-700" aria-hidden="true" /> Text note
        </button>
        <button type="button" aria-label="Add attachment" disabled={busy} onClick={() => { setMode('file'); fileRef.current?.click() }} className={tile}>
          <Paperclip className="w-5 h-5 text-red-700" aria-hidden="true" /> Attachment
        </button>
      </div>
      <input ref={photoRef} type="file" accept="image/*" capture="environment" className="hidden" aria-label="Choose photo" onChange={(e) => { pick('Photo', e.target.files?.[0]); e.target.value = '' }} />
      <input ref={fileRef} type="file" className="hidden" aria-label="Choose attachment" onChange={(e) => { pick('Attachment', e.target.files?.[0]); e.target.value = '' }} />
      <input ref={audioRef} type="file" accept="audio/*" className="hidden" aria-label="Choose audio file" onChange={(e) => { pick('Voice Note', e.target.files?.[0]); e.target.value = '' }} />

      {mode === 'voice' && (
        <div className="flex flex-wrap items-center gap-2">
          {!recording ? (
            <button type="button" aria-label="Record voice note" disabled={busy} onClick={startRecording} className={`${BTN} ${SECONDARY} ${FOCUS}`}>Record</button>
          ) : (
            <button type="button" aria-label="Stop recording" onClick={stopRecording} className={`${BTN} ${PRIMARY} ${FOCUS}`}>Stop</button>
          )}
          <button type="button" aria-label="Pick an audio file" disabled={busy || recording} onClick={() => audioRef.current?.click()} className={`${BTN} ${SECONDARY} ${FOCUS}`}>Pick audio file</button>
          {recording && <span className="text-sm text-red-700">Recording...</span>}
        </div>
      )}

      {mode === 'text' && (
        <div className="flex flex-col gap-2">
          <textarea value={text} onChange={(e) => setText(e.target.value)} rows={3} aria-label="Text note" placeholder="Write a note..." className={INPUT} />
          <div className="flex gap-2">
            <button type="button" aria-label="Add note" disabled={busy || !text.trim()} onClick={addText} className={`${BTN} ${PRIMARY} ${FOCUS}`}>Add note</button>
            <button type="button" aria-label="Cancel" disabled={busy} onClick={() => setMode(null)} className={`${BTN} ${SECONDARY} ${FOCUS}`}>Cancel</button>
          </div>
        </div>
      )}

      {pending && (
        <div className="rounded-xl border border-gray-100 bg-gray-50 p-3 flex flex-col gap-3">
          {pending.type === 'Photo' ? (
            <img src={pending.url} alt="Preview" className="max-h-48 rounded-lg object-contain self-start" />
          ) : pending.type === 'Voice Note' ? (
            <audio src={pending.url} controls className="w-full" aria-label="Voice note preview" />
          ) : (
            <p className="text-sm text-gray-700 break-all">{pending.file.name}</p>
          )}
          {(pending.type === 'Photo' || pending.type === 'Voice Note') && (
            <ConsentQuestion value={pending.consent} onChange={(v) => setPending((p) => ({ ...p, consent: v }))} />
          )}
          <div className="flex gap-2">
            <button type="button" aria-label={pending.type === 'Voice Note' ? 'Use voice note' : 'Upload'}
              disabled={busy || ((pending.type === 'Photo' || pending.type === 'Voice Note') && !consentOk(pending.consent || { peopleShown: false }))}
              onClick={upload} className={`${BTN} ${PRIMARY} ${FOCUS}`}>
              {busy ? 'Uploading...' : pending.type === 'Voice Note' ? 'Use' : 'Upload'}
            </button>
            <button type="button" aria-label={pending.type === 'Voice Note' ? 'Discard voice note' : 'Discard'} disabled={busy} onClick={() => setPending(null)} className={`${BTN} ${SECONDARY} ${FOCUS}`}>
              Discard
            </button>
          </div>
        </div>
      )}
    </div>
  )
}

function EvidenceGrid({ evidence, editable, busyKey, onRemove, onOpenPhoto }) {
  if (!evidence.length) return null
  return (
    <ul className="grid grid-cols-1 sm:grid-cols-2 gap-3">
      {evidence.map((e) => (
        <li key={e.id} className="relative rounded-xl border border-gray-100 bg-white p-3 flex flex-col gap-2">
          {editable && (
            <button
              type="button"
              aria-label="Remove evidence"
              disabled={busyKey === `ev-${e.id}`}
              onClick={() => onRemove(e.id)}
              className={`absolute top-2 right-2 rounded-full bg-white border border-gray-200 p-1 text-gray-500 hover:text-red-700 disabled:opacity-50 ${FOCUS}`}
            >
              <X className="w-3.5 h-3.5" aria-hidden="true" />
            </button>
          )}
          {e.type === 'Photo' && e.file ? (
            <button type="button" aria-label="Open photo" onClick={() => onOpenPhoto(e.file)} className={`self-start rounded-lg ${FOCUS}`}>
              <img src={e.file} alt="Evidence photo" className="h-28 w-auto max-w-full rounded-lg object-cover" />
            </button>
          ) : e.type === 'Voice Note' && e.file ? (
            <audio src={e.file} controls className="w-full" aria-label="Voice note" />
          ) : e.type === 'Video' && e.file ? (
            <video src={e.file} controls preload="metadata" className="max-h-64 w-full rounded-lg bg-black" aria-label="Video" />
          ) : e.type === 'Text Note' ? (
            <p className="text-sm text-gray-800 whitespace-pre-wrap break-words pr-6">{e.text}</p>
          ) : e.file ? (
            <a href={e.file} target="_blank" rel="noreferrer" className={`text-sm text-red-700 hover:underline break-all rounded ${FOCUS}`}>
              {e.file.split('/').pop()}
            </a>
          ) : null}
          <p className="text-xs text-gray-400">
            {e.type} · by {e.by}, <span title={fmtDateTime(e.on)}>{relTime(e.on)}</span>
          </p>
        </li>
      ))}
    </ul>
  )
}

function InvestigationPanel({ event, inv, editable, busy, busyKey, canManageProtocols, onSetOutcome, onSaveFindings, onUpload, onText, onRemove, onGoDecision, onGoResponse, onError }) {
  const steps = inv.investigationSteps || []
  const open = inv.gates?.openInvestigationSteps || []
  const doneCount = steps.length - open.length
  const [findings, setFindings] = useState(inv.findings || '')
  const [lightbox, setLightbox] = useState(null)
  const changed = findings.trim() !== (inv.findings || '').trim()

  async function save() {
    await onSaveFindings(findings)
  }

  const link = `text-sm font-medium text-red-700 hover:underline rounded ${FOCUS}`
  return (
    <div className={card}>
      <PanelHeader title="Field investigation" sub="Do the protocol's investigation steps, record findings and evidence" />
      <div className="mb-5 flex flex-wrap items-center gap-x-3 gap-y-1">
        {inv.protocol ? (
          <>
            <p className="text-sm font-medium text-gray-900">{inv.protocol.title} ({inv.protocol.version})</p>
            <Link to={`/response-protocols?protocol=${encodeURIComponent(inv.protocol.id)}`} className={link}>View full protocol</Link>
          </>
        ) : (
          <>
            <p className="text-sm text-gray-500">No approved protocol for this disease. Record your findings below.</p>
            {canManageProtocols && event.disease && (
              <Link to={`/response-protocols?new=${encodeURIComponent(event.disease)}`} className={link}>Create one</Link>
            )}
          </>
        )}
      </div>

      {steps.length > 0 && (
        <div className="mb-7">
          <StepProgress steps={steps} open={open} handed={inv.gates?.handedOverSteps} editable={editable} />
          <StepList steps={steps} editable={editable} busyKey={busyKey} keyPrefix="inv" onSet={onSetOutcome} />
        </div>
      )}

      <label className="block mb-7">
        <span className="block text-sm font-semibold text-gray-900 mb-1.5">Field findings</span>
        <textarea
          value={findings}
          onChange={(e) => setFindings(e.target.value)}
          readOnly={!editable}
          rows={4}
          placeholder="What did you find? Cases seen, conditions, actions taken..."
          className={INPUT}
        />
        {editable && (
          <span className="mt-2 flex items-center gap-3">
            <button type="button" aria-label="Save findings" disabled={busyKey === 'findings'} onClick={save} className={`${BTN} ${PRIMARY} ${FOCUS}`}>
              {busyKey === 'findings' ? 'Saving...' : 'Save'}
            </button>
            {/* where it went, so the save is clear (KRCS 23 Nov 2026) */}
            <span role="status" className="text-sm text-gray-900">
              {changed ? 'Not saved yet.'
                : inv.findings ? <><b className="text-emerald-700">✓ Saved on this event.</b> Everyone working on it sees it here.</> : ''}
            </span>
          </span>
        )}
      </label>

      <div className="mb-7 flex flex-col gap-3">
        <h3 className="text-sm font-semibold text-gray-900">{editable ? 'Add supporting info' : 'Supporting info'}</h3>
        {editable && <EvidenceAdder busy={busyKey === 'evidence'} onUpload={onUpload} onText={onText} onError={onError} />}
        <EvidenceGrid evidence={inv.evidence || []} editable={editable} busyKey={busyKey} onRemove={onRemove} onOpenPhoto={setLightbox} />
        {!editable && !(inv.evidence || []).length && <p className="text-sm text-gray-400">No supporting info recorded.</p>}
      </div>

      {editable && event.status === 'Investigating' && (
        <div className="flex flex-col gap-2">
          <div>
            <button
              type="button"
              aria-label="Go to decision"
              disabled={!inv.gates?.canConfirm}
              onClick={onGoDecision}
              className={`${BTN} ${PRIMARY} ${FOCUS}`}
            >
              {inv.gates?.canConfirm ? 'Continue to decision' : `Go to decision (${doneCount}/${steps.length} handled)`}
            </button>
          </div>
          {!inv.gates?.canConfirm && open.length > 0 && (
            <p className="text-xs text-gray-500">Record step {open.join(', ')} to continue, or hand {open.length === 1 ? 'it' : 'them'} to a field worker.</p>
          )}
        </div>
      )}
      {/* escalated: the County MOH / PHEOC goes on to Response & close (KRCS 23 Nov 2026) */}
      {editable && event.status === 'Escalated' && onGoResponse && (
        <div className="flex flex-wrap items-center gap-3">
          <button type="button" onClick={onGoResponse} className={`${BTN} ${PRIMARY} ${FOCUS}`}>Continue to Response &amp; close →</button>
          {changed && <span className="text-sm text-gray-900">Save your findings first.</span>}
        </div>
      )}
      {lightbox && <Lightbox src={lightbox} onClose={() => setLightbox(null)} />}
    </div>
  )
}

const DECISION_OPTIONS = [
  { value: 'confirm', title: 'Confirm event', hint: 'It is a real event. RCCE steps open next.', icon: Check, enabled: (s, g, inv) => s === 'Investigating' && g?.canConfirm && !inv?.mustEscalate },
  { value: 'escalate', title: 'Escalate to County/MoH', hint: 'County or National MOH need to lead.', icon: ExternalLink, enabled: (s) => ['New', 'Verified', 'Investigating', 'Confirmed'].includes(s) },
  { value: 'close_unconfirmed', title: 'Close: no event found', hint: 'The investigation found no event. Reporters are thanked.', icon: X, enabled: (s) => s === 'Investigating' },
]

function DecisionPanel({ event, inv, editable, busy, choice, onChoose, onSubmit, onGoResponse }) {
  const [reason, setReason] = useState('')
  const [facility, setFacility] = useState(inv.nearestFacility || '')
  const [preview, setPreview] = useState(null)
  const canDecide = editable && DECISION_OPTIONS.some((o) => o.enabled(event.status, inv.gates, inv))
  const escalating = choice === 'escalate'
  const ready = !!choice && reason.trim().length > 0 && (!escalating || facility.trim().length > 0) && !busy

  useEffect(() => {
    if (!escalating || preview) return
    getEscalationPreview(event.id)
      .then((p) => {
        setPreview(p)
        if (!facility && p?.nearestFacility) setFacility(p.nearestFacility)
      })
      .catch(() => setPreview({ contacts: [], facilities: [] }))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [escalating])
  return (
    <div className={card}>
      <PanelHeader title="Decision" sub="Confirm the event, escalate it, or close it if the investigation found no event. Your sign-off is recorded." />
      {inv.suggestion?.text && !inv.decision && event.status !== 'Escalated' && (
        <p className="text-sm text-gray-600 mb-5">
          Suggestion: {inv.suggestion.text} <span className="font-medium text-gray-900">Final decision is yours.</span>
        </p>
      )}
      {inv.decision && (
        <div className="rounded-xl bg-gray-50 border border-gray-100 p-4 mb-5">
          <p className="text-sm font-semibold text-gray-900">Decision: {inv.decision.decision === 'Escalated' ? 'Escalated to the County MOH / PHEOC' : inv.decision.decision}</p>
          {inv.decision.reason && <p className="text-sm text-gray-700 mt-1 whitespace-pre-wrap break-words">{inv.decision.reason}</p>}
          <p className="text-xs text-gray-400 mt-1">
            by {inv.decision.by}, <span title={fmtDateTime(inv.decision.on)}>{relTime(inv.decision.on)}</span>
          </p>
        </div>
      )}
      {/* escalated to the County MOH / PHEOC: they record the response and close it in step 6 (KRCS 23 Nov 2026) */}
      {event.status === 'Escalated' && inv.isMoh && onGoResponse && (
        <div className="mb-5 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-gray-200 p-4">
          <p className="text-sm text-gray-900">The officer escalated this event to you. Do the response steps, then close the event in Response &amp; close.</p>
          <button type="button" onClick={onGoResponse} className={`${BTN} ${PRIMARY} ${FOCUS}`}>Go to Response &amp; close →</button>
        </div>
      )}
      {inv.mustEscalate && event.status !== 'Escalated' && (
        <div className="flex items-start gap-2 rounded-xl border border-red-200 bg-red-50 p-4 mb-5 text-sm text-red-700">
          <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" aria-hidden="true" />
          <p>
            One case of {event.diseaseName || event.disease} is an emergency: it must be escalated to County / National MOH,
            who lead the investigation. Confirming locally is not available.
          </p>
        </div>
      )}
      {canDecide && (
        <>
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 mb-5" role="group" aria-label="Decision">
            {DECISION_OPTIONS.map((o) => {
              const enabled = o.enabled(event.status, inv.gates, inv)
              const selected = choice === o.value
              const Icon = o.icon
              return (
                <button
                  key={o.value}
                  type="button"
                  disabled={!enabled || busy}
                  aria-pressed={selected}
                  aria-label={o.title}
                  onClick={() => onChoose(o.value)}
                  className={`rounded-xl border p-4 flex flex-col items-start gap-1.5 text-left disabled:opacity-40 disabled:cursor-not-allowed ${selected ? 'border-gray-900 ring-1 ring-gray-900 bg-white' : 'border-gray-200 bg-white hover:bg-gray-50'} ${FOCUS}`}
                >
                  <span className="flex items-center gap-2 text-sm font-semibold text-gray-900">
                    <Icon className="w-4 h-4 text-gray-500" aria-hidden="true" />
                    {o.title}
                  </span>
                  <span className="text-xs text-gray-500 font-normal">{o.hint}</span>
                </button>
              )
            })}
          </div>
          <label className="block mb-5">
            <span className="block text-sm font-medium text-gray-900 mb-1.5">
              {choice === 'close_unconfirmed' ? 'What did the investigation find?' : 'Reason for decision'}<span className="text-red-700"> *</span>
            </span>
            <textarea value={reason} onChange={(e) => setReason(e.target.value)} rows={3} className={INPUT} />
          </label>
          {escalating && (
            <div className="mb-5 rounded-xl border border-gray-100 bg-gray-50 p-4 flex flex-col gap-4">
              <label className="block">
                <span className="flex items-center gap-1.5 text-sm font-medium text-gray-900 mb-1.5">
                  <Building2 className="w-4 h-4 text-gray-500" aria-hidden="true" />
                  Nearest health facility<span className="text-red-700"> *</span>
                </span>
                <input
                  value={facility}
                  onChange={(e) => setFacility(e.target.value)}
                  list="facility-options"
                  placeholder="e.g. Dagahaley Hospital"
                  className={INPUT}
                />
                <datalist id="facility-options">
                  {(preview?.facilities || []).map((f) => <option key={f} value={f} />)}
                </datalist>
              </label>
              <div className="text-sm">
                <p className="font-medium text-gray-900 mb-1">This will notify</p>
                {!preview ? (
                  <p className="text-gray-400">Loading…</p>
                ) : preview.contacts.length === 0 ? (
                  <p className="text-amber-700">No County MOH / PHEOC user for this region yet. Add one in Users, or nobody will be emailed.</p>
                ) : (
                  <ul className="text-gray-600 space-y-0.5">
                    {preview.contacts.map((c, i) => (
                      <li key={i}>{c.name} · {c.level}{c.county ? ` (${c.county})` : ''}{!c.hasEmail ? ' · no email' : ''} · email and in the app</li>
                    ))}
                  </ul>
                )}
                <p className="text-xs text-gray-400 mt-2">
                  They receive the disease, signs and symptoms, cases, deaths, dates, location, nearest facility, reporter contacts,
                  and your name and reason.
                </p>
              </div>
            </div>
          )}
          <button type="button" aria-label="Sign off decision" disabled={!ready} onClick={() => onSubmit(choice, reason.trim(), facility.trim())} className={`${BTN} ${PRIMARY} ${FOCUS}`}>
            {escalating ? 'Sign off and escalate' : choice === 'close_unconfirmed' ? 'Sign off and close' : 'Sign off decision'}
          </button>
        </>
      )}
    </div>
  )
}

function ResponsePanel({ event, inv, editable, busy, busyKey, onSetOutcome, onAction, onDecide }) {
  const [summary, setSummary] = useState('')
  const steps = inv.responseSteps || []
  const open = inv.gates?.openResponseSteps || []
  const status = event.status
  const active = status === 'Confirmed' || status === 'Escalated'
  const canClose = inv.gates?.canClose && summary.trim().length > 0 && !busy

  return (
    <div className={card}>
      <PanelHeader title="Response & close" sub="Do the protocol's RCCE steps, then close and send feedback" />

      {status === 'Closed' && event.outcome === 'Discarded' && inv.decision && (
        <div className="rounded-xl bg-gray-50 border border-gray-100 p-4 mb-5">
          <p className="text-sm font-semibold text-gray-900">Decision: {inv.decision.decision}</p>
          {inv.decision.reason && <p className="text-sm text-gray-700 mt-1 whitespace-pre-wrap break-words">{inv.decision.reason}</p>}
          <p className="text-xs text-gray-400 mt-1">
            by {inv.decision.by}, <span title={fmtDateTime(inv.decision.on)}>{relTime(inv.decision.on)}</span>
          </p>
        </div>
      )}

      {!(status === 'Closed' && event.outcome === 'Discarded') && (
        <div className="mb-6">
          {steps.length === 0 ? (
            <p className="text-sm text-gray-500">This protocol has no RCCE steps.</p>
          ) : (
            <>
              {active && <StepProgress steps={steps} open={open} handed={inv.gates?.handedOverSteps} editable={editable} />}
              <StepList steps={steps} editable={editable && active} busyKey={busyKey} keyPrefix="resp" onSet={onSetOutcome} />
            </>
          )}
        </div>
      )}

      {status === 'Closed' && inv.closure && (
        <div className="rounded-xl bg-gray-50 border border-gray-100 p-4 mb-5">
          <p className="text-sm font-semibold text-gray-900">Closing summary</p>
          <p className="text-sm text-gray-700 mt-1 whitespace-pre-wrap break-words">{inv.closure.summary}</p>
          <p className="text-xs text-gray-400 mt-1">
            by {inv.closure.by}, <span title={fmtDateTime(inv.closure.on)}>{relTime(inv.closure.on)}</span>
          </p>
        </div>
      )}

      {editable && active && (
        <>
          {inv.gates?.canClose && <div className="mb-5"><OpenTasksNotice /></div>}
          <label className="block mb-5">
            <span className="block text-sm font-medium text-gray-900 mb-1.5">
              Closing summary (what was done, outcome)<span className="text-red-700"> *</span>
            </span>
            <textarea value={summary} onChange={(e) => setSummary(e.target.value)} rows={3} className={INPUT} />
          </label>
          <div className="flex flex-wrap gap-3">
            <button type="button" aria-label="Close event and notify field reporters" disabled={!canClose} onClick={() => onAction('close', summary.trim())} className={`${BTN} ${PRIMARY} ${FOCUS}`}>
              Close event and notify field reporters
            </button>
            {status === 'Confirmed' && (
              <button type="button" aria-label="Escalate to County/MoH" disabled={busy} onClick={() => onDecide('escalate')} className={`${BTN} ${SECONDARY} ${FOCUS}`}>
                Escalate to County/MoH
              </button>
            )}
          </div>
          {!inv.gates?.canClose && open.length > 0 && (
            <p className="text-xs text-gray-500 mt-2">Record response step {open.join(', ')} to close, or hand {open.length === 1 ? 'it' : 'them'} to a field worker.</p>
          )}
          <p className="text-xs text-gray-400 mt-2">Field reporters get an in-app notification.</p>
        </>
      )}

      {editable && status === 'Closed' && (
        <button type="button" aria-label="Reopen" disabled={busy} onClick={() => onAction('reopen')} className={`${BTN} ${SECONDARY} ${FOCUS}`}>
          Reopen
        </button>
      )}
    </div>
  )
}

const CHECK_STYLES = {
  Verified: { pill: 'bg-emerald-50 text-emerald-700 border-emerald-200', color: '#059669' },
  Unconfirmed: { pill: 'bg-amber-50 text-amber-700 border-amber-200', color: '#F59E0B' },
  'Not a case': { pill: 'bg-gray-100 text-gray-600 border-gray-200', color: '#9CA3AF' },
  'Not checked': { pill: 'bg-red-50 text-red-700 border-red-200', color: '#EE2435' },
}

function checkStatus(s) {
  return CHECK_STYLES[s.check?.status] ? s.check.status : 'Not checked'
}

function hasGps(s) {
  return typeof s.lat === 'number' && typeof s.lng === 'number'
}

function haversineKm(a, b) {
  const rad = (d) => (d * Math.PI) / 180
  const dLat = rad(b.lat - a.lat)
  const dLng = rad(b.lng - a.lng)
  const h = Math.sin(dLat / 2) ** 2 + Math.cos(rad(a.lat)) * Math.cos(rad(b.lat)) * Math.sin(dLng / 2) ** 2
  return 2 * 6371 * Math.asin(Math.sqrt(h))
}

function CheckPill({ signal }) {
  const st = checkStatus(signal)
  return (
    <div className="flex flex-col gap-0.5 items-start">
      <span className={`inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-medium whitespace-nowrap ${CHECK_STYLES[st].pill}`}>{st}</span>
      {signal.check?.by && (
        <span className="text-[10px] text-gray-400 whitespace-nowrap">by {signal.check.by}{signal.check.on ? `, ${relTime(signal.check.on)}` : ''}</span>
      )}
    </div>
  )
}

function FitBounds({ points }) {
  const map = useMap()
  useEffect(() => {
    if (points.length === 1) map.setView(points[0], 15)
    else if (points.length > 1) map.fitBounds(L.latLngBounds(points), { padding: [30, 30] })
  }, [map, points])
  return null
}

function ReportsMap({ signals }) {
  const gps = useMemo(() => signals.filter(hasGps), [signals])
  const noGps = signals.filter((s) => !hasGps(s))
  const points = useMemo(() => gps.map((s) => [s.lat, s.lng]), [gps])
  const maxKm = useMemo(() => {
    let max = 0
    for (let i = 0; i < gps.length; i++) {
      for (let j = i + 1; j < gps.length; j++) max = Math.max(max, haversineKm(gps[i], gps[j]))
    }
    return max
  }, [gps])
  const noGpsLabel = noGps
    .map((s) => (s.source === 'CBS' ? [`CBS ${s.ref || ''}`.trim(), s.area].filter(Boolean).join(' · ') : s.area || s.ref || s.source))
    .join(', ')
  const link = 'text-xs font-medium !text-red-700 hover:underline'

  return (
    <div className="mt-5">
      {gps.length > 0 && (
        <>
          <div className="h-[280px] w-full rounded-xl overflow-hidden border border-gray-100 relative z-0">
            <MapContainer center={points[0]} zoom={13} scrollWheelZoom={false} className="h-full w-full">
              <TileLayer url={TILE_URL} attribution={TILE_ATTRIBUTION} />
              <FitBounds points={points} />
              {gps.map((s, i) => (
                <CircleMarker
                  key={s.id || i}
                  center={[s.lat, s.lng]}
                  radius={9}
                  pathOptions={{ color: '#fff', weight: 2, fillColor: CHECK_STYLES[checkStatus(s)].color, fillOpacity: 1 }}
                >
                  <Popup>
                    <div className="text-xs text-gray-600 space-y-1 min-w-[170px]">
                      <p className="text-sm font-semibold text-gray-900">{s.channel || s.source}{s.ref ? ` ${s.ref}` : ''}</p>
                      <p>{s.area || '—'}</p>
                      <p>{fmtDateTime(s.date)} · {countLabel(s.people, s.disease)}</p>
                      <p>{checkStatus(s)}</p>
                      <p className="flex gap-3 pt-1">
                        <a className={link} href={`https://www.google.com/maps/search/?api=1&query=${s.lat},${s.lng}`} target="_blank" rel="noreferrer">Open in Google Maps</a>
                        <a className={link} href={`https://www.google.com/maps/dir/?api=1&destination=${s.lat},${s.lng}`} target="_blank" rel="noreferrer">Directions</a>
                      </p>
                    </div>
                  </Popup>
                </CircleMarker>
              ))}
            </MapContainer>
          </div>
          {maxKm > 3 && (
            <div className="mt-3 flex items-start gap-2 rounded-xl border border-amber-300 bg-amber-50 p-3 text-sm text-amber-800">
              <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" aria-hidden="true" />
              <p>These reports are about {maxKm.toFixed(1)} km apart. If they are separate outbreaks, split them into their own events.</p>
            </div>
          )}
        </>
      )}
      <p className="mt-3 text-sm text-gray-500">Reports without GPS: {noGpsLabel || 'none'}</p>
    </div>
  )
}

function SplitDialog({ signal, saving, onConfirm, onClose }) {
  const [reason, setReason] = useState('')
  useEffect(() => {
    function onKey(e) { if (e.key === 'Escape' && !saving) onClose() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [saving, onClose])
  return (
    <div className="fixed inset-0 z-[60] flex items-center justify-center p-4">
      <div className="absolute inset-0 bg-gray-900/50" onClick={saving ? undefined : onClose} />
      <div role="dialog" aria-modal="true" aria-label="Split into its own event" className="relative bg-white rounded-2xl p-6 w-full max-w-md flex flex-col gap-4">
        <h3 className="text-base font-semibold text-gray-900">Move {signal.source} {signal.ref} into its own event?</h3>
        <label className="flex flex-col gap-1.5 text-sm font-medium text-gray-900">
          Why?
          <textarea
            autoFocus
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            rows={3}
            required
            disabled={saving}
            placeholder="e.g. Different block, 10 km from the other reports"
            className={`${INPUT} font-normal`}
          />
        </label>
        <div className="flex gap-2 justify-end">
          <button type="button" aria-label="Cancel" disabled={saving} onClick={onClose} className={`${BTN} ${SECONDARY} ${FOCUS}`}>Cancel</button>
          <button type="button" aria-label="Confirm split" disabled={saving || !reason.trim()} onClick={() => onConfirm(reason.trim())} className={`${BTN} ${PRIMARY} ${FOCUS}`}>
            {saving ? 'Moving...' : 'Move'}
          </button>
        </div>
      </div>
    </div>
  )
}

// Review and merge (KRCS 16 Dec 2026): the two events side by side with the reasons they may be one outbreak, so the officer
// merges informed. Facts come from the server (compare_events); nothing here identifies a person.
function CompareDialog({ event, related, canAct, onMerge, onClose }) {
  const [pick, setPick] = useState(related[0])
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  useEffect(() => {
    let live = true
    setData(null); setError('')
    compareEvents(event.id, pick.id).then((d) => live && setData(d)).catch((e) => live && setError(e.message || 'Could not load the comparison'))
    return () => { live = false }
  }, [event.id, pick.id])
  useEffect(() => {
    function onKey(e) { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])
  const list = (v) => (v && v.length ? v.join(', ') : 'Not recorded')
  const when = (v) => (v ? fmtDateTime(v) : 'Not recorded')
  const rows = data ? [
    ['Status', (x) => STATUS_LABELS[x.status] || x.status],
    ['Disease', (x) => x.disease],
    ['Where', (x) => [list(x.areas), x.subCounty].filter((t) => t && t !== 'Not recorded').join(', ') || 'Not recorded'],
    ['First reported', (x) => when(x.firstReported)],
    ['Last reported', (x) => when(x.lastReported)],
    ['Reports', (x) => x.reports],
    ['People affected', (x) => x.people],
    ['Deaths', (x) => x.deaths],
    ['Reported through', (x) => list(x.channels)],
    ['Signs reported', (x) => list(x.signs)],
    ['Age groups', (x) => list(x.ages)],
    ['Health unit', (x) => list(x.units)],
  ] : []
  return (
    <div className="fixed inset-0 z-[60] flex items-center justify-center p-4">
      <div className="absolute inset-0 bg-gray-900/50" onClick={onClose} />
      <div role="dialog" aria-modal="true" aria-label="Compare events" className="relative flex max-h-[90vh] w-full max-w-3xl flex-col gap-4 overflow-y-auto rounded-2xl bg-white p-6">
        <div className="flex items-start justify-between gap-3">
          <h3 className="text-base font-semibold text-gray-900">Are these the same outbreak?</h3>
          <button type="button" aria-label="Close" onClick={onClose} className={`text-sm font-semibold text-gray-700 hover:underline rounded ${FOCUS}`}>Close</button>
        </div>
        {related.length > 1 && (
          <div className="flex flex-wrap gap-2" role="group" aria-label="Choose an event to compare">
            {related.map((r) => (
              <button key={r.id} type="button" aria-pressed={pick.id === r.id} onClick={() => setPick(r)}
                className={`rounded-full border px-3 py-1 text-xs font-semibold ${pick.id === r.id ? 'border-red-600 bg-red-50 text-red-800' : 'border-gray-200 text-gray-800'} ${FOCUS}`}>{r.id}</button>
            ))}
          </div>
        )}
        {error && <p className="text-sm text-red-700" role="alert">{error}</p>}
        {!data && !error && <p className="text-sm text-gray-700">Loading…</p>}
        {data && (
          <>
            <div>
              <h4 className="text-sm font-bold text-gray-900">Why they may be related</h4>
              <ul className="mt-1.5 space-y-1 text-sm text-gray-900">
                {data.why.map((w, i) => (
                  <li key={i} className="flex items-start gap-2">
                    <span className={`mt-1.5 h-2 w-2 shrink-0 rounded-full ${w.kind === 'match' ? 'bg-green-600' : 'bg-amber-500'}`} aria-hidden="true" />
                    <span><span className="sr-only">{w.kind === 'match' ? 'Matches: ' : 'Differs: '}</span>{w.text}</span>
                  </li>
                ))}
              </ul>
            </div>
            {data.duplicate && (
              <div className="rounded-lg border border-amber-300 bg-amber-50 p-3 text-sm text-amber-950" role="note">
                <p className="font-bold">Possible duplicate report</p>
                <p className="mt-0.5">All three measures are met:</p>
                <ul className="mt-1 space-y-1">
                  {data.duplicate.measures.map((m, i) => (
                    <li key={i} className="flex items-start gap-2"><Check className="mt-0.5 h-4 w-4 shrink-0 text-amber-800" aria-hidden="true" /><span>{m}</span></li>
                  ))}
                </ul>
                <p className="mt-2">{data.duplicate.advice}</p>
              </div>
            )}
            <div className="overflow-x-auto">
              <table className="w-full min-w-[480px] border-collapse border border-gray-200 text-sm">
                <thead>
                  <tr className="bg-gray-50 text-left">
                    <th className={TH}><span className="sr-only">Detail</span></th>
                    <th className={TH}>This event: <b>{data.a.id}</b></th>
                    <th className={TH}>Other event: <Link to={`/alerts-signals/${data.b.id}`} className={`font-bold text-red-700 hover:underline ${FOCUS}`}>{data.b.id}</Link></th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map(([label, get]) => {
                    const a = get(data.a), b = get(data.b)
                    return (
                      <tr key={label} className={String(a) !== String(b) ? 'bg-amber-50/40' : ''}>
                        <th scope="row" className={`${TD} text-left font-semibold`}>{label}</th>
                        <td className={TD}>{a}</td>
                        <td className={TD}>{b}</td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
            <p className="text-xs text-gray-700">Rows that differ are shaded. Merging moves every report of this event into {pick.id} and closes this event as merged.</p>
          </>
        )}
        <div className="flex justify-end gap-2">
          <button type="button" onClick={onClose} className={`${BTN} ${SECONDARY} ${FOCUS}`}>Keep separate</button>
          {canAct && <button type="button" disabled={!data} onClick={() => onMerge(pick)} className={`${BTN} ${PRIMARY} ${FOCUS}`}>Merge into {pick.id}</button>}
        </div>
      </div>
    </div>
  )
}

function MergeDialog({ eventId, relatedId, saving, onConfirm, onClose }) {
  const [note, setNote] = useState('')
  useEffect(() => {
    function onKey(e) { if (e.key === 'Escape' && !saving) onClose() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [saving, onClose])
  return (
    <div className="fixed inset-0 z-[60] flex items-center justify-center p-4">
      <div className="absolute inset-0 bg-gray-900/50" onClick={saving ? undefined : onClose} />
      <div role="dialog" aria-modal="true" aria-label="Merge events" className="relative bg-white rounded-2xl p-6 w-full max-w-md flex flex-col gap-4">
        <h3 className="text-base font-semibold text-gray-900">
          Move all reports from {eventId} into {relatedId}? This event will be closed as merged.
        </h3>
        <label className="flex flex-col gap-1.5 text-sm font-medium text-gray-900">
          Why are these the same outbreak?
          <textarea
            autoFocus
            value={note}
            onChange={(e) => setNote(e.target.value)}
            rows={3}
            required
            disabled={saving}
            className={`${INPUT} font-normal`}
          />
        </label>
        <div className="flex gap-2 justify-end">
          <button type="button" aria-label="Cancel" disabled={saving} onClick={onClose} className={`${BTN} ${SECONDARY} ${FOCUS}`}>Cancel</button>
          <button type="button" aria-label="Merge" disabled={saving || !note.trim()} onClick={() => onConfirm(note.trim())} className={`${BTN} ${PRIMARY} ${FOCUS}`}>
            {saving ? 'Merging...' : 'Merge'}
          </button>
        </div>
      </div>
    </div>
  )
}

function Skeleton() {
  return (
    <div className="flex flex-col gap-6 animate-pulse" aria-busy="true" aria-label="Loading event">
      <div className="h-36 rounded-2xl bg-gray-200" />
      <div className="h-24 rounded-2xl bg-gray-100" />
      {[0, 1, 2].map((i) => (
        <div key={i} className="bg-white rounded-2xl border border-gray-100 p-7 space-y-3">
          <div className="h-5 w-1/4 bg-gray-100 rounded" />
          <div className="h-3 w-full bg-gray-100 rounded" />
          <div className="h-3 w-2/3 bg-gray-100 rounded" />
        </div>
      ))}
    </div>
  )
}

// Event opened from Epi Trends: the CBS reports behind the trend, fetched live from CBS (nothing saved).
function TrendCbsReports({ eventId }) {
  const [data, setData] = useState(null)
  const [loading, setLoading] = useState(false)
  if (!data) {
    return (
      <button type="button" disabled={loading} className={`mb-3 inline-flex items-center gap-1.5 text-sm font-medium text-red-700 hover:underline rounded ${FOCUS}`}
        onClick={() => { setLoading(true); getTrendCbsReports(eventId).then(setData).catch((e) => setData({ reports: [], why: e.message })).finally(() => setLoading(false)) }}>
        <Phone className="w-4 h-4" aria-hidden="true" /> {loading ? 'Looking up CBS reports… (can take a few seconds)' : 'Show the CBS reports behind this trend'}
      </button>
    )
  }
  if (!data.reports.length) return <p className="mb-3 text-sm text-gray-500">{data.why}</p>
  return (
    <div className="mb-3 rounded-xl border border-gray-100">
      <p className="px-4 pt-3 text-xs font-medium text-gray-500">CBS reports behind this trend ({data.reports.length}){data.contacts ? '' : ' · volunteer contacts are switched off'}</p>
      <ul className="divide-y divide-gray-100">
        {data.reports.map((r) => (
          <li key={r.case} className="px-4 py-3 text-sm">
            <p className="text-gray-900">{r.case} <span className="text-gray-500">· {(parseDate(r.date) || new Date(r.date)).toLocaleDateString('en-GB', { day: 'numeric', month: 'short' })} · {r.area || '—'} · {r.cases} {r.cases === 1 ? 'case' : 'cases'}</span></p>
            {data.contacts && (r.name || r.phone) && (
              <p className="text-xs text-gray-600 mt-0.5">
                {r.name || '—'} · CBS volunteer
                {r.phone && <> · <a href={`tel:${r.phone}`} className={`font-medium text-red-700 hover:underline rounded ${FOCUS}`}>Call {r.phone}</a></>}
                {r.assignedTo?.length > 0 && <span className="text-gray-400"> · Covers: {r.assignedTo.join('; ')}</span>}
              </p>
            )}
          </li>
        ))}
      </ul>
    </div>
  )
}

// CBS: the volunteer's contact is fetched from CBS only when asked, and never saved.
function CbsContact({ signal: s, canAct }) {
  const [c, setC] = useState(null)
  const [loading, setLoading] = useState(false)
  if (!canAct) return <span className="text-sm text-gray-900">CBS case {s.ref || '—'}</span>
  if (!c) {
    return (
      <div className="flex flex-col gap-0.5">
        <span className="text-sm text-gray-900">CBS case {s.ref || '—'}</span>
        <button type="button" disabled={loading} onClick={() => { setLoading(true); getCbsContact(s.id).then(setC).catch((e) => setC({ available: false, why: e.message })).finally(() => setLoading(false)) }}
          className={`inline-flex items-center gap-1 text-sm font-semibold text-red-700 hover:underline rounded ${FOCUS}`}>
          <Phone className="w-3 h-3" aria-hidden="true" /> {loading ? 'Getting contact…' : 'Show volunteer contact'}
        </button>
      </div>
    )
  }
  if (!c.available) return <span className="text-sm text-gray-900">{c.why}</span>
  return (
    <div className="flex flex-col gap-0.5">
      <span className="text-gray-900">{c.name || '—'} <span className="text-sm text-gray-700">· CBS volunteer</span></span>
      {c.phone && (
        <a href={`tel:${c.phone}`} className={`inline-flex items-center gap-1 text-sm font-semibold text-red-700 hover:underline rounded ${FOCUS}`}>
          <Phone className="w-3 h-3" aria-hidden="true" /> Call {c.phone}
        </a>
      )}
      {c.assignedTo?.length > 0 && <span className="text-sm text-gray-900">Covers: {c.assignedTo.join('; ')}</span>}
    </div>
  )
}

function ReporterContact({ signal: s, canAct, inline = false }) {
  if (s.source === 'CBS') return <CbsContact signal={s} canAct={canAct} />
  if (s.source !== 'Field') return <span className="text-xs">Contact through {s.source} (ref {s.ref || '—'})</span>
  const unit = s.unit && <span className="text-sm text-gray-900">Health unit: {s.unit}</span>   // the CHP's CHU
  if (!s.reporter) return unit || '—'   // the server sends contacts to officers who act and on escalated events
  if (inline) {   // one line in the Signal captured table (KRCS 23 Nov 2026)
    return <>{[s.reporter.name || '—', s.unit, s.reporter.phone || 'no phone on profile'].filter(Boolean).join(' · ')}</>
  }
  return (
    <div className="flex flex-col gap-0.5">
      <span className="text-gray-900">{s.reporter.name || '—'}</span>
      {unit}
      {/* the number only: calling is done in Verification (KRCS 20 Nov 2026) */}
      {s.reporter.phone ? (
        <span className="text-sm text-gray-900">Phone: {s.reporter.phone}</span>
      ) : (
        <span className="text-sm text-gray-700">No phone on profile</span>
      )}
    </div>
  )
}

// The result of an officer's disease decision, kept on the page until closed (a toast disappears too quickly to read).
// When the report leaves the Review Queue it is resolved without an investigation, so the officer is offered a
// follow-up task (e.g. a CHP checks on the person) right here.
const NOTICE_TONE = {
  resolved: 'border-green-200 bg-green-50 text-green-900',
  info: 'border-blue-200 bg-blue-50 text-blue-900',
}

function DecisionNotice({ notice, onClose }) {
  const tasks = useEventTasks()
  const ref = useRef(null)
  useEffect(() => { ref.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' }) }, [notice])
  if (!notice) return null
  const Icon = notice.tone === 'resolved' ? CheckCircle2 : Info
  return (
    <div ref={ref} role="status" className={`mb-4 rounded-xl border px-4 py-3 ${NOTICE_TONE[notice.tone] || NOTICE_TONE.info}`}>
      <div className="flex items-start gap-3">
        <Icon className="w-5 h-5 mt-0.5 shrink-0" aria-hidden="true" />
        <div className="min-w-0 flex-1">
          <p className="text-sm font-semibold">{notice.title}</p>
          {notice.body && <p className="mt-0.5 text-sm opacity-90">{notice.body}</p>}
          {notice.tone === 'resolved' && (
            <div className="mt-3 flex flex-wrap items-center gap-3">
              {tasks?.canAssign && (
                <button
                  type="button"
                  onClick={() => tasks.openAssign({ type: 'Follow-up', title: `Follow up ${notice.ref}: ${notice.name}` })}
                  className={`${BTN} ${PRIMARY} ${FOCUS} !px-4 !py-2`}
                >
                  Assign a follow-up task
                </button>
              )}
              <Link to="/epi-trends" className={`text-sm font-semibold underline-offset-2 hover:underline rounded ${FOCUS}`}>Open Epi Trends</Link>
              <Link to="/alerts-signals" className={`text-sm font-semibold underline-offset-2 hover:underline rounded ${FOCUS}`}>Back to the Review Queue</Link>
            </div>
          )}
        </div>
        <button type="button" onClick={onClose} aria-label="Close" className={`shrink-0 rounded p-1 opacity-70 hover:opacity-100 ${FOCUS}`}>
          <X className="w-4 h-4" aria-hidden="true" />
        </button>
      </div>
    </div>
  )
}

// ---------- the page header (KRCS 23 Nov 2026): one card instead of the coloured banner, the Case overview and the
// list of related events. Title, status, risk; the place under the title; a small Context chip; the steps.
// An event that was merged into another (KRCS 16 Dec 2026): no risk, AI triage or steps here, because the work continues in the
// other event. It says where to go, which reports moved, and keeps the history.
function MergedEventView({ event }) {
  const place = [event.area, event.subCounty].filter(Boolean).join(', ')
  return (
    <div className="flex flex-col gap-4">
      <div className="rounded-2xl border border-gray-200 bg-white p-5 sm:p-6">
        <div className="flex flex-wrap items-center gap-2">
          <h1 className="text-xl font-semibold text-gray-900 sm:text-2xl">{event.diseaseName || String(event.title || '').split(' · ')[0]}</h1>
          <span className="inline-flex items-center rounded-full border border-gray-300 bg-gray-50 px-3 py-0.5 text-xs font-semibold text-gray-800">Merged</span>
        </div>
        <p className="mt-1 text-sm text-gray-900">{event.id}{place ? ` · ${place}` : ''}</p>
        <div className="mt-4 flex flex-wrap items-center gap-3 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-950">
          <Link2 className="h-4 w-4 shrink-0" aria-hidden="true" />
          <span>This event was merged into <b>{event.mergedInto}</b>. The work continues there.</span>
          <Link to={`/alerts-signals/${encodeURIComponent(event.mergedInto)}`} className={`${BTN} ${PRIMARY} ${FOCUS} !px-4 !py-1.5`}>Open {event.mergedInto}</Link>
        </div>
        {event.mergedRefs?.length > 0 && (
          <div className="mt-4">
            <h2 className="text-sm font-bold text-gray-900">Reports moved to {event.mergedInto}</h2>
            <p className="mt-1 text-sm text-gray-900">{event.mergedRefs.map((r, i) => <span key={r}>{i ? ', ' : ''}<span className="font-mono text-xs">{r}</span></span>)}</p>
          </div>
        )}
      </div>
      {event.timeline?.length > 0 && (
        <div className="rounded-2xl border border-gray-200 bg-white p-5 sm:p-6">
          <h2 className="text-sm font-bold text-gray-900">Update history</h2>
          <ul className="mt-2 divide-y divide-gray-100 text-sm text-gray-900">
            {event.timeline.map((t, i) => (
              <li key={i} className="py-2">
                <b>{t.action}</b> · {fmtDateTime(t.at)}{t.user ? ` · ${t.user}` : ''}
                {t.note && <span className="block text-gray-700">{t.note}</span>}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  )
}

function EventHeader({ event, isCha, ctx, canAct, onMerge, children }) {
  const [panel, setPanel] = useState(null)   // 'risk' | 'real' | null: only the one clicked last stays open (KRCS 16 Dec 2026)
  const toggle = (k) => setPanel((p) => (p === k ? null : k))
  const [relOpen, setRelOpen] = useState(false)
  const place = [event.area, event.subCounty].filter(Boolean).join(', ')
  const related = event.related || []
  const facts = [
    event.units?.length ? event.units.join(', ') : null,
    countLabel(event.people, event.disease),
  ].filter(Boolean)
  const channels = (event.channels?.length ? event.channels : (event.sources || [])).join(', ')
  return (
    <div className="overflow-visible rounded-2xl border border-gray-200 bg-white">
      <div className={`flex flex-wrap items-start justify-between gap-4 rounded-t-2xl p-5 text-white sm:p-6 ${isCha ? BANNER.standard : BANNER[event.severity] || BANNER.standard}`}>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="text-xl font-semibold leading-tight sm:text-2xl">{event.diseaseName || String(event.title || '').split(' · ')[0]}</h1>
            <span className="inline-flex items-center rounded-full border border-white/70 bg-white/10 px-3 py-0.5 text-xs font-semibold">
              {statusLabel(event.status, event.outcome)}
            </span>
            {(() => {
              const pr = priorityOf(event)
              return pr && pr.key !== 'routine' ? (
                <span title={pr.reasons.join(' · ')} className="inline-flex items-center rounded-full bg-white px-3 py-0.5 text-xs font-bold text-red-700">{pr.label}</span>
              ) : null
            })()}
            {!isCha && <TriageRisk risk={event.risk} event={event} open={panel === 'risk'} onToggle={() => toggle('risk')} />}
          </div>
          <p className="mt-2 text-sm">
            <MapPin className="mr-1 inline w-4 h-4 -mt-0.5" aria-hidden="true" />
            <b>{place || 'Location missing'}</b>
            {' · '}{facts.join(' · ')}
            {event.deaths > 0 && <b> · {event.deaths} {event.deaths === 1 ? 'death' : 'deaths'}</b>}
          </p>
          <p className="mt-0.5 text-xs text-white/90">
            {event.id}{channels ? ` · ${channels}` : ''} · {event.reports > 1
              ? `${event.reports} reports, first ${fmtDateTime(event.firstSeen)}, latest ${fmtDateTime(event.lastSeen)}`
              : `Reported ${fmtDateTime(event.firstSeen)}`}
          </p>
          {event.linkedAlert && (
            <p className="mt-3 inline-flex flex-wrap items-center gap-x-2 gap-y-1 rounded-lg border border-white/60 bg-white/15 px-3 py-1.5 text-sm font-semibold text-white">
              <TrendingUp className="h-4 w-4 shrink-0" aria-hidden="true" />
              <span>Unusual in the area: part of an Epi Trends alert, rise in {event.linkedAlert.place || event.subCounty}{event.linkedAlert.week ? `, ${event.linkedAlert.week}` : ''}</span>
              <Link to={`/epi-trends/${event.linkedAlert.id}`} className={`underline hover:no-underline rounded ${FOCUS}`}>View alert</Link>
            </p>
          )}
        </div>
      </div>
      <div className="px-5 pb-5 pt-1 sm:px-6 sm:pb-6">

      {!isCha && <EventAssessment event={event} open={panel === 'real'} onToggle={() => toggle('real')} onShowContext={() => setPanel('context')} stamp={`${event.status}|${event.lastSeen}|${event.risk?.score}`} />}

      {panel === 'context' && (
        <section aria-label="Full context" className="mt-4 rounded-xl border border-gray-200 bg-white p-4">
          <div className="mb-3 flex items-center justify-between gap-3">
            <h2 className="text-base font-bold text-gray-900">Full context for this event</h2>
            <button type="button" onClick={() => setPanel(null)} className={`text-sm font-semibold text-red-700 hover:underline rounded ${FOCUS}`}>Hide full context</button>
          </div>
          <ContextPanel subCounty={event.subCounty} county={event.county} people={event.people} disease={event.disease} bare />
        </section>
      )}

      {(event.dataWarning || related.length > 0 || event.movedIn?.length > 0) && (
        <div className="mt-3 flex flex-col gap-1.5 text-sm text-gray-900">
          {event.dataWarning && (
            <p><AlertTriangle className="mr-1.5 inline w-4 h-4 -mt-0.5 text-amber-500" aria-hidden="true" />{event.dataWarning}</p>
          )}
          {(event.movedIn || []).map((m) => (
            <p key={m.from}>
              <Link2 className="mr-1.5 inline w-4 h-4 -mt-0.5 text-amber-500" aria-hidden="true" />
              {m.count} {m.count === 1 ? 'report' : 'reports'} from{' '}
              <Link to={`/alerts-signals/${encodeURIComponent(m.from)}`} className={`font-semibold text-red-700 hover:underline rounded ${FOCUS}`}>{m.from}</Link>{' '}
              {m.count === 1 ? 'has' : 'have'} not been verified yet.
            </p>
          ))}
          {related.length > 0 && (
            <div>
              <p>
                <AlertTriangle className="mr-1.5 inline w-4 h-4 -mt-0.5 text-amber-500" aria-hidden="true" />
                <b>{related.length} other {related.length === 1 ? 'event' : 'events'} nearby may be the same outbreak.</b>{' '}
                {related.length === 1
                  ? `Same disease in ${event.subCounty || 'the same area'}${related[0].apart ? `, first reported ${related[0].apart} apart` : ''}. `
                  : `Same disease in ${event.subCounty || 'the same area'}, each within 7 days of this one. `}
                <button type="button" onClick={() => setRelOpen(true)} className={`font-semibold text-red-700 hover:underline rounded ${FOCUS}`}>
                  {canAct ? 'Review and merge' : 'Compare them'}
                </button>
              </p>
              {relOpen && <CompareDialog event={event} related={related} canAct={canAct} onMerge={(r) => { setRelOpen(false); onMerge(r) }} onClose={() => setRelOpen(false)} />}
            </div>
          )}
        </div>
      )}

      {children && <div className="mt-5">{children}</div>}
      </div>
    </div>
  )
}

// After a CHA confirms Verification, an officer escalates, or an event closes: say so clearly, then back to the
// Review Queue (KRCS 23 Nov 2026). Goes back by itself after a few seconds.
function DoneScreen({ done, onBack }) {
  const [left, setLeft] = useState(5)
  useEffect(() => {
    if (left <= 0) { onBack(); return undefined }
    const t = setTimeout(() => setLeft((n) => n - 1), 1000)
    return () => clearTimeout(t)
  }, [left, onBack])
  return (
    <div role="status" className="mx-auto mt-6 max-w-lg rounded-2xl border border-gray-200 bg-white p-8 text-center">
      <CheckCircle2 className="mx-auto mb-3 w-12 h-12 text-emerald-600" aria-hidden="true" />
      <h2 className="text-xl font-semibold text-gray-900">{done.title}</h2>
      <p className="mt-2 text-sm text-gray-900">{done.body}</p>
      <button type="button" onClick={onBack} className={`${BTN} ${PRIMARY} ${FOCUS} mt-6`}>Back to the Review Queue</button>
      <p className="mt-3 text-xs text-gray-700">Going back in {left} second{left === 1 ? '' : 's'}…</p>
    </div>
  )
}

export default function EventDetail() {
  const { id } = useParams()
  const location = useLocation()
  const navigate = useNavigate()
  const { has } = useCapabilities()
  const canManageProtocols = has('manage_response_protocols')

  const [event, setEvent] = useState(null)
  const [inv, setInv] = useState(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [forbidden, setForbidden] = useState(false)
  const [busy, setBusy] = useState(false)
  const [busyKey, setBusyKey] = useState(null)
  const [openStep, setOpenStep] = useState(() => Number(new URLSearchParams(window.location.search).get('step')) || null)
  const [choice, setChoice] = useState(null)
  const [toast, setToast] = useState({ show: false, message: '', error: false })
  const [notice, setNotice] = useState(null)
  const toastTimer = useRef(null)
  const panelRef = useRef(null)
  const scrollNext = useRef(false)
  const [splitTarget, setSplitTarget] = useState(null)
  const [splitting, setSplitting] = useState(false)
  const [mergeTarget, setMergeTarget] = useState(null)
  const [merging, setMerging] = useState(false)
  const [contextSummary, setContextSummary] = useState(null)
  const [done, setDone] = useState(null)   // {title, body}: the confirmation shown before going back to the queue

  const showToast = useCallback((message, isError = false, ms = isError ? 10000 : 6000) => {
    setToast({ show: true, message, error: isError })
    clearTimeout(toastTimer.current)
    toastTimer.current = setTimeout(() => setToast((t) => ({ ...t, show: false })), ms)
  }, [])
  useEffect(() => () => clearTimeout(toastTimer.current), [])

  const fail = useCallback((e, fallback) => {
    if (e.status === 403) setForbidden(true)
    else showToast(e.message || fallback, true)
  }, [showToast])

  const load = useCallback(() => {
    let cancelled = false
    setLoading(true)
    setError('')
    setForbidden(false)
    Promise.all([getReviewEvent(id), getInvestigation(id)])
      .then(([ev, iv]) => {
        if (cancelled) return
        setEvent(ev)
        setInv(iv)
      })
      .catch((e) => {
        if (cancelled) return
        if (e.status === 403) setForbidden(true)
        else setError(e.message || 'We could not load this event.')
      })
      .finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
  }, [id])

  useEffect(() => {
    setEvent(null)
    setInv(null)
    setNotice(null)
    setOpenStep(Number(new URLSearchParams(window.location.search).get('step')) || null)
    return load()
  }, [load])

  // quiet refresh after a task change, so the audit timeline shows it without reloading the page
  // bumped when the report itself changes on this page (signs added from a voice note), so AI triage reloads
  const [reportVersion, setReportVersion] = useState(0)
  const refreshEvent = useCallback(() => {
    triageCache.delete(id)
    Promise.all([getReviewEvent(id), getInvestigation(id)])
      .then(([ev, iv]) => { setEvent(ev); setInv(iv) })
      .catch(() => {})
  }, [id])

  // An officer chose a report's disease here: it stays (same disease), moves to that disease's event,
  // or leaves the Review Queue (diseases followed in Epi Trends, e.g. malaria).
  const handleDiseaseDecided = useCallback((r, ref) => {
    const name = r.suspected_disease_name || 'the case definition'
    if (r.event && r.event !== id) {
      showToast(`${ref}: ${name}. Moved to ${r.event}.`, false, 8000)
      navigate(`/alerts-signals/${encodeURIComponent(r.event)}`)
      return
    }
    if (!r.event) {
      const last = (event?.signals || []).length <= 1
      setNotice({ tone: 'resolved', ref, name, title: `Resolved: ${ref} is ${name}`,
        body: `${name} is not investigated case by case, so ${last ? 'this event is closed' : 'this report left the event'} without verification or investigation. It is followed in Epi Trends, where a rise in cases raises an alert. The sub-county team was emailed. If someone should check on the person, assign a follow-up task.` })
    } else if (r.suspected_disease && event && r.suspected_disease !== event.disease) {
      setNotice({ tone: 'info', title: `${ref}: ${name}`, body: `This event now continues as ${name}. The risk score was updated, and questions that differ were reset.` })
    } else {
      setNotice({ tone: 'info', title: `${ref}: ${name} confirmed`, body: 'The risk score was updated.' })
    }
    refreshEvent()
  }, [id, event, navigate, refreshEvent, showToast])

  const stepInfo = useMemo(() => (event && inv ? computeSteps(event, inv) : null), [event, inv])
  const currentStep = stepInfo?.current

  const status = event?.status
  const seenStatus = useRef(null)   // { id, status } this page has shown
  useEffect(() => {
    if (!status || !currentStep) return
    const first = seenStatus.current?.id !== event?.id
    seenStatus.current = { id: event?.id, status }
    // the step asked for in the link (View details: Signal captured) is kept when the page opens (KRCS 19 Nov 2026)
    if (first && new URLSearchParams(window.location.search).get('step')) return
    setOpenStep(currentStep)
    // only re-open the current step when the status changes
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [status, currentStep ? 1 : 0])

  useEffect(() => {
    if (scrollNext.current) {
      scrollNext.current = false
      panelRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
    }
  }, [openStep])

  const ctxSubCounty = event?.subCounty
  const ctxCounty = event?.county
  const ctxPeople = event?.people
  const ctxDisease = event?.disease
  const hasEvent = !!event
  useEffect(() => {
    if (!hasEvent) { setContextSummary(null); return undefined }
    let cancelled = false
    getPlaceContext({ subCounty: ctxSubCounty, county: ctxCounty, people: ctxPeople, disease: ctxDisease })
      .then((c) => { if (!cancelled) setContextSummary(c) })
      .catch(() => { if (!cancelled) setContextSummary(null) })
    return () => { cancelled = true }
  }, [hasEvent, ctxSubCounty, ctxCounty, ctxPeople, ctxDisease])

  function selectStep(n) {
    scrollNext.current = true
    setOpenStep(n)
  }

  const signals = useMemo(
    () => [...(event?.signals || [])].sort((a, b) => (parseDate(b.date)?.getTime() || 0) - (parseDate(a.date)?.getTime() || 0)),
    [event]
  )
  // field reports on this event, oldest first, for "Which disease is it?" (CBS reports carry no symptoms here)
  const fieldReports = useMemo(
    () => [...new Set([...signals].reverse().filter((s) => s.source === 'Field' && s.ref).map((s) => s.ref))],
    [signals]
  )
  // fetch Verification / AI triage in the background while Signal captured is open (KRCS 20 Nov 2026)
  const hasField = fieldReports.length > 0
  useEffect(() => { if (id && hasField) loadTriage(id).catch(() => {}) }, [id, hasField])

  async function runInv(key, fn, fallback) {
    setBusyKey(key)
    try {
      setInv(await fn())
      return true
    } catch (e) {
      fail(e, fallback)
      return false
    } finally {
      setBusyKey(null)
    }
  }

  async function runAction(action, text, facility) {
    setBusy(true)
    triageCache.delete(event.id)   // the status changes what Verification and AI triage show
    try {
      const updated = await setEventStatus(event.id, action, text || '', facility || '')
      // closed or escalated: say so, then back to the queue (KRCS 23 Nov 2026); a CHA who discards stays, to refer
      // the patient if needed
      const what = `${event.id} · ${event.title}`
      if (action === 'escalate') {
        setDone({ title: 'Escalated to the County MOH / PHEOC', notice: `${event.id} escalated.`,
          body: `${what}. The County MOH / PHEOC team has been emailed and told in the app. They take the investigation from here.` })
        return true
      }
      if (CLOSING.has(action) && !(action === 'discard' && isCha)) {
        setDone({ title: action === 'discard' ? 'Signal discarded' : 'Event closed', notice: `${event.id} ${action === 'discard' ? 'discarded' : 'closed'}.`,
          body: `${what}. ${action === 'discard' ? 'The reporter is told in the app.' : 'Field reporters are told in the app.'}` })
        return true
      }
      setEvent(updated)
      setInv(await getInvestigation(event.id))
      setChoice(null)
      showToast(action === 'discard' ? 'Signal discarded. If the person still needs care, refer them below.' : `${ACTION_LABELS[action]} done`)
      return true
    } catch (e) {
      fail(e, 'Could not update the event')
      return false
    } finally {
      setBusy(false)
    }
  }

  async function answer(n, value) {
    const wasNew = event.status === 'New'
    const ok = await runInv(`q-${n}`, () => answerVerification(event.id, n, value), 'Could not save the answer')
    if (ok && wasNew) {
      getReviewEvent(event.id).then(setEvent).catch(() => {})
    }
  }

  async function checkSignal(s, reached, meets, noteText) {
    const ok = await runInv(`chk-${s.id}`, () => checkReport(event.id, s.id, reached, meets, noteText), 'Could not save the check')
    if (!ok) return
    try {
      setEvent(await getReviewEvent(event.id))
    } catch (e) {
      fail(e, 'Could not refresh the reports')
    }
    showToast('Saved')
  }

  async function confirmSplit(reason) {
    setSplitting(true)
    try {
      const res = await splitReport(event.id, splitTarget.id, reason)
      const newEvent = res?.newEvent
      setSplitTarget(null)
      const [ev, iv] = await Promise.all([getReviewEvent(event.id), getInvestigation(event.id)])
      setEvent(ev)
      setInv(iv)
      showToast(
        <span>Moved to {newEvent} <Link to={`/alerts-signals/${newEvent}`} className="underline font-semibold">View</Link></span>,
        false,
        8000
      )
    } catch (e) {
      fail(e, 'Could not split the report')
    } finally {
      setSplitting(false)
    }
  }

  async function confirmMerge(mergeNote) {
    setMerging(true)
    try {
      await mergeEvents(event.id, mergeTarget.id, mergeNote)
      const target = mergeTarget.id
      setMergeTarget(null)
      showToast(`Merged into ${target}`)
      navigate(`/alerts-signals/${target}`)
    } catch (e) {
      fail(e, 'Could not merge the events')
    } finally {
      setMerging(false)
    }
  }

  function setOutcome(key, n, outcome, reason) {
    return runInv(key, () => setStepOutcome(event.id, n, outcome, reason), 'Could not update the step')
  }

  function saveFindingsText(text) {
    return runInv('findings', () => saveFindings(event.id, text), 'Could not save findings')
  }

  function uploadEvidence(type, file, consent) {
    return runInv('evidence', async () => {
      const url = await uploadFile(file, 1)
      return addEvidence(event.id, type, url, null, consent)   // consent = { people_shown, consent, consent_recorded_on }
    }, 'Could not upload the file')
  }

  function addTextEvidence(text) {
    return runInv('evidence', () => addEvidence(event.id, 'Text Note', null, text), 'Could not add the note')
  }

  function removeEvidenceItem(evidenceId) {
    return runInv(`ev-${evidenceId}`, () => removeEvidence(event.id, evidenceId), 'Could not remove the item')
  }

  function openDecision(value) {
    setChoice(value)
    selectStep(5)
  }

  const backTo = { pathname: '/alerts-signals', search: location.search }
  function backToQueue(notice) {
    const p = new URLSearchParams(location.search)
    p.delete('step')
    navigate({ pathname: '/alerts-signals', search: p.toString() ? `?${p}` : '' }, { state: { notice } })
  }
  const canAct = !!inv?.canAct
  // the steps this user sees and works on, from the step boxes in Roles & Permissions (KRCS 19 Nov 2026)
  // escalated to the county / MOH: the event stops at AI triage, later steps are not shown (KRCS 20 Nov 2026)
  // escalated: the officer stops at AI triage; the County MOH / PHEOC it was handed to works on steps 4 to 6
  const allowed = (inv?.steps || [1, 2, 3, 4, 5, 6]).filter((n) => status !== 'Escalated' || n <= 3 || inv?.isMoh)
  const can = (n) => allowed.includes(n)
  const canVerify = can(2) && ['New', 'Investigating'].includes(status)
  const canSplit = (can(2) || can(3)) && status !== 'Closed' && signals.length >= 2
  // a CHA works on Signal captured and Verification only (KRCS 19 Nov 2026)
  const isCha = !!inv?.isCha
  const wanted = openStep || currentStep || (isCha ? 2 : 3)
  // a step the role cannot see opens the nearest one before it (or the first it can see)
  const shown = can(wanted) ? wanted : [...allowed].reverse().find((n) => n < wanted) || allowed[0] || null
  // the address keeps ?step= in step with the step on screen, so a refresh or a shared link opens the same step
  // (KRCS 23 Nov 2026)
  const eventId = event?.id
  useEffect(() => {
    if (!shown || !eventId) return
    const p = new URLSearchParams(window.location.search)
    if (p.get('step') === String(shown)) return
    p.set('step', String(shown))
    window.history.replaceState(window.history.state, '', `${window.location.pathname}?${p}`)
  }, [shown, eventId])
  // Tasks (KRCS 20 Nov 2026): assigned in Field investigation and Response & close, not in Decision; after a discard a
  // CHA can still refer the person (a Referral task for the CHP), shown at the step the signal was discarded at
  const discardedAt = (stepInfo?.states || []).indexOf('discarded') + 1
  const showTasks = (shown === 4 || shown === 6) ? inv?.tasks?.see !== false : status === 'Closed' && event.outcome === 'Discarded' && shown === discardedAt

  // Signal captured's button goes to the step the event is at (KRCS 19 Nov 2026: after Confirm and save it no longer
  // says Continue to Verification)
  const nextFromCapture = (() => {
    const target = Math.max(2, Math.min(currentStep || 2, ...(allowed.length ? [Math.max(...allowed)] : [2])))
    if (!can(target)) return null
    const label = STEPS[target - 1]?.label || 'Verification'
    const verb = stepInfo?.states?.[target - 1] === 'current' ? 'Continue to' : 'View'
    return { n: target, label: `${verb} ${label}` }
  })()

  function renderPanel() {
    switch (shown) {
      case 1:
        return (
          <SignalCapturePanel
            onChanged={() => { setReportVersion((v) => v + 1); refreshEvent() }}
            event={event}
            signals={signals}
            canAct={can(1) || can(2)}
            canAddVoice={(can(1) || can(2)) && !(isCha && inv?.locked) && ['New', 'Verified'].includes(status)}
            next={nextFromCapture}
            onNext={() => selectStep(nextFromCapture.n)}
          />
        )
      case 2:
        return (
          <VerificationStep
            key={`${event.id}-v-${reportVersion}`}
            event={event}
            inv={inv}
            signals={signals}
            onInv={setInv}
            onError={(m) => showToast(m, true)}
            onSaved={(confirmed) => {
              refreshEvent()
              if (confirmed) {
                if (isCha) {
                  setDone({ title: 'Verified and sent to the officer', notice: `${event.id} verified.`,
                    body: `${event.id} · ${event.title}. The surveillance officer has been told and chooses the disease next.` })
                } else {
                  showToast('Verification confirmed. Choose the disease next.')
                  selectStep(3)
                }
              }
            }}
            onDiscard={can(2) ? (reason) => runAction('discard', reason) : null}
            discardBusy={busy}
            next={!isCha && can(3) ? (stepInfo?.states?.[2] === 'current' ? 'Next: AI triage' : 'View AI triage') : null}
            onNext={() => selectStep(3)}
          />
        )
      case 3: {
        const officerQuestions = (inv.questions || []).some((q) => q.stage !== 'CHA')
        const triage = fieldReports.length > 0 ? (
          <TriagePanel
            key={`${event.id}-${reportVersion}`}
            event={event}
            canAct={can(3)}
            busy={busy}
            onError={(m) => showToast(m, true)}
            onNext={selectStep}
            onDiscard={(reason) => runAction('discard', reason)}
            onSplit={async (sp) => {
              try {
                const res = await splitReport(event.id, sp.signal, `The reports point to different diseases: ${sp.ref} (${sp.disease}) is followed up on its own, after this one.`)
                showToast(`${sp.ref} moved to ${res.newEvent}. Come back to it after this one.`, false, 8000)
                setReportVersion((v) => v + 1)
                refreshEvent()
              } catch (err) { showToast(err.message || 'Could not split the report', true) }
            }}
            onConfirmed={(r) => {
              showToast(r.pathway === 'Referral' ? `${r.diseaseName} confirmed. Refer the person next.` : `${r.diseaseName} confirmed. Answer its questions next.`)
              refreshEvent()
            }}
            onReferred={() => { showToast('Referral sent. The case is closed; the CHP chooses the nearest facility and updates the referral.'); refreshEvent() }}
            renderPart={officerQuestions ? (part, onNextTab) => questionsPanel(part, onNextTab) : null}
          />
        ) : (
          <div className={card}>
            <PanelHeader title="AI analysis & risk assessment" sub="A quick check of how urgent this looks" />
            <RiskAssessment risk={event.risk} disease={
              <DiseaseInsight eventId={event.id} diseaseName={event.disease === 'unclassified-illness' ? '' : event.diseaseName} eventReason={event.disease === 'unclassified-illness' ? '' : event.reason} onOpenCapture={() => selectStep(1)} />
            } />
          </div>
        )
        function questionsPanel(part, onNextTab) {
          return (
              <VerificationPanel
                part={part}
                onNextTab={onNextTab}
                event={event}
                inv={inv}
                editable={can(3) && ['New', 'Verified'].includes(status)}
                busy={busy}
                busyKey={busyKey}
                signals={signals}
                canVerify={canVerify}
                canAct={can(3)}
                canSplit={canSplit}
                onCheck={checkSignal}
                onSplit={setSplitTarget}
                onAnswer={answer}
                onProceed={() => runAction('investigate')}
                onDiscard={(reason) => runAction('discard', reason)}
                onDecide={openDecision}
              />
          )
        }
        return (
          <div className="flex flex-col gap-6">
            {triage}
            {/* events with no field report (CBS, Epi Trends): the questions stay on their own card below */}
            {fieldReports.length === 0 && officerQuestions && event.pathway !== 'Referral' && questionsPanel()}
          </div>
        )
      }
      case 4:
        return (
          <InvestigationPanel
            key={inv.findings}
            event={event}
            inv={inv}
            editable={can(4) && (status === 'Investigating' || (status === 'Escalated' && !!inv.isMoh))}
            busy={busy}
            busyKey={busyKey}
            canManageProtocols={canManageProtocols}
            onSetOutcome={setOutcome}
            onSaveFindings={saveFindingsText}
            onUpload={uploadEvidence}
            onText={addTextEvidence}
            onRemove={removeEvidenceItem}
            onGoDecision={() => selectStep(5)}
            onGoResponse={can(6) ? () => selectStep(6) : null}
            onError={(m) => showToast(m, true)}
          />
        )
      case 5:
        return (
          <DecisionPanel
            event={event}
            inv={inv}
            editable={can(5)}
            busy={busy}
            choice={choice}
            onChoose={setChoice}
            onSubmit={runAction}
            onGoResponse={can(6) ? () => selectStep(6) : null}
          />
        )
      case 6:
        if (event.pathway === 'Referral') {
          return <ReferralPanel event={event} canAct={can(6)} onToast={showToast} onClosed={() => backToQueue(`${event.id} closed.`)} />
        }
        return (
          <ResponsePanel
            event={event}
            inv={inv}
            editable={can(6)}
            busy={busy}
            busyKey={busyKey}
            onSetOutcome={setOutcome}
            onAction={runAction}
            onDecide={openDecision}
          />
        )
      default:
        return null
    }
  }

  return (
    <AppShell>
      <Link
        to={backTo}
        className={`inline-flex items-center gap-1.5 border border-gray-200 rounded-lg px-4 py-2.5 text-sm font-medium text-gray-500 hover:bg-gray-50 hover:text-gray-900 transition-colors mb-6 ${FOCUS}`}
      >
        <ArrowLeft className="w-4 h-4" aria-hidden="true" /> Review Queue
      </Link>

      {loading ? (
        <Skeleton />
      ) : forbidden ? (
        <div className="bg-white rounded-2xl border border-gray-100 p-10 text-center">
          <ShieldAlert className="w-8 h-8 text-gray-300 mx-auto mb-3" aria-hidden="true" />
          <p className="text-sm text-gray-500">You don't have access to this event.</p>
        </div>
      ) : error ? (
        <div className="bg-white rounded-2xl border border-gray-100 py-24 text-center space-y-3">
          <p className="text-sm text-red-700">{error}</p>
          <button onClick={load} className={`bg-red-600 text-white rounded-lg px-5 py-2 text-sm font-medium hover:bg-red-700 ${FOCUS}`}>
            Retry
          </button>
        </div>
      ) : done ? (
        <DoneScreen done={done} onBack={() => backToQueue(done.notice)} />
      ) : event && inv && event.mergedInto ? (
        <MergedEventView event={event} />
      ) : event && inv && (
        <div className="flex flex-col gap-6">
          <EventHeader event={event} isCha={isCha} ctx={contextSummary} canAct={canAct} onMerge={setMergeTarget}>
            {allowed.length > 0
              ? <Tracker bare event={event} states={stepInfo.states} openStep={shown} onSelect={selectStep} steps={STEPS.filter((st) => can(st.n))} verifiedBy={inv?.verified?.by} />
              : <p className="text-sm text-gray-900">Your role cannot see the steps of this event. Ask your administrator if you need them.</p>}
          </EventHeader>

          <EventTasksProvider eventId={event.id} eventStatus={event.status} onChanged={refreshEvent} onToast={showToast}>
            {event.escalation && <EscalationNotice esc={event.escalation} isMoh={!!inv.isMoh} />}
            {event.discard && (
              <div className="rounded-xl border border-gray-200 bg-gray-50 px-4 py-3 text-sm text-gray-900" role="note">
                <b>Signal discarded.</b> {event.discard.reason ? <>Reason: {event.discard.reason}. </> : 'No reason was recorded. '}
                By {event.discard.by || 'unknown'}{event.discard.on ? <> on {fmtDateTime(event.discard.on)}</> : null}.
              </div>
            )}

            <DecisionNotice notice={notice} onClose={() => setNotice(null)} />

            <div ref={panelRef} className="scroll-mt-4">{renderPanel()}</div>

            {showTasks && <div className="mt-6"><EventTasksPanel /></div>}
          </EventTasksProvider>

        </div>
      )}

      {splitTarget && (
        <SplitDialog signal={splitTarget} saving={splitting} onConfirm={confirmSplit} onClose={() => setSplitTarget(null)} />
      )}

      {mergeTarget && (
        <MergeDialog eventId={event.id} relatedId={mergeTarget.id} saving={merging} onConfirm={confirmMerge} onClose={() => setMergeTarget(null)} />
      )}

      {toast.show && (
        <div
          role={toast.error ? 'alert' : 'status'}
          className={`fixed bottom-6 right-6 z-[70] max-w-sm flex items-start gap-3 rounded-xl border border-l-4 bg-white px-4 py-3 text-sm text-gray-800 shadow-lg ${toast.error ? 'border-red-200 border-l-red-600' : 'border-gray-200 border-l-green-600'}`}
        >
          {toast.error
            ? <AlertTriangle className="w-4 h-4 mt-0.5 shrink-0 text-red-600" aria-hidden="true" />
            : <CheckCircle2 className="w-4 h-4 mt-0.5 shrink-0 text-green-600" aria-hidden="true" />}
          <span className="flex-1">{toast.message}</span>
          <button type="button" onClick={() => setToast((t) => ({ ...t, show: false }))} aria-label="Close" className={`shrink-0 rounded text-gray-400 hover:text-gray-700 ${FOCUS}`}>
            <X className="w-4 h-4" aria-hidden="true" />
          </button>
        </div>
      )}
    </AppShell>
  )
}