import { useEffect, useMemo, useRef, useState } from 'react'
import { Check, Lock, Search, X } from 'lucide-react'
import { getRoleCapabilities, setRoleCapability } from '../../api/frappe'

// Roles & Permissions as a table: one permission group at a time, a row per role, a column per permission.
// Ticking a box saves straight away. System roles (full access) are shown ticked and locked.
// KRCS 1 Dec 2026: a clearer search box above the permission groups.
const FOCUS = 'focus:outline-none focus-visible:ring-2 focus-visible:ring-offset-1 focus-visible:ring-gray-400'

// short column heading: "Settings: Notifications" -> "Notifications"
const shortName = (name) => String(name || '').replace(/^[^:]{2,20}:\s*/, '')

// roles grouped by level, field to national, so similar roles sit together; anything else goes under Other
const LEVELS = [
  ['Field', ['CHP', 'CHV', 'CHA', 'Community Health Assistant', 'Facility Health Worker']],
  ['Facility', ['HIS Officer']],
  ['Sub-county and county', ['KRCS Surveillance Officer', 'SCDSC', 'County MOH / PHEOC']],
  ['National', ['Public Health HQ', 'MOH DDSR (National)']],
  ['System', ['Data & AI Administrator', 'System Administrator']],
]

// the permission groups under the same headings as the sidebar (KRCS 1 Dec 2026); anything new goes under Other
const SECTIONS = [
  ['Overview', ['Dashboard']],
  ['Surveillance and response', ['Signals Captured', 'Review Queue', 'Event Steps & Tasks']],
  ['Data and insights', ['KRCS Data Assistant', 'Data Explorer', 'Monitoring Reports', 'Data Quality']],
  ['Data management', ['Response Protocols', 'MOH 505 Facility Reports', 'Context Data']],
  ['System settings', ['AI Risk Engine', 'AI Performance', 'AI Knowledge Base', 'AI Assistant Query Log', 'Alert Thresholds',
    'Reporting Channels', 'Data and Database', 'Notifications and System', 'Feedback Received', 'Help Center Content']],
  ['Security', ['Users and Roles', 'Audit Log', 'Security Settings', 'Workspaces']],
]

