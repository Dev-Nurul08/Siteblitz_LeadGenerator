// India places: the India mobile-number places (2.6 M) and what the website visits found so far
// (scripts/load_india_places.py, backend/app/api/v1/places.py). Filters live in the hash (#/places?state=...),
// so a filtered list can be bookmarked and the Back button works.
import { Fragment, useCallback, useEffect, useState } from 'react'
import { Download, Mail, MessageCircle, SearchX } from 'lucide-react'
import api from '../services/api'
import { go } from '../lib/router'
import { num, date } from '../lib/format'
import { TitleBlock } from '../components/TitleBlock'
import { DelayedSkeleton, Drawer, ErrorBanner, Segmented, StateBlock, Ticker } from '../components/ui'

const NEEDS = [['', 'All'], ['yes', 'Needs a website'], ['no', 'Has a website'], ['unknown', 'Website not checked yet']]
const NEEDS_CHIP = { yes: ['Needs a website', 'chip-lead'], no: ['Has a website', 'chip-notlead'], unknown: ['Not checked yet', 'chip-outline'] }
const REASONS = {
  no_website: 'No website listed', social_only: 'Social media page only', listing_only: 'Directory listing only',
  site_redirects_to_social: 'Website goes to a social page', site_redirects_to_listing: 'Website goes to a directory',
  domain_not_resolving: 'Website address does not exist', parked_page: 'Parked / coming-soon page',
}
const STATUS = {
  live: 'Live', redirect: 'Goes to another domain', dead: 'Down', parked: 'Parked', protected: 'Bot wall (site exists)',
  robots_blocked: 'robots.txt says no', redirects_to_social: 'Goes to a social page', redirects_to_listing: 'Goes to a directory',
  pending: 'Not visited yet', domain_cap: 'Not visited (chain: over 20 sites)', error: 'Could not check',
  blocked_private_address: 'Private address (not visited)',
}
const STATE_ROWS = 24

const nice = (s) => (s ? s.replaceAll('_', ' ') : '—')
const toParams = (f) => ({
  state: f.state, city: f.city, category: f.category, needs_website: f.needs,
  has_email: f.email ? 'true' : undefined, has_whatsapp: f.wa ? 'true' : undefined, q: f.q,
})

function NeedsChip({ value }) {
  const [label, cls] = NEEDS_CHIP[value] || NEEDS_CHIP.unknown
  return <span className={`chip ${cls}`}>{label}</span>
}

