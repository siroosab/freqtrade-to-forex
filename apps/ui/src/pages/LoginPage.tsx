import { useState } from 'react'
import type { FormEvent } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { loginUser } from '../api/mockApi'
import { useUiStore } from '../store/useUiStore'

export function LoginPage() {
  const navigate = useNavigate()
  const location = useLocation()
  const locationState = location.state as { from?: string; logoutWarning?: string } | null
  const setUserRole = useUiStore((state) => state.setUserRole)
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [rememberMe, setRememberMe] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [isSubmitting, setIsSubmitting] = useState(false)

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    setError(null)
    setIsSubmitting(true)
    try {
      const session = await loginUser(username, password, rememberMe)
      setUserRole(session.role)
      const destination = locationState?.from ?? '/'
      navigate(destination, { replace: true })
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Login failed')
    } finally {
      setIsSubmitting(false)
      setPassword('')
    }
  }

  return (
    <main className="setup-shell login-shell">
      <section className="setup-card login-card" aria-labelledby="login-title">
        <div className="login-heading">
          <span className="login-mark" aria-hidden="true">📈</span>
          <p className="login-kicker">FOREX OPERATIONS</p>
          <h1 id="login-title">Welcome back</h1>
          <p>Sign in to securely manage your trading workspace.</p>
        </div>
        {locationState?.logoutWarning && (
          <p className="login-alert" role="alert">🔒 {locationState.logoutWarning}</p>
        )}
        <form
          className="login-form"
          onSubmit={(event) => void submit(event)}
          autoComplete="on"
          aria-busy={isSubmitting}
        >
          <div className="login-field">
            <label htmlFor="login-username">Username</label>
            <input
              autoCapitalize="none"
              autoComplete="username"
              id="login-username"
              name="username"
              onChange={(event) => setUsername(event.target.value)}
              required
              spellCheck={false}
              value={username}
            />
          </div>
          <div className="login-field">
            <label htmlFor="login-password">Password</label>
            <input
              autoComplete="current-password"
              id="login-password"
              name="password"
              onChange={(event) => setPassword(event.target.value)}
              required
              type="password"
              value={password}
            />
          </div>
          <label className="login-remember">
            <input
              checked={rememberMe}
              onChange={(event) => setRememberMe(event.target.checked)}
              type="checkbox"
            />
            <span>Remember me on this device</span>
          </label>
          {error && <p className="login-alert" role="alert">⚠️ {error}</p>}
          <button className="login-submit" disabled={isSubmitting} type="submit">
            {isSubmitting ? 'Signing in…' : <>Sign in <span aria-hidden="true">→</span></>}
          </button>
        </form>
        <p className="login-footnote">🔐 Avoid remembering your session on a shared device.</p>
      </section>
    </main>
  )
}
