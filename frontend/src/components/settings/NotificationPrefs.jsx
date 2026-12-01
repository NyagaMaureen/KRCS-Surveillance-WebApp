import { Fragment, useEffect, useState } from 'react'
import { Bell } from 'lucide-react'
import { getMyNotificationPrefs, setMyNotificationPref } from '../../api/frappe'

// Account menu > Notifications (KRCS 1 Dec 2026): real, saved choices. Grouped, with the Email and Phone headings
// once at the top and small switches lined up in two columns. Only the kinds this user's role gets are listed.
const GROUPS = [
  ['About signals', ['signals', 'escalations']],
  ['My work', ['tasks', 'my_reports']],
  ['Other', ['kb', 'feedback', 'system']],
]

function Toggle({ enabled, label, disabled, onClick }) {
  return (
    <button type="button" role="switch" aria-checked={enabled} aria-label={label} disabled={disabled} onClick={onClick}
      className={['relative shrink-0 inline-flex h-5 w-9 items-center rounded-full transition-colors duration-200 disabled:opacity-50 focus:outline-none focus-visible:ring-2 focus-visible:ring-offset-1 focus-visible:ring-gray-400',
        enabled ? 'bg-red-600' : 'bg-gray-300'].join(' ')}>
      <span className={['inline-block h-3.5 w-3.5 transform rounded-full bg-white shadow-sm transition-transform duration-200', enabled ? 'translate-x-[18px]' : 'translate-x-[3px]'].join(' ')} />
    </button>
  )
}

export default function NotificationPrefs() {
  const [rows, setRows] = useState(null)
  const [hasApp, setHasApp] = useState(false)   // Phone column only for people with the KRCS app on a phone
  const show = (d) => { setRows(d?.rows || []); setHasApp(!!d?.hasApp) }
  const [busy, setBusy] = useState('')
  const [msg, setMsg] = useState('')
  useEffect(() => { getMyNotificationPrefs().then(show).catch((e) => setMsg(e.message || 'Could not load')) }, [])

  async function change(kind, channel, on) {
    setBusy(`${kind}:${channel}`); setMsg('')
    try { show(await setMyNotificationPref(kind, channel, on)) } catch (e) { setMsg(e.message || 'Could not save') } finally { setBusy('') }
  }
  // a switch, "Always" when it cannot be turned off, and in words when this kind never comes that way (KRCS 1 Dec 2026:
  // a dash read as "you do not get this")
  const cell = (r, key, name) => {
    const v = r[key]
    if (v === 'always') return <span className="text-sm text-gray-700">Always</span>
    if (v == null) return <span className="whitespace-nowrap text-xs text-gray-700">{key === 'email' && !hasApp ? 'Bell only' : `Not by ${name.toLowerCase()}`}</span>
    return <Toggle enabled={v} label={`${r.label} by ${name.toLowerCase()}`} disabled={busy === `${r.key}:${key}`} onClick={() => change(r.key, key, !v)} />
  }
  const groups = rows ? GROUPS.map(([title, keys]) => [title, rows.filter((r) => keys.includes(r.key))]).filter(([, list]) => list.length) : []

  return (
    <div className="bg-white rounded-2xl border border-gray-100 p-6">
      <div className="flex items-center gap-3">
        <Bell className="w-7 h-7 text-gray-900" />
        <h3 className="text-lg font-semibold text-gray-900">Notification Preferences</h3>
      </div>
      <p className="mt-1 text-sm text-gray-700">
        {hasApp ? 'Everything always shows in the bell. Choose what also comes by email or to the KRCS app.'
          : 'Everything always shows in the bell. Choose what also comes by email. Sign in to the KRCS app on your phone to get them there too.'}
      </p>
      {!rows ? <p className="py-5 text-sm text-gray-500">{msg || 'Loading…'}</p> : (
        <table className="mt-5 w-full border-collapse">
          <thead>
            <tr className="border-b border-gray-200">
              <th className="px-4 py-2 text-left text-sm font-semibold text-gray-900"><span className="sr-only">Notification</span></th>
              <th className="w-24 py-2 text-center text-sm font-semibold text-gray-900">Email</th>
              {hasApp && <th className="w-24 py-2 text-center text-sm font-semibold text-gray-900">Phone</th>}
            </tr>
          </thead>
          <tbody>
            {groups.map(([title, list]) => (
              <Fragment key={title}>
                <tr><th colSpan={hasApp ? 3 : 2} scope="rowgroup" className="bg-gray-50 px-4 py-2 text-left text-xs font-bold uppercase tracking-wide text-gray-700">{title}</th></tr>
                {list.map((r) => (
                  <tr key={r.key} className="border-b border-gray-100 last:border-0">
                    <td className="px-4 py-3">
                      <p className="text-sm font-medium text-gray-900">{r.label}</p>
                      <p className="mt-0.5 text-xs text-gray-500">{r.about}</p>
                    </td>
                    <td className="py-3 text-center align-middle"><div className="flex justify-center">{cell(r, 'email', 'Email')}</div></td>
                    {hasApp && <td className="py-3 text-center align-middle"><div className="flex justify-center">{cell(r, 'push', 'Phone')}</div></td>}
                  </tr>
                ))}
              </Fragment>
            ))}
          </tbody>
        </table>
      )}
      {msg && rows && <p className="mt-3 text-sm text-red-700" role="alert">{msg}</p>}
    </div>
  )
}