function Detail({ id }) {
  const [p, setP] = useState(null)
  const [error, setError] = useState(null)
  useEffect(() => { api.places.get(id).then(setP).catch((e) => setError(e.message)) }, [id])
  if (error) return <div className="drawer-body"><ErrorBanner message={error} /></div>
  if (!p) return <div className="drawer-body"><DelayedSkeleton rows={6} /></div>
  const socials = ['facebook', 'instagram', 'linkedin', 'youtube', 'twitter'].filter((k) => p[k])
  return (
    <>
      <div className="drawer-head">
        <h2 id="drawer-title" style={{ paddingRight: 40 }}>{p.name}</h2>
        <div className="row"><NeedsChip value={p.needs_website} />{p.needs_website_reason && <span className="chip chip-outline">{REASONS[p.needs_website_reason] || nice(p.needs_website_reason)}</span>}</div>
      </div>
      <div className="drawer-body">
        <section aria-labelledby="listing-h">
          <h3 id="listing-h" style={{ marginBottom: 8 }}>Listing (Overture Maps)</h3>
          <dl className="kv">
            <dt>Category</dt><dd>{nice(p.category)}</dd>
            <dt>Address</dt><dd>{[p.address, p.city, p.state, p.pincode].filter(Boolean).join(', ') || '—'}</dd>
            <dt>Mobile</dt><dd className="mono">{p.mobile || '—'}</dd>
            {p.other_mobiles && <><dt>Other mobiles</dt><dd className="mono">{p.other_mobiles}</dd></>}
            {p.landlines && <><dt>Landlines</dt><dd className="mono">{p.landlines}</dd></>}
            <dt>Email</dt><dd className="mono">{p.emails || '—'}</dd>
            <dt>WhatsApp</dt><dd className="mono">{p.whatsapp || '—'}</dd>
            <dt>Website</dt><dd className="mono">{p.website ? <a href={p.website} target="_blank" rel="noreferrer noopener">{p.website}</a> : '—'}</dd>
            {socials.map((k) => <Fragment key={k}><dt>{k}</dt><dd><a href={p[k]} target="_blank" rel="noreferrer noopener">{p[k]}</a></dd></Fragment>)}
          </dl>
        </section>
        {p.website_checked && (
          <section aria-labelledby="visit-h">
            <h3 id="visit-h" style={{ marginBottom: 8 }}>Website visit</h3>
            <dl className="kv">
              <dt>Status</dt><dd>{STATUS[p.site_status] || nice(p.site_status)}{p.site_note ? ` (${p.site_note})` : ''}</dd>
              {p.site_visited_at && <><dt>Visited</dt><dd>{date(p.site_visited_at)}</dd></>}
              {p.site_final_url && <><dt>Landed on</dt><dd className="mono">{p.site_final_url}</dd></>}
              {p.site_https && <><dt>HTTPS</dt><dd>{p.site_https}</dd></>}
              {p.site_mobile_friendly_hint && <><dt>Phone-ready</dt><dd>{p.site_mobile_friendly_hint === 'yes' ? 'Has a viewport tag' : 'No viewport tag'}</dd></>}
              {p.site_tech && <><dt>Built with</dt><dd>{p.site_tech.replaceAll(';', ', ')}</dd></>}
              {p.site_copyright_year && <><dt>Copyright</dt><dd className="mono">{p.site_copyright_year}</dd></>}
              {p.found_extra_phones && <><dt>Extra phones</dt><dd className="mono">{p.found_extra_phones}</dd></>}
            </dl>
          </section>
        )}
        {p.evidence.length > 0 && (
          <section aria-labelledby="evidence-h">
            <h3 id="evidence-h" style={{ marginBottom: 8 }}>Found on the website, with the page</h3>
            <dl className="kv evidence">
              {p.evidence.map((e, i) => (
                <Fragment key={i}>
                  <dt>{nice(e.kind)}</dt>
                  <dd><span className="mono">{e.value}</span><br /><a href={e.source_url} target="_blank" rel="noreferrer noopener" style={{ fontSize: 13 }}>{e.source_url}</a></dd>
                </Fragment>
              ))}
            </dl>
          </section>
        )}
      </div>
    </>
  )
}

