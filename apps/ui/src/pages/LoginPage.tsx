import { useState } from 'react'
import type { FormEvent } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import {
  completePasswordRecovery,
  loginUser,
  requestPasswordRecovery,
  verifyLoginEmail,
} from '../api/mockApi'
import { useUiStore } from '../store/useUiStore'

type LoginFlow = 'login' | 'verify' | 'recovery-request' | 'recovery-complete'
const LOCAL_AUTH_HOSTS = new Set(['localhost', '127.0.0.1', '::1', '[::1]'])

export function LoginPage() {
  const navigate = useNavigate()
  const location = useLocation()
  const locationState = location.state as { from?: string; logoutWarning?: string } | null
  const setUserRole = useUiStore((state) => state.setUserRole)
  const [flow, setFlow] = useState<LoginFlow>('login')
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [code, setCode] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [challengeId, setChallengeId] = useState('')
  const [recoveryId, setRecoveryId] = useState('')
  const [message, setMessage] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [isSubmitting, setIsSubmitting] = useState(false)
  const secureTransportRequired = typeof window !== 'undefined'
    && window.location.protocol !== 'https:'
    && !LOCAL_AUTH_HOSTS.has(window.location.hostname.toLowerCase())

  const completeSignIn = (role: 'viewer' | 'operator' | 'admin') => {
    setUserRole(role)
    navigate(locationState?.from ?? '/', { replace: true })
  }

  const submitLogin = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (secureTransportRequired) return
    setError(null)
    setMessage(null)
    setIsSubmitting(true)
    try {
      const result = await loginUser(username, password)
      if (result.verificationRequired) {
        setChallengeId(result.challengeId)
        setFlow('verify')
        setMessage('A verification code was sent to the configured email address.')
      } else {
        completeSignIn(result.session.role)
      }
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Login failed')
    } finally {
      setIsSubmitting(false)
      setPassword('')
    }
  }

  const submitVerification = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (secureTransportRequired) return
    setError(null)
    setIsSubmitting(true)
    try {
      const session = await verifyLoginEmail(challengeId, code)
      completeSignIn(session.role)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Email verification failed')
    } finally {
      setIsSubmitting(false)
    }
  }

  const submitRecoveryRequest = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (secureTransportRequired) return
    setError(null)
    setMessage(null)
    setIsSubmitting(true)
    try {
      const result = await requestPasswordRecovery(username)
      setRecoveryId(result.recoveryId)
      setMessage(result.message)
      setFlow('recovery-complete')
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Could not request password recovery')
    } finally {
      setIsSubmitting(false)
    }
  }

  const submitRecovery = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (secureTransportRequired) return
    setError(null)
    if (newPassword !== confirmPassword) {
      setError('The new passwords do not match.')
      return
    }
    setIsSubmitting(true)
    try {
      await completePasswordRecovery(recoveryId, code, newPassword)
      setPassword('')
      setNewPassword('')
      setConfirmPassword('')
      setCode('')
      setFlow('login')
      setMessage('Password updated. Sign in with your new password.')
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Password recovery failed')
    } finally {
      setIsSubmitting(false)
    }
  }

  const title = flow === 'verify'
    ? 'Verify your email'
    : flow.startsWith('recovery')
      ? 'Recover your password'
      : 'Welcome back'

  return (
    <main className="setup-shell login-shell">
      <section className="setup-card login-card" aria-labelledby="login-title">
        <div className="login-heading">
          <span className="login-mark" aria-hidden="true">FX</span>
          <p className="login-kicker">FOREX OPERATIONS</p>
          <h1 id="login-title">{title}</h1>
          <p>
            {flow === 'verify'
              ? `Enter the 8-digit code sent for ${username}.`
              : flow === 'recovery-request'
                ? 'Request a password recovery code using your account username.'
                : flow === 'recovery-complete'
                  ? 'Enter the emailed code and choose a new password.'
                  : 'Sign in to securely manage your trading workspace.'}
          </p>
        </div>
        {secureTransportRequired && (
          <p className="login-alert" role="alert">
            This site is using HTTP. Sign-in and password recovery require HTTPS.
            Ask the administrator to configure TLS, then open the HTTPS address.
          </p>
        )}
        {locationState?.logoutWarning && (
          <p className="login-alert" role="alert">{locationState.logoutWarning}</p>
        )}
        {message && <p className="login-message" role="status">{message}</p>}

        {flow === 'login' && (
          <form
            className="login-form"
            onSubmit={(event) => void submitLogin(event)}
            autoComplete="on"
            aria-busy={isSubmitting}
          >
            <div className="login-field">
              <label htmlFor="login-username">Username</label>
              <input
                autoCapitalize="none"
                autoComplete="username"
                id="login-username"
                maxLength={128}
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
                maxLength={1024}
                name="password"
                onChange={(event) => setPassword(event.target.value)}
                required
                type="password"
                value={password}
              />
            </div>
            {error && <p className="login-alert" role="alert">{error}</p>}
            <button className="login-submit" disabled={isSubmitting || secureTransportRequired} type="submit">
              {isSubmitting ? 'Signing in…' : 'Sign in'}
            </button>
            <button
              className="login-link"
              onClick={() => { setError(null); setMessage(null); setFlow('recovery-request') }}
              type="button"
            >
              Forgot password?
            </button>
          </form>
        )}

        {flow === 'verify' && (
          <form
            className="login-form"
            onSubmit={(event) => void submitVerification(event)}
            aria-busy={isSubmitting}
          >
            <div className="login-field">
              <label htmlFor="login-code">Email verification code</label>
              <input
                autoComplete="one-time-code"
                autoFocus
                id="login-code"
                inputMode="numeric"
                maxLength={8}
                name="code"
                onChange={(event) => setCode(event.target.value.replace(/\D/g, '').slice(0, 8))}
                pattern="[0-9]{8}"
                required
                value={code}
              />
              <small>The code expires in 10 minutes.</small>
            </div>
            {error && <p className="login-alert" role="alert">{error}</p>}
            <button className="login-submit" disabled={isSubmitting || secureTransportRequired} type="submit">
              {isSubmitting ? 'Verifying…' : 'Verify and sign in'}
            </button>
            <button
              className="login-link"
              onClick={() => { setFlow('login'); setCode(''); setError(null); setMessage(null) }}
              type="button"
            >
              Return to sign in
            </button>
          </form>
        )}

        {flow === 'recovery-request' && (
          <form
            className="login-form"
            onSubmit={(event) => void submitRecoveryRequest(event)}
            aria-busy={isSubmitting}
          >
            <div className="login-field">
              <label htmlFor="recovery-username">Username</label>
              <input
                autoCapitalize="none"
                autoComplete="username"
                id="recovery-username"
                maxLength={128}
                onChange={(event) => setUsername(event.target.value)}
                required
                value={username}
              />
            </div>
            {error && <p className="login-alert" role="alert">{error}</p>}
            <button className="login-submit" disabled={isSubmitting || secureTransportRequired} type="submit">
              {isSubmitting ? 'Requesting…' : 'Send recovery code'}
            </button>
            <button
              className="login-link"
              onClick={() => { setFlow('login'); setError(null); setMessage(null) }}
              type="button"
            >
              Return to sign in
            </button>
          </form>
        )}

        {flow === 'recovery-complete' && (
          <form
            className="login-form"
            onSubmit={(event) => void submitRecovery(event)}
            aria-busy={isSubmitting}
          >
            <div className="login-field">
              <label htmlFor="recovery-code">Email recovery code</label>
              <input
                autoComplete="one-time-code"
                autoFocus
                id="recovery-code"
                inputMode="numeric"
                maxLength={8}
                onChange={(event) => setCode(event.target.value.replace(/\D/g, '').slice(0, 8))}
                pattern="[0-9]{8}"
                required
                value={code}
              />
            </div>
            <div className="login-field">
              <label htmlFor="recovery-new-password">New password</label>
              <input
                autoComplete="new-password"
                id="recovery-new-password"
                minLength={12}
                maxLength={256}
                onChange={(event) => setNewPassword(event.target.value)}
                required
                type="password"
                value={newPassword}
              />
              <small>Use 12 to 256 characters.</small>
            </div>
            <div className="login-field">
              <label htmlFor="recovery-confirm-password">Confirm new password</label>
              <input
                autoComplete="new-password"
                id="recovery-confirm-password"
                minLength={12}
                maxLength={256}
                onChange={(event) => setConfirmPassword(event.target.value)}
                required
                type="password"
                value={confirmPassword}
              />
            </div>
            {error && <p className="login-alert" role="alert">{error}</p>}
            <button className="login-submit" disabled={isSubmitting || secureTransportRequired} type="submit">
              {isSubmitting ? 'Updating…' : 'Set new password'}
            </button>
            <button
              className="login-link"
              onClick={() => { setFlow('login'); setCode(''); setError(null); setMessage(null) }}
              type="button"
            >
              Return to sign in
            </button>
          </form>
        )}

        <p className="login-footnote">
          Sessions last up to 7 days. Email confirmation is required after 7 days when email delivery is enabled.
        </p>
      </section>
    </main>
  )
}
