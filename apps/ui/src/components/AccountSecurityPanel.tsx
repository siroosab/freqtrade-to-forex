import { useState, type FormEvent } from 'react'
import { useNavigate } from 'react-router-dom'
import { changeAccountPassword } from '../api/mockApi'

export function AccountSecurityPanel() {
  const navigate = useNavigate()
  const [currentPassword, setCurrentPassword] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [isSubmitting, setIsSubmitting] = useState(false)

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    setError(null)
    if (newPassword !== confirmPassword) {
      setError('The new passwords do not match.')
      return
    }
    setIsSubmitting(true)
    try {
      await changeAccountPassword(currentPassword, newPassword)
      navigate('/login', {
        replace: true,
        state: { logoutWarning: 'Password changed. Sign in again with your new password.' },
      })
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Password change failed')
    } finally {
      setIsSubmitting(false)
    }
  }

  return (
    <section className="account-security-panel" aria-labelledby="account-security-title">
      <div className="account-security-heading">
        <div>
          <p className="setup-kicker">ACCOUNT SECURITY</p>
          <h2 id="account-security-title">Change your password</h2>
        </div>
        <span aria-hidden="true">7 DAYS</span>
      </div>
      <p className="account-security-copy">
        Sessions stay signed in for up to 7 days. Changing your password signs out all active sessions.
      </p>
      <form className="account-security-form" onSubmit={(event) => void submit(event)} aria-busy={isSubmitting}>
        <label className="field-block">
          <span>Current password</span>
          <input
            autoComplete="current-password"
            maxLength={1024}
            onChange={(event) => setCurrentPassword(event.target.value)}
            required
            type="password"
            value={currentPassword}
          />
        </label>
        <label className="field-block">
          <span>New password</span>
          <input
            autoComplete="new-password"
            minLength={12}
            maxLength={256}
            onChange={(event) => setNewPassword(event.target.value)}
            required
            type="password"
            value={newPassword}
          />
          <small>Use 12 to 256 characters.</small>
        </label>
        <label className="field-block">
          <span>Confirm new password</span>
          <input
            autoComplete="new-password"
            minLength={12}
            maxLength={256}
            onChange={(event) => setConfirmPassword(event.target.value)}
            required
            type="password"
            value={confirmPassword}
          />
        </label>
        {error && <p className="login-alert" role="alert">{error}</p>}
        <button className="account-security-submit" disabled={isSubmitting} type="submit">
          {isSubmitting ? 'Updating password…' : 'Update password'}
        </button>
      </form>
    </section>
  )
}
