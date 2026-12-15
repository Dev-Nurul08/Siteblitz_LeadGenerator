// India places, view=hot: the hot leads (backend/app/places_hot.py, rules in docs/DASHBOARD.md "Hot leads") with the
// photos scripts/hot_leads_fetch.py saved. Filters live in the hash (#/places?view=hot&tier=1&state=Gujarat&photos=1).
import { Fragment, useCallback, useEffect, useState } from 'react'
import { Camera, ExternalLink, Flame, ImageOff, MapPin, MessageCircle, Phone, SearchX } from 'lucide-react'
import api from '../services/api'
import { go } from '../lib/router'
import { num, date } from '../lib/format'
import { TitleBlock } from '../components/TitleBlock'
import { DelayedSkeleton, Drawer, ErrorBanner, Segmented, StateBlock, Ticker } from '../components/ui'

const TIERS = [{ value: '', label: 'Both tiers' }, { value: '1', label: 'Tier 1: tried to get online' }, { value: '2', label: 'Tier 2: no website' }]
const PHOTOS = [{ value: '1', label: 'With photos' }, { value: '', label: 'All' }]
const KIND = { facebook_profile: 'Facebook picture', logo: 'Logo', site_image: 'From their page', archived_image: 'From their old site' }
const nice = (s) => (s ? s.replaceAll('_', ' ') : '—')
const fileUrl = (x, f) => `/api/v1/places/hot/${x.id}/files/${encodeURIComponent(f.file)}`
const cover = (x) => (x.files || []).find((f) => f.kind !== 'facebook_profile' && f.kind !== 'logo') || (x.files || [])[0]
const phones = (x) => [x.mobile, ...((x.other_mobiles || '').split(/[;|]/)), ...((x.landlines || '').split(/[;|]/))].map((p) => (p || '').trim()).filter(Boolean)
const whatsapp = (x) => (x.found_whatsapp || x.whatsapp || '').split(/[;|]/)[0]?.trim()

function Card({ x, labels, onOpen }) {
  const c = cover(x)
  const logo = (x.files || []).find((f) => f.kind === 'facebook_profile' || f.kind === 'logo')
  return (
    <article className="hot-card panel" tabIndex={0} onClick={() => onOpen(x.id)} onKeyDown={(e) => e.key === 'Enter' && onOpen(x.id)} aria-label={x.name}>
      <div className="hot-photo">
        {c ? <img src={fileUrl(x, c)} alt={`${x.name}: ${KIND[c.kind] || c.kind}`} loading="lazy" /> : <span className="hot-nophoto"><ImageOff size={20} strokeWidth={1.75} aria-hidden="true" />No photo yet</span>}
        {logo && logo !== c && <img className="hot-logo" src={fileUrl(x, logo)} alt="" loading="lazy" />}
        {x.files?.length > 1 && <span className="chip chip-outline hot-count"><Camera size={12} strokeWidth={2} aria-hidden="true" />{x.files.length}</span>}
      </div>
      <div className="hot-body">
        <div className="row" style={{ gap: 6 }}>
          <span className={`chip ${x.tier === 1 ? 'chip-hot' : 'chip-warm'}`}>Tier {x.tier}</span>
          <span className="chip chip-outline">{labels[x.signal] || nice(x.signal)}</span>
          {x.coming_soon ? <span className="chip chip-lead">“Coming soon” page</span> : null}
        </div>
        <h3 className="hot-name">{x.name}</h3>
        <div className="hint">{nice(x.category)} · {x.city || '—'}, {x.state_canonical || '—'}</div>
        <div className="row hot-contact">
          <a className="chip chip-outline mono" href={`tel:${x.mobile}`} onClick={(e) => e.stopPropagation()}><Phone size={12} strokeWidth={2} aria-hidden="true" />{x.mobile}</a>
          {whatsapp(x) && <span className="chip chip-lead"><MessageCircle size={12} strokeWidth={2} aria-hidden="true" />WhatsApp</span>}
        </div>
        <div className="hint hot-score"><span className="num">{x.hot_score}</span>/100 · #{num(x.hot_rank)} in India</div>
      </div>
    </article>
  )
}

