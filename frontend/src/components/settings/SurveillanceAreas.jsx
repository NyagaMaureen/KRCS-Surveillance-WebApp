import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { MapPin, Plus } from 'lucide-react'
import { getAreas, addRegion, addSubCounty, updateSubCounty, setAreaActive, findLocation } from '../../api/frappe'

// Settings > Alert Thresholds: the regions and sub-counties under surveillance (KRCS 30 Nov 2026), saved for real in
// place of the toggles that were never saved. An active sub-county appears in the app, WhatsApp, the report form, Data
// Explorer and Context Data. Turning one off stops new reports from it; its past data stays.
const TH = 'border border-gray-200 bg-gray-50 px-3 py-2 text-left text-sm font-bold text-gray-900'
const TD = 'border border-gray-200 px-3 py-2.5 align-middle text-sm text-gray-900'
const INPUT = 'rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm text-gray-900 focus:outline-none focus:ring-2 focus:ring-red-200'
const BTN = 'rounded-lg px-4 py-2 text-sm font-semibold disabled:opacity-50'
const RED = `${BTN} bg-red-600 text-white hover:bg-red-700`
const PLAIN = `${BTN} border border-gray-300 text-gray-900 hover:bg-gray-50`
const LINK = 'text-sm font-semibold text-red-700 hover:underline'
const LABEL = 'mb-1.5 block text-sm font-bold text-gray-900'
const PANEL = 'rounded-xl border border-gray-300 bg-gray-50 p-5'

function Switch({ on, label, disabled, onClick }) {
  return (
    <button type="button" role="switch" aria-checked={on} aria-label={label} disabled={disabled} onClick={onClick}
      className={`relative inline-flex h-6 w-11 shrink-0 items-center rounded-full transition-colors disabled:cursor-not-allowed disabled:opacity-50 focus:outline-none focus-visible:ring-2 focus-visible:ring-offset-1 focus-visible:ring-gray-400 ${on ? 'bg-red-600' : 'bg-gray-300'}`}>
      <span className={`inline-block h-4 w-4 transform rounded-full bg-white shadow-sm transition-transform ${on ? 'translate-x-6' : 'translate-x-1'}`} />
    </button>
  )
}

// one box: paste the two numbers straight from Google Maps, e.g. "3.720, 34.860" (KRCS 30 Nov 2026)
const parseLoc = (text) => {
  const n = String(text || '').match(/-?\d+(?:\.\d+)?/g)
  return n && n.length === 2 ? { lat: n[0], lng: n[1] } : null
}
const LOC_HELP = 'Paste the two numbers from Google Maps, for example 3.720, 34.860'

// reports are matched to a sub-county by its name, so it must be spelled the way CBS and MOH 505 spell it
function SpellingNote({ places, county, name }) {
  if (!county.trim() || !places.length) return null
  const typed = name.trim().toLowerCase()
  const match = typed && places.some((p) => p.name.toLowerCase() === typed)
  return (
    <p className="mt-2 text-sm text-gray-900">
      {typed && !match && <><b>No reports have come from “{name.trim()}” yet.</b> Reports are matched by name, so spell it the way CBS does. </>}
      {match && <><b>✓ Reports already come from {name.trim()}.</b> They will show once it is added. </>}
      <span className="text-gray-700">Places in {county.trim()} that reports have come from: {places.map((p) => `${p.name} (${p.reports} ${p.reports === 1 ? 'report' : 'reports'})`).join(', ')}.</span>
    </p>
  )
}

const place = (s) => (s.lat != null && s.lng != null ? `${Number(s.lat).toFixed(3)}, ${Number(s.lng).toFixed(3)}` : null)

