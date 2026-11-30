import { useEffect, useState } from 'react'
import { Bell } from 'lucide-react'
import { getMyNotificationPrefs, setMyNotificationPref } from '../../api/frappe'

// Account menu > Notifications (KRCS 30 Nov 2026): real, saved choices, in the original layout (one row per kind,
// switches on the right). Only the kinds this user's role gets are listed; email and phone are switched per kind.
function Toggle({ enabled, label, disabled, onClick }) {
  return (
    <button type="button" role="switch" aria-checked={enabled} aria-label={label} disabled={disabled} onClick={onClick}
      className={['relative shrink-0 inline-flex h-7 w-12 items-center rounded-full transition-colors duration-200 disabled:opacity-50 focus:outline-none focus-visible:ring-2 focus-visible:ring-offset-1 focus-visible:ring-gray-400',
        enabled ? 'bg-red-600' : 'bg-gray-200'].join(' ')}>
      <span className={['inline-block h-5 w-5 transform rounded-full bg-white shadow-sm transition-transform duration-200', enabled ? 'translate-x-6' : 'translate-x-1'].join(' ')} />
    </button>
  )
}

export default function NotificationPrefs() {
  const [rows, setRows] = useState(null)
  const [busy, setBusy] = useState('')
  const [msg, setMsg] = useState('')
  useEffect(() => { getMyNotificationPrefs().then(setRows).catch((e) => setMsg(e.message || 'Could not load')) }, [])

  async function change(kind, channel, on) {
    setBusy(`${kind}:${channel}`); setMsg('')
    try { setRows(await setMyNotificationPref(kind, channel, on)) } catch (e) { setMsg(e.message || 'Could not save') } finally { setBusy('') }
  }
  // one switch with its label above it; nothing when this kind never comes that way
  const channel = (r, key, name) => {
    const v = r[key]
    if (v == null || v === 'always') return null
    return (
      <div className="flex flex-col items-center gap-1">
        <span className="text-xs text-gray-500">{name}</span>
        <Toggle enabled={v} label={`${r.label} by ${name.toLowerCase()}`} disabled={busy === `${r.key}:${key}`} onClick={() => change(r.key, key, !v)} />
      </div>
    )
  }

  return (
    <div className="bg-white rounded-2xl border border-gray-100 p-6">
      <div className="flex items-center gap-3 mb-2">
        <Bell className="w-7 h-7 text-gray-900" />
        <h3 className="text-lg font-semibold text-gray-900">Notification Preferences</h3>
      </div>
      {!rows ? <p className="py-5 text-sm text-gray-500">{msg || 'Loading…'}</p> : (
        <div className="divide-y divide-gray-100">
          {rows.map((r) => (
            <div key={r.key} className="flex items-center justify-between gap-6 py-5">
              <div>
                <p className="text-sm font-medium text-gray-900">{r.label}</p>
                <p className="text-sm text-gray-500 mt-0.5">{r.about}</p>
              </div>
              <div className="flex shrink-0 items-center gap-5">
                {channel(r, 'email', 'Email')}
                {channel(r, 'push', 'Phone')}
              </div>
            </div>
          ))}
        </div>
      )}
      {msg && rows && <p className="mt-3 text-sm text-red-700" role="alert">{msg}</p>}
    </div>
  )
}
