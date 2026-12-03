// India places page at 1440 and 390: unfiltered, filtered lists, one row's detail drawer. Reports page errors,
// sideways overflow and the row count each view shows.
//   PW_PATH=<playwright> node docs/qa/tools/places_shots.cjs <base-url> <out-dir>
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
  ['all', '#/places'],
  ['gujarat-surat-needs-website', '#/places?state=Gujarat&city=Surat&needs=yes'],
  ['category-restaurant-needs-website', '#/places?category=restaurant&needs=yes'],
  ['name-sweets-gujarat', '#/places?q=sweets&state=Gujarat'],
  ['gujarat-email-whatsapp', '#/places?state=Gujarat&email=1&wa=1'],   // last: the detail shot opens its first row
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
      await page.locator('table.data tbody tr, .state h3').first().waitFor({ timeout: 60000 })
      const seconds = (Date.now() - started) / 1000
      // The per-state counts load in their own request: wait for them too, so the shot shows the whole page.
      const facets = await page.locator('.state-list li').first().waitFor({ timeout: 60000 }).then(() => (Date.now() - started) / 1000, () => 'timeout')
      await page.waitForTimeout(800)
      await page.screenshot({ path: `${OUT}/${width}-places-${name}.png` })
      if (width < 768) {   // on a phone the filters fill the first screen: a second shot of the list itself
        // the table's first rows, just under the fixed header (64 px)
        await page.evaluate(() => window.scrollTo(0, document.querySelector('table.data').getBoundingClientRect().top + window.scrollY - 72))
        await page.waitForTimeout(300)
        await page.screenshot({ path: `${OUT}/${width}-places-${name}-list.png` })
        await page.evaluate(() => window.scrollTo(0, 0))
      }
      const pager = await page.locator('.pager > span').first().textContent().catch(() => null)
      const exportLabel = (await page.locator('a[download]').first().textContent().catch(() => '')).trim()
      const overflowX = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth)
      report.push({ width, view: name, seconds, facets, pager, exportLabel, overflowX })
    }
    await page.locator('table.data tbody tr').first().click()
    await page.locator('#drawer-title').waitFor()
    await page.waitForTimeout(800)
    await page.screenshot({ path: `${OUT}/${width}-places-detail.png` })
    report.push({ width, login: status, detail: (await page.locator('#drawer-title').textContent()).trim().slice(0, 60), errors })
    await ctx.close()
  }
  await browser.close()
  console.log(JSON.stringify(report, null, 1))
})().catch((e) => { console.error(String(e).replace(PW, '***')); process.exit(1) })
