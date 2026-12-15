// India places "Hot leads + photos" view at 1440 and 390: India list with photos, tier 2, one state, all leads (no
// photo filter), one lead's drawer with its gallery. Reports page errors, sideways overflow, broken images, the first
// cards shown and how long each view took.
//   PW_PATH=<playwright> node docs/qa/tools/hot_shots.cjs <base-url> <out-dir>
// Signs in through the API with FIRST-PASSWORD.txt (AUTH_PASSWORD_FILE overrides); the password is never printed.
// The shots show real business data: keep <out-dir> outside the repository.
const fs = require('fs')
const path = require('path')
const { chromium } = require(process.env.PW_PATH)

const [BASE, OUT] = process.argv.slice(2)
const file = process.env.AUTH_PASSWORD_FILE || path.join(process.env.LOCALAPPDATA, 'SiteBlitzLeadGen', 'FIRST-PASSWORD.txt')
const text = fs.readFileSync(file, 'utf8')
const ID = /^ID:\s*(\S+)/m.exec(text)[1]
const PW = /^Password:\s*(\S+)/m.exec(text)[1]
const VIEWS = [
  ['india-photos', '#/places?view=hot'],
  ['tier2', '#/places?view=hot&tier=2'],
  ['all-no-filter', '#/places?view=hot&photos=0&tier=1'],
  ['gujarat', '#/places?view=hot&state=Gujarat'],   // last: the drawer shot opens its first card
]

;(async () => {
  fs.mkdirSync(OUT, { recursive: true })
  const browser = await chromium.launch()
  const report = []
  for (const width of [1440, 390]) {
    const ctx = await browser.newContext({ viewport: { width, height: width === 390 ? 844 : 900 }, reducedMotion: 'reduce' })
    const page = await ctx.newPage()
    const errors = []
    page.on('pageerror', (e) => errors.push(`pageerror: ${String(e).slice(0, 200)}`))
    page.on('response', (res) => { if (res.status() >= 400 && res.status() !== 401) errors.push(`http ${res.status()} ${res.url()}`) })
    await page.goto(`${BASE}/#/places`, { waitUntil: 'domcontentloaded' })
    const status = await page.evaluate(([u, p]) => fetch('/api/v1/auth/login', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ username: u, password: p }),
    }).then((r) => r.status), [ID, PW])
    for (const [name, hash] of VIEWS) {
      const started = Date.now()
      await page.goto(`${BASE}/${hash}`)
      await page.reload()
      await page.locator('.hot-card, .state h3').first().waitFor({ timeout: 60000 })
      const seconds = (Date.now() - started) / 1000
      await page.waitForTimeout(2500)   // lazy images
      await page.screenshot({ path: `${OUT}/${width}-hot-${name}.png` })
      await page.evaluate(() => { const g = document.querySelector('.hot-grid'); if (g) window.scrollTo(0, g.getBoundingClientRect().top + window.scrollY - 80) })
      await page.waitForTimeout(1500)
      await page.screenshot({ path: `${OUT}/${width}-hot-${name}-cards.png` })
      const first = await page.locator('.hot-card').evaluateAll((cards) => cards.slice(0, 4).map((c) => c.querySelector('.hot-name')?.innerText))
      const broken = await page.evaluate(() => [...document.querySelectorAll('.hot-card img')].filter((i) => i.complete && i.naturalWidth === 0).length)
      const overflowX = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth)
      const pager = await page.locator('.pager > span').first().textContent().catch(() => null)
      report.push({ width, view: name, seconds, cards: await page.locator('.hot-card').count(), broken, pager, overflowX, first })
    }
    await page.locator('.hot-card').first().click()
    await page.locator('#hot-drawer-title').waitFor()
    await page.waitForTimeout(2500)
    await page.screenshot({ path: `${OUT}/${width}-hot-detail.png` })
    report.push({ width, login: status, detail: (await page.locator('#hot-drawer-title').textContent()).trim().slice(0, 60),
      gallery: await page.locator('.hot-gallery img').count(), errors })
    await ctx.close()
  }
  await browser.close()
  console.log(JSON.stringify(report, null, 1))
})().catch((e) => { console.error(String(e).replace(PW, '***')); process.exit(1) })
