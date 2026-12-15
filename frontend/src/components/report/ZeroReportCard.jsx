import { useEffect, useState } from 'react'
import { CheckCircle2, Loader2 } from 'lucide-react'
import { getZeroReportStatus, submitZeroReport } from '../../api/frappe'

// CHPs and CHVs: "No cases this week" (KRCS 14 Dec 2026). Hidden for anyone else.
export default function ZeroReportCard() {
  const [s, setS] = useState(null)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  useEffect(() => { getZeroReportStatus().then(setS).catch(() => setS(null)) }, [])
  if (!s) return null
  async function send() {
    setBusy(true); setErr('')
    try { setS(await submitZeroReport('Web')) } catch (e) { setErr(e.message || 'Could not send. Try again.') } finally { setBusy(false) }
  }
  return (
    <div className="mb-6 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-gray-200 bg-white px-4 py-3 text-sm text-gray-900">
      {s.reported ? (
        <p className="flex items-center gap-2 font-semibold"><CheckCircle2 className="h-4 w-4 text-emerald-600" aria-hidden="true" />
          {s.by === 'zero' ? 'Zero report sent for this week.' : 'You have already reported this week.'}</p>
      ) : (
        <>
          <p>Saw nothing to report this week? Let us know so we can tell you apart from a silent reporter.</p>
          <button type="button" onClick={send} disabled={busy} className="rounded-lg bg-brand-navy px-3 py-2 text-xs font-semibold text-white disabled:opacity-50">
            {busy ? <Loader2 className="h-4 w-4 animate-spin" aria-label="Sending" /> : 'No cases this week'}
          </button>
        </>
      )}
      {err && <p role="alert" className="w-full text-xs text-red-700">{err}</p>}
    </div>
  )
}
