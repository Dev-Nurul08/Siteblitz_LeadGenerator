// Sign-in screen: the owner's ID + password (backend/app/auth.py). Shown whenever the API answers 401.
import { useState } from 'react'
import { LockKeyhole } from 'lucide-react'
import api from '../services/api'
import { Spinner } from '../components/ui'

export default function SignInPage({ onSignedIn }) {
  const [form, setForm] = useState({ username: '', password: '' })
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)

  async function submit(e) {
    e.preventDefault()
    setBusy(true)
    setError(null)
    try {
      await api.auth.login(form.username, form.password)
      onSignedIn()
    } catch (err) {
      // fetch throws a TypeError when the server cannot be reached at all.
      setError(err instanceof TypeError ? 'The dashboard server is not reachable. Is the PC on and Tailscale connected?' : err.message)
      setForm((f) => ({ ...f, password: '' }))
    } finally {
      setBusy(false)
    }
  }

  return (
    <main className="signin">
      <form className="panel signin-card" onSubmit={submit} aria-labelledby="signin-title">
        <div className="brand signin-brand"><span className="brand-tile">S</span><span>SiteBlitz Lead Generator</span></div>
        <h1 id="signin-title" className="signin-title">Sign in</h1>
        <p className="ink2 signin-text">This dashboard holds business contact data. Only the owner account can open it.</p>
        {error && <div className="banner banner-error" role="alert">{error}</div>}
        <label className="field">
          <span className="label">ID</span>
          <input className="input" name="username" autoComplete="username" autoCapitalize="none" autoCorrect="off"
            spellCheck={false} required maxLength={100} value={form.username}
            onChange={(e) => setForm({ ...form, username: e.target.value })} />
        </label>
        <label className="field">
          <span className="label">Password</span>
          <input className="input" name="password" type="password" autoComplete="current-password" required maxLength={200}
            value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} />
        </label>
        <button className="btn btn-primary signin-submit" type="submit" disabled={busy}>
          {busy ? <Spinner label="Signing in" /> : <LockKeyhole size={16} strokeWidth={1.75} aria-hidden="true" />}
          {busy ? 'Signing in' : 'Sign in'}
        </button>
        <p className="hint signin-hint">Forgot the password? On the PC run <span className="mono">.venv\Scripts\python.exe -m backend.app.auth_cli set-password</span> in the project folder.</p>
      </form>
    </main>
  )
}