function Detail({ x, labels }) {
  const files = x.files || []
  const links = [['Facebook', x.facebook], ['Instagram', x.instagram], ['Listed website', x.website_checked],
    ['Map', x.lat && x.lon ? `https://www.google.com/maps/search/?api=1&query=${x.lat},${x.lon}` : null]].filter(([, v]) => v)
  return (
    <>
      <div className="drawer-head">
        <h2 id="hot-drawer-title" style={{ paddingRight: 40 }}>{x.name}</h2>
        <div className="row"><span className={`chip ${x.tier === 1 ? 'chip-hot' : 'chip-warm'}`}>Tier {x.tier}</span><span className="chip chip-outline">{labels[x.signal] || nice(x.signal)}</span></div>
      </div>
      <div className="drawer-body">
        <section aria-labelledby="hot-photos-h">
          <h3 id="hot-photos-h" style={{ marginBottom: 8 }}>Photos ({files.length})</h3>
          {files.length === 0 && <p className="hint">None saved yet{x.fetched_at ? ` (checked ${date(x.fetched_at)}: Facebook ${nice(x.facebook_status)}, site ${nice(x.site_check)})` : ' (not fetched yet)'}.</p>}
          <div className="hot-gallery">
            {files.map((f) => (
              <figure key={f.file}>
                <a href={fileUrl(x, f)} target="_blank" rel="noreferrer noopener"><img src={fileUrl(x, f)} alt={`${x.name}: ${KIND[f.kind] || f.kind}`} loading="lazy" /></a>
                <figcaption className="hint">{KIND[f.kind] || nice(f.kind)}{f.width ? ` · ${f.width}×${f.height}` : ''}</figcaption>
              </figure>
            ))}
          </div>
        </section>
        <section aria-labelledby="hot-why-h">
          <h3 id="hot-why-h" style={{ marginBottom: 8 }}>Why it is hot</h3>
          <dl className="kv">
            <dt>Hot score</dt><dd><span className="num">{x.hot_score}</span> / 100 · #{num(x.hot_rank)} in India</dd>
            <dt>Reasons</dt><dd>{x.hot_reasons || '—'}</dd>
            {x.description && <><dt>About (their page)</dt><dd>{x.description}</dd></>}
          </dl>
        </section>
        <section aria-labelledby="hot-contact-h">
          <h3 id="hot-contact-h" style={{ marginBottom: 8 }}>Contact and place</h3>
          <dl className="kv">
            <dt>Phones</dt><dd className="mono">{phones(x).join(', ') || '—'}</dd>
            <dt>WhatsApp</dt><dd className="mono">{whatsapp(x) || '—'}</dd>
            <dt>Email</dt><dd className="mono">{x.found_emails || x.emails || '—'}</dd>
            <dt>Category</dt><dd>{nice(x.category)}</dd>
            <dt>Address</dt><dd>{[x.address, x.city, x.state_canonical, x.pincode].filter(Boolean).join(', ') || '—'}</dd>
            {links.map(([k, v]) => <Fragment key={k}><dt>{k}</dt><dd><a href={v} target="_blank" rel="noreferrer noopener">{v} <ExternalLink size={12} strokeWidth={2} aria-hidden="true" /></a></dd></Fragment>)}
            <dt>Rating, reviews, hours</dt><dd className="muted">Not in the map data (Overture has none).</dd>
          </dl>
        </section>
      </div>
    </>
  )
}