export default function PlacesPage({ params, entrance }) {
  const f = { state: params.state, city: params.city || '', category: params.category || '', needs: params.needs || '', email: params.email === '1', wa: params.wa === '1', q: params.q || '' }
  const page = Math.max(1, Number(params.page) || 1)
  const key = JSON.stringify(f)
  const [summary, setSummary] = useState(null)
  const [facets, setFacets] = useState(null)
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [selected, setSelected] = useState(null)
  const [q, setQ] = useState(f.q)
  const [allStates, setAllStates] = useState(false)

  const update = useCallback((changes, keepPage = false) => {
    const next = { ...f, ...changes }
    if (changes.state !== undefined && changes.city === undefined) next.city = ''
    go('places', {
      state: next.state, city: next.city, category: next.category, needs: next.needs,
      email: next.email ? '1' : undefined, wa: next.wa ? '1' : undefined, q: next.q, page: keepPage ? changes.page : undefined,
    })
  }, [key]) // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => { api.places.summary().then(setSummary).catch((e) => setError(e.message)) }, [])
  useEffect(() => {
    if (summary && !summary.loaded) return
    setFacets(null)
    api.places.facets(toParams(f)).then(setFacets).catch(() => {})
  }, [key, summary]) // eslint-disable-line react-hooks/exhaustive-deps
  const load = useCallback(() => {
    if (summary && !summary.loaded) return
    setError(null)
    setData(null)
    api.places.list({ ...toParams(f), page, page_size: 50 }).then(setData).catch((e) => setError(e.message))
  }, [key, page, summary]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { load() }, [load])
  // The name box writes to the hash 400 ms after typing stops, once it has 3 letters (the name index needs 3).
  const qShort = q.trim().length > 0 && q.trim().length < 3
  useEffect(() => {
    if (q === f.q || qShort) return undefined
    const id = setTimeout(() => update({ q: q.trim() }), 400)
    return () => clearTimeout(id)
  }, [q]) // eslint-disable-line react-hooks/exhaustive-deps

  const filtered = f.state !== undefined || f.city || f.category || f.needs || f.email || f.wa || f.q
  const states = facets?.states || []
  const top = states[0]?.count || 1
  const shownStates = allStates ? states : states.slice(0, STATE_ROWS)
  const exportHref = api.places.exportUrl(toParams(f))
  const items = data?.items || []

  if (summary && !summary.loaded) {
    return (
      <>
        <TitleBlock title="India places" entrance={entrance} />
        <div className="panel"><StateBlock title="India places are not loaded yet" text="On the PC, run .venv\Scripts\python.exe scripts\load_india_places.py in the project folder (about 10 minutes)." /></div>
      </>
    )
  }
  return (
    <>
      <TitleBlock title="India places" entrance={entrance}
        text="Every India business with a mobile number on the map (Overture Maps), and what a visit to its own website found: emails, extra phones, WhatsApp and social pages, each with the page it was on."
        actions={<a className="btn" href={exportHref} download><Download size={16} strokeWidth={1.75} aria-hidden="true" />Export CSV{data ? ` (${num(data.total)})` : ''}</a>} />
      <div className="tickers">
        {[['Places', summary?.rows], ['Need a website', summary?.needs_website?.yes], ['With an email', summary?.has_email], ['With WhatsApp', summary?.has_whatsapp]].map(([label, value]) => (
          <div className="ticker" key={label}><div className="label">{label}</div><div className="stat"><Ticker value={value ?? 0} /></div></div>
        ))}
      </div>
      {summary && <p className="hint" style={{ margin: '0 0 16px' }}>Websites visited so far: {num(summary.visited_rows)} of {num(summary.with_website)} places that list one{summary.visits_read_at ? ` (read ${date(summary.visits_read_at)})` : ''}. “Not checked yet” = a website is listed but not visited yet.</p>}

      <div className="panel places-filters">
        <div className="places-filter-row">
          <label className="field"><span className="label">State</span>
            <select className="input" value={f.state ?? '\u0000'} onChange={(e) => update({ state: e.target.value === '\u0000' ? undefined : e.target.value })}>
              <option value={'\u0000'}>All states</option>
              {f.state !== undefined && !states.some((s) => s.value === f.state) && <option value={f.state}>{f.state}</option>}
              {states.map((s) => <option key={s.value ?? ''} value={s.value ?? ''}>{s.value || '(empty)'} ({num(s.count)})</option>)}
            </select>
          </label>
          <label className="field"><span className="label">City</span>
            <input className="input" list="places-cities" value={f.city} maxLength={200} placeholder={f.state !== undefined ? 'Any city' : 'Any city (pick a state for a list)'}
              onChange={(e) => update({ city: e.target.value })} />
            <datalist id="places-cities">{(facets?.cities || []).map((c) => <option key={c.value ?? ''} value={c.value ?? ''}>{num(c.count)}</option>)}</datalist>
          </label>
          <label className="field"><span className="label">Category</span>
            <select className="input" value={f.category} onChange={(e) => update({ category: e.target.value })}>
              <option value="">All categories</option>
              {f.category && !(facets?.categories || []).some((c) => c.value === f.category) && <option value={f.category}>{nice(f.category)}</option>}
              {(facets?.categories || []).map((c) => <option key={c.value ?? ''} value={c.value ?? ''}>{nice(c.value)} ({num(c.count)})</option>)}
            </select>
          </label>
          <label className="field"><span className="label">Business name</span>
            <input className="input" value={q} maxLength={200} placeholder="Contains… (3+ letters)" onChange={(e) => setQ(e.target.value)} />
            {qShort && <span className="hint">Type 3 or more letters</span>}
          </label>
        </div>
        <div className="row" style={{ justifyContent: 'space-between' }}>
          <div className="row">
            <Segmented id="needs" value={f.needs} onChange={(v) => update({ needs: v })} options={NEEDS.map(([value, label]) => ({ value, label }))} />
            <button type="button" className="btn btn-sm" aria-pressed={f.email} onClick={() => update({ email: !f.email })}><Mail size={16} strokeWidth={1.75} aria-hidden="true" />Has email</button>
            <button type="button" className="btn btn-sm" aria-pressed={f.wa} onClick={() => update({ wa: !f.wa })}><MessageCircle size={16} strokeWidth={1.75} aria-hidden="true" />Has WhatsApp</button>
          </div>
          {filtered && <button type="button" className="btn btn-sm" onClick={() => { setQ(''); go('places') }}>Clear filters</button>}
        </div>
      </div>

      <div className="places-grid">
        <section className="panel places-states" aria-labelledby="states-h">
          <div className="panel-head"><h3 id="states-h">Places per state</h3><span className="hint">{facets ? `${num(states.length)} values` : ''}</span></div>
          {!facets && <DelayedSkeleton rows={8} />}
          {facets && (
            <ol className="state-list">
              {shownStates.map((s) => (
                <li key={s.value ?? ''}>
                  <button type="button" aria-pressed={f.state === s.value} onClick={() => update({ state: f.state === s.value ? undefined : s.value })}>
                    <span className="state-name">{s.value || '(empty)'}</span>
                    <span className="num">{num(s.count)}</span>
                    <span className="state-bar" aria-hidden="true"><i style={{ transform: `scaleX(${s.count / top})` }} /></span>
                  </button>
                </li>
              ))}
            </ol>
          )}
          {facets && states.length > STATE_ROWS && <button type="button" className="btn btn-sm" style={{ marginTop: 8 }} onClick={() => setAllStates(!allStates)}>{allStates ? 'Show fewer' : `Show all ${num(states.length)}`}</button>}
          <p className="hint" style={{ margin: '8px 0 0' }}>State as written in the map data; some rows carry a city or a pincode there.</p>
        </section>

        <section aria-label="Places">
          {error && <ErrorBanner message={`Could not load places. ${error}`} onRetry={load} />}
          {!data && !error && <DelayedSkeleton />}
          {data && items.length === 0 && <div className="panel"><StateBlock icon={SearchX} title="No places match these filters" action={<button className="btn" onClick={() => { setQ(''); go('places') }}>Clear filters</button>} /></div>}
          {items.length > 0 && (
            <div className="table-wrap">
              <table className="data">
                <thead><tr><th>Business</th><th className="hide-sm">Place</th><th className="hide-sm">Mobile</th><th className="hide-sm">Email</th><th className="hide-sm">WhatsApp</th><th>Website</th></tr></thead>
                <tbody>
                  {items.map((x) => (
                    <tr key={x.id} aria-selected={selected === x.id} tabIndex={0} onClick={() => setSelected(x.id)} onKeyDown={(e) => e.key === 'Enter' && setSelected(x.id)}>
                      <td><div>{x.name}</div><div className="hint">{nice(x.category)}<span className="show-sm-inline"> · {x.city || x.state}</span></div></td>
                      <td className="hide-sm"><div>{x.city || '—'}</div><div className="hint">{x.state}{x.pincode ? ` · ${x.pincode}` : ''}</div></td>
                      <td className="mono hide-sm">{x.mobile || '—'}</td>
                      <td className="hide-sm places-cell">{x.found_emails ? <span className="mono" title="Found on the business's own website">{x.found_emails.split('; ')[0]} <span className="chip chip-lead">site</span></span> : (x.emails ? <span className="mono">{x.emails.split(/[;,\s]+/)[0]}</span> : <span className="muted">—</span>)}</td>
                      <td className="mono hide-sm">{x.found_whatsapp?.split('; ')[0] || x.whatsapp || <span className="muted">—</span>}</td>
                      <td><NeedsChip value={x.needs_website} /></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {data && data.pages > 1 && (
            <div className="pager">
              <span>{num((page - 1) * data.page_size + 1)}–{num(Math.min(page * data.page_size, data.total))} of {num(data.total)}</span>
              <span className="row"><button className="btn btn-sm" disabled={page <= 1} onClick={() => update({ page: page - 1 }, true)}>Previous</button>
                <button className="btn btn-sm" disabled={page >= data.pages} onClick={() => update({ page: page + 1 }, true)}>Next</button></span>
            </div>
          )}
        </section>
      </div>
      <Drawer open={selected !== null} onClose={() => setSelected(null)} labelledBy="drawer-title">
        {selected !== null && <Detail key={selected} id={selected} />}
      </Drawer>
    </>
  )
}