export default function SurveillanceAreas() {
  const [data, setData] = useState(null)
  const [msg, setMsg] = useState('')
  const [busy, setBusy] = useState(false)
  const [ask, setAsk] = useState(null)          // { subCounty | region, name } waiting for "Turn off"
  const [newRegion, setNewRegion] = useState(null)   // '' while typing
  const [adding, setAdding] = useState(null)    // { region, name, county, loc, found, finding }
  const [moving, setMoving] = useState(null)    // { id, loc }
  const pendingRegion = useRef('')              // name of a region just added: open its sub-county form
  useEffect(() => {
    if (!pendingRegion.current || !data) return
    const r = data.regions.find((x) => x.name.toLowerCase() === pendingRegion.current.toLowerCase())
    if (r) { pendingRegion.current = ''; setAdding({ region: r.id, name: '', county: '', loc: '' }) }
  }, [data])

  useEffect(() => { getAreas().then(setData).catch((e) => setMsg(e.message || 'Could not load the areas')) }, [])

  async function run(fn, done) {
    setBusy(true); setMsg('')
    try {
      const d = await fn()
      setData(d); if (done) done()
      // a sub-county added or turned on: CBS and Epi Trends are checked straight away in the background (KRCS 30 Nov 2026)
      setMsg(d?.catchUp ? 'Saved. Its recent CBS reports and Epi Trends alerts are being fetched now and show in a few minutes.' : 'Saved.')
    } catch (e) { setMsg(e.message || 'Could not save') } finally { setBusy(false) }
  }
  // the map location box must hold two numbers before saving
  function withLoc(text, save, done) {
    const loc = parseLoc(text)
    if (!loc) { setMsg(LOC_HELP); return }
    run(() => save(loc), done)
  }
  // look the place up on the map by its name, so nobody has to copy numbers (KRCS 30 Nov 2026)
  async function find(force = false) {
    const a = adding
    if (!a || !a.name.trim() || !a.county.trim() || (a.loc.trim() && !force)) return
    setAdding({ ...a, finding: true, found: '' }); setMsg('')
    try {
      const r = await findLocation(a.name, a.county)
      setAdding((x) => x && ({ ...x, finding: false,
        loc: r?.lat != null ? `${r.lat}, ${r.lng}` : x.loc,
        found: r?.lat != null ? `Found on the map: ${r.label}. Check it is the right place.` : (r?.error || `${a.name} was not found on the map. Paste the location from Google Maps instead.`) }))
    } catch (e) {
      setAdding((x) => x && ({ ...x, finding: false, found: e.message || 'Could not search the map.' }))
    }
  }
  const openAdd = (region) => { setAdding({ region, name: '', county: '', loc: '' }); setNewRegion(null); setMsg('') }
  // a new region goes straight on to adding its first sub-county
  function saveRegion() {
    const name = newRegion.trim()
    pendingRegion.current = name
    run(() => addRegion(name), () => setNewRegion(null))
  }
  const turn = (target, on) => (on
    ? run(() => setAreaActive({ ...target, active: true }))
    : setAsk(target))

  // places in this county that reports (CBS, MOH 505) have already come from, so the name is spelled the same way
  const reported = (county) => {
    const key = Object.keys(data?.reportedPlaces || {}).find((c) => c.toLowerCase() === String(county || '').trim().toLowerCase())
    return key ? data.reportedPlaces[key] : []
  }

  if (!data) return <div className="rounded-2xl border border-gray-200 bg-white p-6 text-sm text-gray-700">{msg || 'Loading…'}</div>
  const edit = data.canEdit

  return (
    <div className="rounded-2xl border border-gray-200 bg-white p-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <MapPin className="h-6 w-6 text-gray-900" aria-hidden="true" />
          <h3 className="text-lg font-semibold text-gray-900">Active surveillance regions</h3>
        </div>
        {edit && newRegion === null && (
          <button type="button" onClick={() => { setNewRegion(''); setAdding(null); setMsg('') }} className={`${RED} inline-flex items-center gap-1.5`}>
            <Plus className="h-4 w-4" aria-hidden="true" /> Add region
          </button>
        )}
      </div>
      <p className="mt-1 text-sm text-gray-900">
        The sub-counties that are on are under surveillance everywhere: their CBS, MOH 505 and field reports come into the
        Review Queue, Epi Trends, dashboards and reports, and they appear in the KRCS app, WhatsApp, the report form, Data
        Explorer and Context Data. Turning one off stops new reports from it. Its past signals and reports stay.
      </p>

      {edit && newRegion !== null && (
        <div className={`mt-4 ${PANEL}`}>
          <p className="text-base font-bold text-gray-900">New region</p>
          <label className="mt-3 block max-w-md">
            <span className={LABEL}>Region name</span>
            <input autoFocus placeholder="e.g. Machakos" className={`${INPUT} w-full`} value={newRegion} onChange={(e) => setNewRegion(e.target.value)}
              onKeyUp={(e) => { if (e.key === 'Enter' && newRegion.trim()) saveRegion() }} />
          </label>
          <p className="mt-1.5 text-xs text-gray-700">Next you add its sub-counties. Nothing comes in from a region until it has a sub-county that is on.</p>
          <div className="mt-4 flex justify-end gap-2 border-t border-gray-200 pt-4">
            <button type="button" disabled={busy} className={PLAIN} onClick={() => setNewRegion(null)}>Cancel</button>
            <button type="button" disabled={busy || !newRegion.trim()} className={RED} onClick={saveRegion}>Add region</button>
          </div>
        </div>
      )}

      {ask && (
        <div className="mt-4 rounded-lg border border-gray-300 px-4 py-3 text-sm text-gray-900" role="alert">
          <p><b>Turn off {ask.name}?</b> New reports from {ask.region ? 'its sub-counties' : 'it'} stop. Past data stays, and you can turn it on again.</p>
          <div className="mt-2 flex gap-2">
            <button type="button" disabled={busy} className={RED} onClick={() => run(() => setAreaActive({ subCounty: ask.subCounty, region: ask.region, active: false }), () => setAsk(null))}>Turn off</button>
            <button type="button" disabled={busy} className={PLAIN} onClick={() => setAsk(null)}>Cancel</button>
          </div>
        </div>
      )}

      <div className="mt-5 space-y-6">
        {data.regions.map((r) => (
          <section key={r.id} aria-label={`${r.name} region`}>
            <div className="mb-2 flex flex-wrap items-center justify-between gap-3">
              <p className="text-sm text-gray-900"><b className="text-base">{r.name} region</b> <span className="text-gray-700">· {r.total ? `${r.active} of ${r.total} sub-counties on` : 'no sub-counties yet'}</span></p>
              {edit && r.total > 0 && (
                <label className="inline-flex items-center gap-2 text-sm text-gray-900">
                  Whole region
                  <Switch on={r.active > 0} label={`${r.name} region`} disabled={busy}
                    onClick={() => turn({ region: r.id, name: `${r.name} region` }, r.active === 0)} />
                </label>
              )}
            </div>
            {r.total === 0 ? (adding?.region !== r.id && <p className="text-sm text-gray-700">No sub-counties yet. Add the first one so reports from this region come in.</p>) : (
              <div className="overflow-x-auto">
                <table className="w-full border-collapse border border-gray-200">
                  <thead><tr>
                    <th className={TH}>Sub-county</th><th className={TH}>County</th><th className={TH}>Map location</th>
                    <th className={`${TH} w-28`}>Health units</th><th className={`${TH} w-24`}>On</th>
                  </tr></thead>
                  <tbody>
                    {r.subCounties.map((s) => (
                      <tr key={s.id}>
                        <td className={`${TD} font-bold`}>{s.name}</td>
                        <td className={TD}>{s.county}</td>
                        <td className={`${TD} tabular-nums`}>
                          {moving?.id === s.id ? (
                            <div className="flex flex-wrap items-center gap-2">
                              <input autoFocus aria-label="Map location" className={`${INPUT} w-44`} placeholder="e.g. 3.720, 34.860" value={moving.loc} onChange={(e) => setMoving({ ...moving, loc: e.target.value })} />
                              <button type="button" disabled={busy || !moving.loc.trim()} className={RED} onClick={() => withLoc(moving.loc, (l) => updateSubCounty(s.id, l.lat, l.lng), () => setMoving(null))}>Save</button>
                              <button type="button" disabled={busy} className={PLAIN} onClick={() => setMoving(null)}>Cancel</button>
                            </div>
                          ) : (
                            <>
                              {place(s) || <span className="font-semibold text-red-700">Missing</span>}
                              {edit && <button type="button" className={`${LINK} ml-3`} onClick={() => { setMoving({ id: s.id, loc: place(s) || '' }); setMsg('') }}>{place(s) ? 'Change' : 'Add'}</button>}
                            </>
                          )}
                        </td>
                        <td className={TD}>{s.chus || <Link to="/user-management?tab=units" className={LINK}>Add</Link>}</td>
                        <td className={TD}>
                          {edit ? <Switch on={s.active} label={s.name} disabled={busy} onClick={() => turn({ subCounty: s.id, name: s.name }, !s.active)} />
                            : (s.active ? 'Yes' : 'No')}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            {edit && (adding?.region === r.id ? (
              <div className={`mt-3 ${PANEL}`}>
                <p className="text-base font-bold text-gray-900">Add a sub-county to {r.name} region</p>
                <div className="mt-4 grid gap-4 sm:grid-cols-2">
                  <label className="block">
                    <span className={LABEL}>County</span>
                    <input autoFocus list="krcs-counties" placeholder="e.g. Machakos" className={`${INPUT} w-full`} value={adding.county}
                      onChange={(e) => setAdding({ ...adding, county: e.target.value })} onBlur={() => find()} />
                  </label>
                  <label className="block">
                    <span className={LABEL}>Sub-county</span>
                    <input list="krcs-places" placeholder="Spelled as in CBS" className={`${INPUT} w-full`} value={adding.name}
                      onChange={(e) => setAdding({ ...adding, name: e.target.value })} onBlur={() => find()} />
                    <datalist id="krcs-places">{reported(adding.county).map((p) => <option key={p.name} value={p.name} />)}</datalist>
                  </label>
                </div>
                <SpellingNote places={reported(adding.county)} county={adding.county} name={adding.name} />
                <div className="mt-4">
                  <span className={LABEL}>Map location</span>
                  <div className="flex flex-wrap gap-2">
                    <input aria-label="Map location" className={`${INPUT} min-w-0 flex-1 tabular-nums`} placeholder={adding.finding ? 'Searching the map…' : 'Filled in from the names, or paste from Google Maps'}
                      value={adding.loc} onChange={(e) => setAdding({ ...adding, loc: e.target.value })} />
                    <button type="button" disabled={busy || adding.finding || !adding.name.trim() || !adding.county.trim()} className={PLAIN} onClick={() => find(true)}>
                      {adding.finding ? 'Searching…' : 'Find on map'}
                    </button>
                  </div>
                  <p className="mt-1.5 text-sm text-gray-900" role="status">{adding.found || ''}</p>
                </div>
                <div className="mt-4 flex flex-wrap items-center justify-between gap-3 border-t border-gray-200 pt-4">
                  <div className="flex gap-2">
                    <button type="button" disabled={busy} className={PLAIN} onClick={() => setAdding(null)}>Cancel</button>
                    <button type="button" disabled={busy || !adding.name.trim() || !adding.county.trim() || !adding.loc.trim()} className={RED}
                      onClick={() => withLoc(adding.loc, (l) => addSubCounty({ ...adding, ...l }), () => setAdding(null))}>Add sub-county</button>
                  </div>
                </div>
              </div>
            ) : (
              <button type="button" className={`${LINK} mt-2 inline-flex items-center gap-1`} onClick={() => openAdd(r.id)}>
                <Plus className="h-4 w-4" aria-hidden="true" /> Add sub-county
              </button>
            ))}
          </section>
        ))}
      </div>
      <datalist id="krcs-counties">{data.counties.map((c) => <option key={c} value={c} />)}</datalist>
      {msg && <p className="mt-3 text-sm text-gray-900" role="status">{msg}</p>}
    </div>
  )
}
