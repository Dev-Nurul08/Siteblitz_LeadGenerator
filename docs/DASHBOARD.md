# Dashboard - permanent address, sign-in, autostart, data (2026-12-04)

## Address
- Inside the tailnet (phone / laptop with Tailscale on): **http://desktop-ejj0kne-1.tail753754.ts.net:8730/**
- On this PC: http://127.0.0.1:8730/
- The server binds exactly `127.0.0.1` and the Tailscale address `100.71.173.21`, port **8730** (8000 belongs to PIS).
  Never `0.0.0.0`, no Tailscale Funnel: nothing is reachable from the public internet.
- One process serves the API and the built frontend (`frontend/dist`); there is no Vite dev server in production.
- Plain HTTP inside the tailnet: WireGuard already encrypts the traffic, and browsers refuse `Secure` cookies on HTTP,
  so `AUTH_COOKIE_SECURE` stays `false`.

## Sign-in
- One owner account. ID: `owner`. The first password is generated on the first start and written to
  **`%LOCALAPPDATA%\SiteBlitzLeadGen\FIRST-PASSWORD.txt`** (`C:\Users\A\AppData\Local\SiteBlitzLeadGen\`).
  Save it in a password manager, then delete that file.
- The account file `owner.json` (same folder) holds the ID, an **argon2id** hash and the cookie-signing secret. The
  password itself is stored nowhere else. Nothing of it is in git.
- New password (signs every browser out), in the project folder:
  ```
  .venv\Scripts\python.exe -m backend.app.auth_cli set-password              (asks twice, hidden)
  .venv\Scripts\python.exe -m backend.app.auth_cli set-password --generate   (new one into FIRST-PASSWORD.txt)
  .venv\Scripts\python.exe -m backend.app.auth_cli status
  ```
  The running server picks the change up on the next request; no restart.
- Session: HttpOnly, SameSite=Lax cookie `sb_session`, signed (HMAC-SHA256), 30 days (`AUTH_SESSION_DAYS`).
- Wrong guesses: 5 per client address and 20 in total per 15 minutes, then `429` with `Retry-After`.
- Behind the sign-in: every `/api/...` route, `/docs`, `/redoc`, `/openapi.json`. Open: `/health`, the login route and
  the frontend files (code, no data). Code: `backend/app/auth.py`, tests: `backend/tests/test_auth/`.
- The test suite turns the sign-in off (`backend/tests/conftest.py` sets `AUTH_REQUIRED=false`); everything else,
  including `run_all.py` (dev), has it on.

## Autostart
- Task Scheduler: **`SiteBlitz Lead Generator dashboard (logon)`**, at logon of `DESKTOP-EJJ0KNE\A`, no admin, runs
  `.venv\Scripts\pythonw.exe scripts\serve_dashboard.py` (no window), no time limit.
- Register / remove: `powershell -NoProfile -ExecutionPolicy Bypass -File scripts\dashboard\register-dashboard-task.ps1`
  (`-Unregister`, `-NoStart`).
- Start / stop / check: `scripts\dashboard\start-dashboard.ps1` (`-Stop`, `-Status`).
- Tailscale often comes up after logon: the server starts on `127.0.0.1` alone, checks every 15 s and re-binds with the
  Tailscale address as soon as it exists (and again if it drops and returns).
- Log: `%LOCALAPPDATA%\SiteBlitzLeadGen\logs\dashboard.log` (moved to `.log.1` above 5 MB).
- After a frontend change: `npm run build` in `frontend\`, then reload the page (no server restart needed). After a
  backend change: `start-dashboard.ps1 -Stop`, then `start-dashboard.ps1`.

## Data
- Database: `siteblitz_leads.db` in the project folder (gitignored).
- **The old database did not come over to this PC.** The transfer kit (`ShivamTransfer-2026-12-03`, inventory line 90)
  left out the 137 MB of git-ignored local data: `siteblitz_leads.db` (38 MB) and the `city_test*.db` files. Which of
  them holds the earlier work (searches, checks, the E1 pool) is to be confirmed on the old PC. To bring it: stop the dashboard, copy `siteblitz_leads.db` from
  the old PC's `E:\tmp\Siteblitz_LeadGenerator\` over this one (keep this one as `siteblitz_leads.sample.db` first),
  start the dashboard.
- Loaded now: a **10,000-row sample** of the India mobile export - every Navsari row, then Surat (Gujarat; pilot areas),
  through the app's own CSV import (`scripts/import_india_csv.py`, see below).

### Loading the India CSVs (2.6 M rows) and the enrichment output
`scripts/import_india_csv.py` feeds rows through the same import as the CSV upload on the Find page (csv_import adapter
+ DiscoveryService: same de-duplication, one discovery job per 5,000 rows). Columns: name, category, address, city,
state, pincode, website, mobile -> phone, email = first of `found_emails` (enrichment, own-site evidence) else first of
`emails` (Overture). "(city not given)" becomes empty. Nothing is guessed.

```
# one state, pilot cities first (what was loaded on 2026-12-04, with --limit 10000):
.venv\Scripts\python.exe scripts\import_india_csv.py --state Gujarat --prefer-city Navsari --prefer-city Surat ^
    E:\SiteBlitz-World-Business-Data\india\IN_mobile_places_part01_of_03.csv
# everything (all three parts):
.venv\Scripts\python.exe scripts\import_india_csv.py E:\SiteBlitz-World-Business-Data\india\IN_mobile_places_part01_of_03.csv ^
    E:\SiteBlitz-World-Business-Data\india\IN_mobile_places_part02_of_03.csv E:\SiteBlitz-World-Business-Data\india\IN_mobile_places_part03_of_03.csv
# the enrichment output, once india_enrich.py has finished (needs_website rows are the sales leads):
.venv\Scripts\python.exe scripts\import_india_csv.py E:\SiteBlitz-World-Business-Data\india\enriched\needs_website\part-0001.csv ...
```
- Rows already in the database count as duplicates, so re-running is safe; `--start-row N` skips ahead after a stop
  (each chunk prints the next start row).
- Speed measured on the sample: about 100 rows/s on this PC, so all 2.6 M rows take **7 h or more** (the duplicate check
  slows down as the table grows). Run it as its own job: not while `india_enrich.py` is running (both use the E: HDD),
  with the dashboard stopped (`start-dashboard.ps1 -Stop`), and with > 2 GB free RAM. The selection is held in memory
  (1-2 GB for all 2.6 M rows): for the full load, run one part file at a time.
- Gujarat is one block of about 202,000 rows in part 01 (the files are sorted by state); Surat about 36,600 rows,
  Navsari about 1,700.