export default function RolesPermissions({ roles = [], users = [], initialRole = '', onRoleChange }) {
  const [caps, setCaps] = useState([])               // every permission (key, name, category, description)
  const [enabled, setEnabled] = useState({})         // role -> { key: true }
  const [locked, setLocked] = useState({})           // role -> true for system roles
  const [loading, setLoading] = useState(true)
  const [group, setGroup] = useState('')
  const [query, setQuery] = useState('')            // find a permission across every group
  const [hoverCol, setHoverCol] = useState(null)
  const [busy, setBusy] = useState({})               // "role|key" being saved
  const [toast, setToast] = useState({ show: false, message: '', error: false })
  const toastTimer = useRef(null)

  function showToast(message, error = false) {
    setToast({ show: true, message, error })
    clearTimeout(toastTimer.current)
    toastTimer.current = setTimeout(() => setToast((t) => ({ ...t, show: false })), 2000)
  }

  // load every role's permissions once (one request per role)
  useEffect(() => {
    if (!roles.length) return undefined
    let live = true
    setLoading(true)
    Promise.all(roles.map((r) => getRoleCapabilities(r.role).then((res) => [r.role, res]).catch(() => [r.role, null])))
      .then((rows) => {
        if (!live) return
        const first = rows.find(([, res]) => res?.capabilities?.length)
        setCaps(first ? first[1].capabilities.map(({ key, name, category, description }) => ({ key, name, category, description })) : [])
        setEnabled(Object.fromEntries(rows.map(([role, res]) => [role, Object.fromEntries((res?.capabilities || []).filter((c) => c.enabled).map((c) => [c.key, true]))])))
        setLocked(Object.fromEntries(rows.map(([role, res]) => [role, !!res?.locked])))
      })
      .finally(() => live && setLoading(false))
    return () => { live = false }
  }, [roles])

  const groups = useMemo(() => {
    const m = new Map()
    caps.forEach((c) => { if (!m.has(c.category)) m.set(c.category, []); m.get(c.category).push(c) })
    return [...m.entries()].map(([name, list]) => ({ name, caps: list }))   // the server sends them in the menu's order
  }, [caps])
  const sections = useMemo(() => {
    const placed = new Set()
    const out = SECTIONS.map(([label, names]) => {
      const gs = names.map((n) => groups.find((g) => g.name === n)).filter(Boolean)
      gs.forEach((g) => placed.add(g.name))
      return { label, groups: gs }
    })
    out.push({ label: 'Other', groups: groups.filter((g) => !placed.has(g.name)) })
    return out.filter((x) => x.groups.length)
  }, [groups])
  const q = query.trim().toLowerCase()
  const current = q
    ? { name: 'Search results', caps: caps.filter((c) => `${c.name} ${c.description || ''} ${c.category}`.toLowerCase().includes(q)) }
    : groups.find((g) => g.name === group) || groups[0]

  const levels = useMemo(() => {
    const placed = new Set()
    const out = LEVELS.map(([label, names]) => {
      const rs = names.map((n) => roles.find((r) => r.role === n)).filter(Boolean)
      rs.forEach((r) => placed.add(r.role))
      return { label, roles: rs }
    })
    out.push({ label: 'Other', roles: roles.filter((r) => !placed.has(r.role)) })
    return out.filter((l) => l.roles.length)
  }, [roles])

  const userCounts = useMemo(() => {
    const n = {}
    users.forEach((u) => { if (u.primary_role) n[u.primary_role] = (n[u.primary_role] || 0) + 1 })
    return n
  }, [users])

  async function toggle(role, cap) {
    const id = `${role}|${cap.key}`
    const next = !enabled[role]?.[cap.key]
    setEnabled((e) => ({ ...e, [role]: { ...e[role], [cap.key]: next } }))
    setBusy((b) => ({ ...b, [id]: true }))
    try {
      const res = await setRoleCapability(role, cap.key, next ? 1 : 0)
      if (res?.capabilities) {   // the server may switch on related permissions too
        setEnabled((e) => ({ ...e, [role]: Object.fromEntries(res.capabilities.filter((c) => c.enabled).map((c) => [c.key, true])) }))
      }
      showToast(`${role}: ${shortName(cap.name)} ${next ? 'on' : 'off'}`)
    } catch (err) {
      setEnabled((e) => ({ ...e, [role]: { ...e[role], [cap.key]: !next } }))
      showToast(err.message || 'Could not save', true)
    } finally {
      setBusy((b) => { const c = { ...b }; delete c[id]; return c })
    }
  }

  // tick or untick every permission of the open group for one role
  async function toggleRow(role) {
    const all = current.caps.every((c) => enabled[role]?.[c.key])
    for (const c of current.caps) {
      if (!!enabled[role]?.[c.key] === all) await toggle(role, c)   // eslint-disable-line no-await-in-loop
    }
  }

  return (
    <div className="rounded-xl border border-gray-200 bg-white">
      {/* find a permission, or pick a group */}
      <div className="border-b border-gray-200 p-4">
        <label className="block">
          <span className="mb-1.5 block text-sm font-bold text-gray-900">Find a permission</span>
          <span className="relative block">
            <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-gray-500" aria-hidden="true" />
            <input value={query} onChange={(e) => setQuery(e.target.value)} type="text" role="searchbox" placeholder="For example: export, map, verify"
              className={`h-10 w-full rounded-lg border border-gray-300 bg-white pl-9 pr-9 text-sm text-gray-900 ${FOCUS}`} />
            {query && (
              <button type="button" onClick={() => setQuery('')} aria-label="Clear search" className={`absolute right-2 top-1/2 -translate-y-1/2 rounded p-1 text-gray-500 hover:text-gray-900 ${FOCUS}`}>
                <X className="h-4 w-4" aria-hidden="true" />
              </button>
            )}
          </span>
        </label>
      </div>
      {q && !loading && <p className="border-b border-gray-200 px-4 py-2 text-sm text-gray-900">{current.caps.length} permission{current.caps.length === 1 ? '' : 's'} found for “{query.trim()}”</p>}

      <div className="flex flex-col lg:flex-row">
      {/* the groups down the left, under the sidebar's headings */}
      {/* phones and tablets: the same groups in a drop-down, so the table is not pushed far down */}
      <div className="border-b border-gray-200 p-4 lg:hidden">
        <select aria-label="Permission group" value={q ? '' : current?.name || ''} onChange={(e) => { setGroup(e.target.value); setQuery('') }}
          className={`h-10 w-full rounded-lg border border-gray-300 bg-white px-3 text-sm text-gray-900 ${FOCUS}`}>
          {q && <option value="">Search results</option>}
          {sections.map((sec) => (
            <optgroup key={sec.label} label={sec.label}>
              {sec.groups.map((g) => <option key={g.name} value={g.name}>{g.name}</option>)}
            </optgroup>
          ))}
        </select>
      </div>
      <nav aria-label="Permission groups" className="hidden shrink-0 py-3 lg:sticky lg:top-0 lg:block lg:max-h-[calc(100vh-8rem)] lg:w-64 lg:self-start lg:overflow-y-auto lg:border-r lg:border-gray-200">
        {sections.map((sec) => (
          <div key={sec.label} className="mb-2">
            <p className="px-4 pb-1 pt-2 text-[11px] font-bold uppercase tracking-wide text-gray-500">{sec.label}</p>
            {sec.groups.map((g) => {
              const on = !q && current && g.name === current.name
              return (
                <button key={g.name} type="button" onClick={() => { setGroup(g.name); setQuery('') }} aria-current={on ? 'true' : undefined}
                  className={['block w-full border-l-4 px-4 py-1.5 text-left text-sm', on ? 'border-red-600 bg-red-50 font-semibold text-red-700' : 'border-transparent text-gray-900 hover:bg-gray-50', FOCUS].join(' ')}>
                  {g.name}
                </button>
              )
            })}
          </div>
        ))}
      </nav>
      <div className="min-w-0 flex-1">
      {loading ? (
        <p className="p-10 text-center text-sm text-gray-500">Loading permissions…</p>
      ) : !current || !current.caps.length ? (
        <p className="p-10 text-center text-sm text-gray-500">{q ? 'No permission matches your search.' : 'No permissions found.'}</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full border-collapse text-sm" onMouseLeave={() => setHoverCol(null)}>
            <thead className="sticky top-0 z-20 bg-white">
              <tr className="border-b-2 border-red-600">
                <th scope="col" className="sticky left-0 z-10 min-w-[200px] bg-white px-4 py-3 text-left text-sm font-bold text-gray-900">{current.name}</th>
                {current.caps.map((c) => (
                  <th key={c.key} scope="col" title={c.description} onMouseEnter={() => setHoverCol(c.key)}
                    className={['w-28 min-w-[7rem] px-2 py-3 text-center align-bottom text-xs font-bold leading-tight text-gray-900', hoverCol === c.key ? 'bg-red-50' : ''].join(' ')}>
                    {q && <span className="mb-0.5 block font-normal text-gray-500">{c.category}</span>}
                    {shortName(c.name)}
                  </th>
                ))}
                {!q && <th scope="col" className="w-24 whitespace-nowrap px-3 py-3 text-center align-bottom text-xs font-bold text-gray-900">Whole group</th>}
              </tr>
            </thead>
            {levels.map((lvl) => (
            <tbody key={lvl.label}>
              <tr className="bg-gray-50">
                <th scope="colgroup" colSpan={current.caps.length + 2} className="sticky left-0 px-4 py-1.5 text-left text-[11px] font-bold uppercase tracking-wide text-red-700">{lvl.label}</th>
              </tr>
              {lvl.roles.map((r) => {
                const isLocked = !!locked[r.role]
                const selected = initialRole && (initialRole === r.role || initialRole === r.name)
                return (
                  <tr key={r.name} className={['border-b border-gray-200 hover:bg-red-50/40', selected ? 'bg-red-50/40' : ''].join(' ')}>
                    <th scope="row" className="sticky left-0 z-10 bg-white px-4 py-3 text-left font-normal">
                      <button type="button" onClick={() => onRoleChange?.(r.role)} className={`rounded text-left ${FOCUS}`}>
                        <span className="block text-sm font-medium text-gray-900">{r.role}</span>
                        <span className="flex items-center gap-1 text-xs text-gray-500">
                          {userCounts[r.role] || 0} user{userCounts[r.role] === 1 ? '' : 's'}
                          {isLocked && <><span aria-hidden="true">·</span><Lock className="h-3 w-3" aria-hidden="true" /> full access</>}
                        </span>
                      </button>
                    </th>
                    {current.caps.map((c) => {
                      const on = isLocked || !!enabled[r.role]?.[c.key]
                      return (
                        <td key={c.key} onMouseEnter={() => setHoverCol(c.key)} className={['px-2 py-3 text-center', hoverCol === c.key ? 'bg-red-50/60' : ''].join(' ')}>
                          <input type="checkbox" checked={on} disabled={isLocked || !!busy[`${r.role}|${c.key}`]} onChange={() => toggle(r.role, c)}
                            aria-label={`${r.role}: ${c.name}`} title={c.description}
                            className={`h-4 w-4 cursor-pointer accent-red-600 disabled:cursor-not-allowed ${FOCUS}`} />
                        </td>
                      )
                    })}
                    {!q && (
                      <td className="px-2 py-3 text-center">
                        {!isLocked && (
                          <button type="button" onClick={() => toggleRow(r.role)} className={`whitespace-nowrap rounded text-xs font-semibold text-gray-700 underline underline-offset-2 hover:text-gray-900 ${FOCUS}`}>
                            {current.caps.every((c) => enabled[r.role]?.[c.key]) ? 'Clear all' : 'Tick all'}
                          </button>
                        )}
                      </td>
                    )}
                  </tr>
                )
              })}
            </tbody>
            ))}
          </table>
        </div>
      )}

      </div>
      </div>

      {toast.show && (
        <div className="fixed bottom-6 right-6 z-50 flex items-center gap-2 rounded-lg bg-gray-900 px-4 py-2.5 text-sm text-white shadow-lg">
          {!toast.error && <Check className="h-4 w-4 text-green-400" aria-hidden="true" />}
          <span>{toast.message}</span>
        </div>
      )}
    </div>
  )
}
