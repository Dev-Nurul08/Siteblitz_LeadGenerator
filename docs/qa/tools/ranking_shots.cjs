// India places "Top leads" view at 1440 and 390: India top list + state leaderboard, one state's top list, a filtered
// top list, the leaderboard with every state, one row's detail drawer (lead score section). Reports page errors,
// sideways overflow, the first ranks / scores shown and how long each view took.
//   PW_PATH=<playwright> node docs/qa/tools/ranking_shots.cjs <base-url> <out-dir>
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
  ['top-india', '#/places?view=top'],
  ['top-maharashtra-whatsapp', '#/places?view=top&state=Maharashtra&wa=1'],
  ['top-gujarat', '#/places?view=top&state=Gujarat'],   // last: the detail shot opens its first row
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
      await page.locator('table.top-leads tbody tr, .state h3').first().waitFor({ timeout: 60000 })
      const board = await page.locator('.leaderboard tbody tr').first().waitFor({ timeout: 60000 }).then(() => (Date.now() - started) / 1000, () => 'timeout')
      const seconds = (Date.now() - started) / 1000
      await page.waitForTimeout(800)
      await page.screenshot({ path: `${OUT}/${width}-ranking-${name}.png` })
      // The ranked list under the leaderboard, just under the fixed header (64 px).
      await page.evaluate(() => window.scrollTo(0, document.querySelector('table.top-leads').getBoundingClientRect().top + window.scrollY - 120))
      await page.waitForTimeout(300)
      await page.screenshot({ path: `${OUT}/${width}-ranking-${name}-list.png` })
      await page.evaluate(() => window.scrollTo(0, 0))
      const first = await page.locator('table.top-leads tbody tr').evaluateAll((rows) => rows.slice(0, 5).map((r) => [...r.querySelectorAll('td')].slice(0, 3).map((td) => td.innerText.replace(/\s+/g, ' ').trim().slice(0, 60))))
      const overflowX = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth)
      const pager = await page.locator('.pager > span').first().textContent().catch(() => null)
      report.push({ width, view: name, seconds, board, pager, overflowX, first })
    }
    // Every ranked state.
    await page.locator('.leaderboard button', { hasText: 'Show all' }).click()
    await page.waitForTimeout(500)
    await page.locator('.leaderboard').screenshot({ path: `${OUT}/${width}-ranking-leaderboard-all.png` })
    const boardRows = await page.locator('.leaderboard tbody tr').count()
    await page.locator('table.top-leads tbody tr').first().click()
    await page.locator('#drawer-title').waitFor()
    await page.locator('#score-h').waitFor({ timeout: 15000 }).catch(() => {})
    await page.waitForTimeout(800)
    await page.screenshot({ path: `${OUT}/${width}-ranking-detail.png` })
    report.push({ width, login: status, boardRows, detail: (await page.locator('#drawer-title').textContent()).trim().slice(0, 60), errors })
    await ctx.close()
  }
  await browser.close()
  console.log(JSON.stringify(report, null, 1))
})().catch((e) => { console.error(String(e).replace(PW, '***')); process.exit(1) })
