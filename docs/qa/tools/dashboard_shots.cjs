// Dashboard screenshots at 1440 and 390: the sign-in screen (empty, wrong password), every page after signing in
// through the form, then Sign out back to the sign-in screen. Also reports page errors and sideways overflow.
//   PW_PATH=<playwright> node docs/qa/tools/dashboard_shots.cjs <base-url> <sign-in-out-dir> <pages-out-dir>
// The ID and password come from FIRST-PASSWORD.txt (AUTH_PASSWORD_FILE overrides) and are never printed.
// The page shots show real business data: keep <pages-out-dir> outside the repository.
const fs = require('fs')
const path = require('path')
const { chromium } = require(process.env.PW_PATH)

const [BASE, SIGNIN_OUT, PAGES_OUT] = process.argv.slice(2)
const file = process.env.AUTH_PASSWORD_FILE || path.join(process.env.LOCALAPPDATA, 'SiteBlitzLeadGen', 'FIRST-PASSWORD.txt')
const text = fs.readFileSync(file, 'utf8')
const ID = /^ID:\s*(\S+)/m.exec(text)[1]
const PW = /^Password:\s*(\S+)/m.exec(text)[1]
const ROUTES = ['find', 'review', 'leads', 'outreach', 'settings', 'radar']

;(async () => {
  fs.mkdirSync(SIGNIN_OUT, { recursive: true })
  fs.mkdirSync(PAGES_OUT, { recursive: true })
  const browser = await chromium.launch()
  const report = []
  for (const width of [1440, 390]) {
    const ctx = await browser.newContext({ viewport: { width, height: width === 390 ? 844 : 900 }, reducedMotion: 'reduce' })
    const page = await ctx.newPage()
    const errors = []
    page.on('pageerror', (e) => errors.push(`pageerror: ${String(e).slice(0, 200)}`))
    page.on('response', (res) => {
      // 401 before signing in is the expected answer; anything else >= 400 is reported.
      if (res.status() >= 400 && res.status() !== 401) errors.push(`http ${res.status()} ${res.url()}`)
    })
    await page.goto(`${BASE}/#/find`, { waitUntil: 'networkidle' })
    await page.getByRole('heading', { name: 'Sign in' }).waitFor()
    await page.screenshot({ path: `${SIGNIN_OUT}/${width}-signin.png` })
    await page.fill('input[name=username]', ID)
    await page.fill('input[name=password]', 'wrong-password-for-the-screenshot')
    await page.click('button[type=submit]')
    await page.getByRole('alert').waitFor()
    const wrongText = (await page.getByRole('alert').innerText()).trim()
    await page.screenshot({ path: `${SIGNIN_OUT}/${width}-signin-wrong-password.png` })
    await page.fill('input[name=password]', PW)
    await page.click('button[type=submit]')
    await page.locator('header.header').waitFor()
    for (const r of ROUTES) {
      await page.goto(`${BASE}/#/${r}`)
      await page.waitForTimeout(r === 'find' || r === 'review' ? 5000 : 3000)
      await page.screenshot({ path: `${PAGES_OUT}/${width}-${r}.png` })
      const heading = await page.locator('main h1').first().textContent().catch(() => null)
      const overflowX = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth)
      report.push({ width, route: r, heading: heading && heading.trim(), overflowX })
    }
    if (width >= 768) {
      await page.click('header button.header-signout')
    } else {
      // The phone header hides Sign out; it is on the Settings page.
      await page.goto(`${BASE}/#/settings`)
      await page.locator('main button', { hasText: 'Sign out' }).click()
    }
    await page.getByRole('heading', { name: 'Sign in' }).waitFor()
    const afterSignOut = await page.evaluate(() => fetch('/api/v1/auth/me').then((r) => r.status))
    report.push({ width, wrongPasswordMessage: wrongText, signOut: 'back on sign-in', meAfterSignOut: afterSignOut, errors })
    await ctx.close()
  }
  await browser.close()
  console.log(JSON.stringify(report, null, 1))
})().catch((e) => { console.error(String(e).replace(PW, '***')); process.exit(1) })