export default function IndiaHotLeads({ params, entrance, views }) {
  const f = { tier: ['1', '2'].includes(params.tier) ? params.tier : '', state: params.state || '', photos: params.photos === '0' ? '' : '1' }
  const page = Math.max(1, Number(params.page) || 1)
  const key = JSON.stringify(f)
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [selected, setSelected] = useState(null)
  const update = (changes, keepPage = false) => {
    const next = { ...f, ...changes }
    go('places', { view: 'hot', tier: next.tier, state: next.state, photos: next.photos ? undefined : '0', page: keepPage ? changes.page : undefined })
  }
  const load = useCallback(() => {
    setError(null)
    setData(null)
    api.places.hot({ tier: f.tier, state: f.state, finished: f.photos ? 'true' : undefined, page, page_size: 24 }).then(setData).catch((e) => setError(e.message))
  }, [key, page]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { load() }, [load])
  const items = data?.items || []
  const labels = data?.signal_labels || {}
  const chosen = items.find((x) => x.id === selected)
  return (
    <>
      <TitleBlock title="India places" entrance={entrance}
        text="Hot leads: businesses with a mobile number that need a website now. Tier 1 already tried (a lapsed or parked domain, a site that does not load, a free builder page, a social or directory page as their website, WhatsApp only); tier 2 has no website in a category where one pays. Chains, government and doubtful map entries are left out."
        actions={<a className="btn" href="#/places?view=top"><Flame size={16} strokeWidth={1.75} aria-hidden="true" />Lead score view</a>} />
      <div className="row places-view">
        <Segmented id="places-view" value="hot" onChange={(v) => go('places', { view: v || undefined })} options={views} />
      </div>
      <div className="tickers">
        {[['Tier 1', data?.tiers?.['1']], ['Tier 2', data?.tiers?.['2']], ['Finished (photos)', data?.finished], ['Photos checked', data?.fetched]].map(([label, value]) => (
          <div className="ticker" key={label}><div className="label">{label}</div><div className="stat"><Ticker value={value ?? 0} /></div></div>
        ))}
      </div>
      {data?.built_at && <p className="hint" style={{ margin: '0 0 16px' }}>List rebuilt {date(data.built_at)} with the hourly refresh. Finished = mobile number + at least one saved photo (their Facebook picture, logo or photos from their own or archived site).</p>}
      <div className="panel places-filters">
        <div className="row" style={{ justifyContent: 'space-between' }}>
          <div className="row">
            <Segmented id="hot-tier" value={f.tier} onChange={(v) => update({ tier: v })} options={TIERS} />
            <Segmented id="hot-photos" value={f.photos} onChange={(v) => update({ photos: v })} options={PHOTOS} />
          </div>
          <label className="field" style={{ minWidth: 220 }}><span className="label">State</span>
            <select className="input" value={f.state} onChange={(e) => update({ state: e.target.value })}>
              <option value="">All India</option>
              {(data?.states || []).filter((s) => s.state).map((s) => <option key={s.state} value={s.state}>{s.state} ({num(s.tier1 + s.tier2)}{s.finished ? `, ${num(s.finished)} with photos` : ''})</option>)}
            </select>
          </label>
        </div>
      </div>
      {error && <ErrorBanner message={`Could not load hot leads. ${error}`} onRetry={load} />}
      {!data && !error && <DelayedSkeleton />}
      {data && items.length === 0 && <div className="panel"><StateBlock icon={SearchX} title={f.photos ? 'No hot leads with photos here yet' : 'No hot leads match'} text={f.photos ? 'Photos are fetched for the best leads first (scripts/hot_leads_fetch.py). Show all to see the rest.' : undefined} action={f.photos ? <button className="btn" onClick={() => update({ photos: '' })}>Show all</button> : undefined} /></div>}
      {items.length > 0 && <div className="hot-grid">{items.map((x) => <Card key={x.id} x={x} labels={labels} onOpen={setSelected} />)}</div>}
      {data && data.pages > 1 && (
        <div className="pager">
          <span>{num((page - 1) * data.page_size + 1)}–{num(Math.min(page * data.page_size, data.total))} of {num(data.total)}</span>
          <span className="row"><button className="btn btn-sm" disabled={page <= 1} onClick={() => update({ page: page - 1 }, true)}>Previous</button>
            <button className="btn btn-sm" disabled={page >= data.pages} onClick={() => update({ page: page + 1 }, true)}>Next</button></span>
        </div>
      )}
      <p className="hint" style={{ marginTop: 16 }}><MapPin size={12} strokeWidth={2} aria-hidden="true" /> Files: E:\SiteBlitz-World-Business-Data\india\hot_leads\ (one folder per lead with lead.json, plus hot_leads.xlsx / .csv).</p>
      <Drawer open={!!chosen} onClose={() => setSelected(null)} labelledBy="hot-drawer-title">
        {chosen && <Detail key={chosen.id} x={chosen} labels={labels} />}
      </Drawer>
    </>
  )
}
