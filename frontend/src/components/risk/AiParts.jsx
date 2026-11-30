import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { getAiParts } from '../../api/frappe'

// Settings > AI Risk Engine: the AI parts and whether each is in use (KRCS 30 Nov 2026), in place of the
// "AI Capabilities" toggles that were never saved. Read only: connecting a part is done on the server.
const TH = 'border border-gray-200 bg-gray-50 px-3 py-2 text-left text-sm font-bold text-gray-900'
const TD = 'border border-gray-200 px-3 py-2.5 align-top text-sm text-gray-900'

const when = (d) => (d ? new Date(d.replace(' ', 'T')).toLocaleString('en-GB', { day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' }) : '—')

export default function AiParts() {
  const [rows, setRows] = useState(null)
  const [msg, setMsg] = useState('')
  useEffect(() => { getAiParts().then(setRows).catch((e) => setMsg(e.message || 'Could not load')) }, [])

  return (
    <div className="rounded-2xl border border-gray-200 bg-white p-6">
      <h3 className="text-base font-bold text-gray-900">AI parts in use</h3>
      <p className="mt-1 text-sm text-gray-900">
        Which AI parts this system uses. How well each one does is on <Link to="/ai-performance" className="font-semibold text-red-700 hover:underline">AI Performance</Link>.
        A part that is not connected needs setting up on the server.
      </p>
      {!rows ? <p className="mt-4 text-sm text-gray-700">{msg || 'Loading…'}</p> : (
        <div className="mt-4 overflow-x-auto">
          <table className="w-full border-collapse border border-gray-200">
            <thead><tr><th className={TH}>AI part</th><th className={TH}>What it does</th><th className={`${TH} w-36`}>Status</th><th className={`${TH} w-44`}>Last used</th></tr></thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.part}>
                  <td className={`${TD} font-bold`}>{r.part}</td>
                  <td className={TD}>{r.what}</td>
                  <td className={TD}><span className={r.status === 'In use' ? 'font-semibold text-emerald-700' : ''}>{r.status === 'In use' ? '✓ ' : ''}{r.status}</span></td>
                  <td className={`${TD} tabular-nums`}>{r.status === 'In use' ? when(r.last) : '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}
