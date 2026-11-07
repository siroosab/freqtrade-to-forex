import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState, type FormEvent } from 'react'
import { Link } from 'react-router-dom'
import {
  EMAIL_NOTIFICATION_EVENT_KEYS,
  getEmailNotificationSettings,
  getServerExecutionStatus,
  getSettings,
  saveEmailNotificationSettings,
  sendGmailSmtpTestEmail,
  type EmailNotificationEvent,
} from '../api/mockApi'
import { MarketCalendarPanel } from '../components/MarketCalendarPanel'
import { useUiStore } from '../store/useUiStore'

const emailEventDetails: Record<EmailNotificationEvent, { icon: string; title: string; description: string }> = {
  auto_trade_opened: {
    icon: '🟢',
    title: 'Automatic trade opened',
    description: 'Broker-confirmed fills, including pair, direction and order details.',
  },
  auto_trade_closed: {
    icon: '🏁',
    title: 'Automatic trade closed',
    description: 'Strategy exits and OANDA stop-loss, take-profit, or manual closures.',
  },
  auto_trade_failed: {
    icon: '⚠️',
    title: 'Trade blocked or not filled',
    description: 'Failed automatic entries/exits with the broker or risk-policy reason. Closed-market and holiday skips are never emailed.',
  },
  auto_side_rejected: {
    icon: '🧭',
    title: 'Auto side rejected a signal',
    description: 'An automatic entry was blocked because the latest confirmed H1 and H4 EMA 5 pivots did not approve its direction.',
  },
  auto_execution_error: {
    icon: '🚨',
    title: 'Automatic execution error',
    description: 'Unexpected errors that stop an automatic execution cycle (not market-closed pauses).',
  },
  auto_hyperopt_started: {
    icon: '🔬',
    title: 'Automatic Hyperopt started',
    description: 'When a scheduled optimization queue begins.',
  },
  auto_hyperopt_completed: {
    icon: '✅',
    title: 'Automatic Hyperopt finished',
    description: 'Queue completion status, including failures and the reason.',
  },
  manual_order_submitted: {
    icon: '🧾',
    title: 'Manual order submitted',
    description: 'Market and limit orders submitted from the dashboard.',
  },
  manual_order_failed: {
    icon: '⛔',
    title: 'Manual order rejected',
    description: 'Orders rejected by the broker, including the rejection reason.',
  },
  manual_trade_closed: {
    icon: '🔒',
    title: 'Manual trade closed',
    description: 'Dashboard or OANDA manual closes and broker-side stop-loss or take-profit closures.',
  },
}

function emptyEmailEvents(): Record<EmailNotificationEvent, boolean> {
  return {
    auto_trade_opened: false,
    auto_trade_closed: false,
    auto_trade_failed: false,
    auto_side_rejected: true,
    auto_execution_error: false,
    auto_hyperopt_started: false,
    auto_hyperopt_completed: false,
    manual_order_submitted: false,
    manual_order_failed: false,
    manual_trade_closed: false,
  }
}

export function SettingsPage() {
  const queryClient = useQueryClient()
  const { data } = useQuery({ queryKey: ['settings'], queryFn: getSettings })
  const emailSettingsQuery = useQuery({
    queryKey: ['email-notification-settings'],
    queryFn: getEmailNotificationSettings,
  })
  const executionStatus = useQuery({
    queryKey: ['server-execution-status'],
    queryFn: getServerExecutionStatus,
    refetchInterval: 15_000,
    retry: false,
  })
  const connectionState = useUiStore((state) => state.connectionState)
  const initialEmailForm = {
    enabled: emailSettingsQuery.data?.enabled ?? false,
    recipientEmail: emailSettingsQuery.data?.recipientEmail ?? '',
    smtpUsername: emailSettingsQuery.data?.smtpUsername ?? '',
    appPassword: '',
    clearAppPassword: false,
    events: emailSettingsQuery.data?.events ?? emptyEmailEvents(),
  }
  const [emailForm, setEmailForm] = useState<Partial<typeof initialEmailForm> | null>(null)
  const form = {
    ...initialEmailForm,
    ...emailForm,
    events: { ...initialEmailForm.events, ...emailForm?.events },
  }
  const saveEmailMutation = useMutation({
    mutationFn: saveEmailNotificationSettings,
    onSuccess: (settings) => {
      setEmailForm((current) => ({
        ...current,
        enabled: settings.enabled,
        recipientEmail: settings.recipientEmail,
        smtpUsername: settings.smtpUsername,
        appPassword: '',
        clearAppPassword: false,
        events: settings.events,
      }))
      queryClient.setQueryData(['email-notification-settings'], settings)
    },
  })
  const testEmailMutation = useMutation({ mutationFn: sendGmailSmtpTestEmail })

  const saveEmailSettings = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    saveEmailMutation.mutate(form)
  }

  const executionMode = executionStatus.data?.executionMode
    .replace('_', '-')
    .replace(/\b\w/g, (letter) => letter.toUpperCase())
  const isLiveConfiguration = executionStatus.data?.environment === 'live'
    || executionStatus.data?.executionMode === 'live'
  const monitorCards = [
    { label: 'Environment', value: executionStatus.data?.environment.toUpperCase() ?? 'Unavailable' },
    { label: 'Execution mode', value: executionMode ?? 'Unavailable' },
    { label: 'Broker', value: data?.broker ?? 'OANDA' },
    { label: 'Socket', value: connectionState },
  ]

  return (
    <>
      <header className="topbar">
        <div>
          <p className="eyebrow">CONTROL CENTER / SETTINGS</p>
          <h2>Settings and notifications</h2>
          <p className="settings-intro">Manage the server profile and choose which trading events arrive in your inbox.</p>
        </div>
        <span className={`status-pill ${connectionState === 'online' ? 'online' : 'neutral'}`}>{connectionState}</span>
      </header>

      <section className="panel page-panel">
        <div className="settings-section-heading">
          <div>
            <p className="eyebrow">Connection profile</p>
            <h3>Server execution configuration</h3>
          </div>
          <span className={`pill ${isLiveConfiguration ? 'negative' : 'positive'}`}>
            {executionStatus.isError
              ? 'Server status unavailable'
              : isLiveConfiguration
                ? 'Live configuration'
                : executionStatus.data
                  ? 'Practice configuration'
                  : 'Loading configuration'}
          </span>
        </div>
        <div className="settings-grid">
          <div className="field-block muted-block">
            <span>Server environment (read-only)</span>
            <strong>{executionStatus.data?.environment.toUpperCase() ?? 'Unavailable'}</strong>
            <small>
              {executionStatus.data
                ? `Source: ${executionStatus.data.environmentSource}`
                : executionStatus.isLoading
                  ? 'Loading server configuration...'
                  : 'Unable to read server configuration'}
            </small>
          </div>

          <div className="field-block muted-block">
            <span>Server execution mode (read-only)</span>
            <strong>{executionMode ?? 'Unavailable'}</strong>
            <small>
              {executionStatus.data
                ? `Source: ${executionStatus.data.executionModeSource}`
                : executionStatus.isLoading
                  ? 'Loading server configuration...'
                  : 'Unable to read server configuration'}
            </small>
          </div>
        </div>

        <div className="summary-grid">
          {monitorCards.map((card) => (
            <div key={card.label} className="summary-card">
              <span>{card.label}</span>
              <strong>{card.value}</strong>
            </div>
          ))}
        </div>
        <div className="settings-safety-note">
          <span className="setup-note-mark">!</span>
          <div>
            <strong>Read-only server configuration</strong>
            <p>These values are resolved from the backend environment and configuration file. This screen does not change the bot's execution mode.</p>
          </div>
        </div>
        <Link to="/setup" className="secondary-action">Open setup and service controls</Link>
      </section>

      <section className="panel page-panel email-notification-panel">
        <div className="settings-section-heading">
          <div>
            <p className="eyebrow">📬 GMAIL SMTP</p>
            <h3>Email delivery settings</h3>
            <p className="settings-intro">Connect Gmail securely and choose which Forex events arrive in your inbox.</p>
          </div>
          <span className={`pill ${emailSettingsQuery.data?.appPasswordConfigured ? 'positive' : 'neutral'}`}>
            {emailSettingsQuery.isLoading
              ? 'Loading'
              : emailSettingsQuery.data?.appPasswordConfigured
                ? '🔐 App Password saved'
                : '⚪ Not connected'}
          </span>
        </div>

        {emailSettingsQuery.isError && (
          <p className="email-feedback error" role="alert">Email notification settings could not be loaded. Refresh the page or check the server.</p>
        )}

        <form className="email-settings-form" onSubmit={saveEmailSettings}>
          <div className="email-connection-grid">
            <label className="field-block">
              <span>📨 Recipient email</span>
              <input
                autoComplete="email"
                onChange={(event) => setEmailForm((current) => ({ ...current, recipientEmail: event.target.value }))}
                placeholder="you@example.com"
                required
                type="email"
                value={form.recipientEmail}
              />
              <small>Notifications are delivered to this address.</small>
            </label>
            <label className="field-block">
              <span>📧 Gmail account</span>
              <input
                autoComplete="off"
                onChange={(event) => setEmailForm((current) => ({ ...current, smtpUsername: event.target.value }))}
                placeholder="your-account@gmail.com"
                required
                type="email"
                value={form.smtpUsername}
              />
              <small>This Gmail address signs in to Gmail SMTP and appears as the sender.</small>
            </label>
          </div>

          <div className="email-smtp-summary" aria-label="Gmail SMTP connection details">
            <div>
              <span>🌐 SMTP server</span>
              <strong>{emailSettingsQuery.data?.smtpHost ?? 'smtp.gmail.com'}</strong>
            </div>
            <div>
              <span>🔒 Port and encryption</span>
              <strong>{emailSettingsQuery.data?.smtpPort ?? 587} · STARTTLS</strong>
            </div>
          </div>

          <label className="field-block email-app-password">
            <span>🔑 Gmail App Password</span>
            <input
              autoComplete="new-password"
              onChange={(event) => setEmailForm((current) => ({ ...current, appPassword: event.target.value, clearAppPassword: false }))}
              placeholder={emailSettingsQuery.data?.appPasswordConfigured ? 'Saved securely — enter a new App Password to replace it' : '16-character App Password'}
              type="password"
              value={form.appPassword}
            />
            <small>
              {emailSettingsQuery.data?.appPasswordConfigured
                ? 'The saved App Password is never shown again. Leave blank to keep using it.'
                : 'Create a Google App Password and paste it here. It is stored on the server and never sent back to this page.'}
            </small>
          </label>
          {emailSettingsQuery.data?.appPasswordConfigured && (
            <button
              className="email-remove-password"
              disabled={saveEmailMutation.isPending}
              onClick={() => saveEmailMutation.mutate({
                ...form,
                enabled: false,
                appPassword: '',
                clearAppPassword: true,
              })}
              type="button"
            >
              🗑️ Remove saved App Password and disable email
            </button>
          )}

          <label className="email-enable-toggle">
            <input
              checked={form.enabled}
              onChange={(event) => setEmailForm((current) => ({ ...current, enabled: event.target.checked }))}
              type="checkbox"
            />
            <span>
              <strong>Enable email notifications</strong>
              <small>Only the event types selected below will send emails.</small>
            </span>
            <span className={`email-toggle-state ${form.enabled ? 'active' : ''}`}>
              {form.enabled ? 'ON' : 'OFF'}
            </span>
          </label>

          <div className="email-action-row">
            <button
              className="secondary-action"
              disabled={testEmailMutation.isPending || !form.recipientEmail || !form.smtpUsername}
              onClick={() => testEmailMutation.mutate({
                recipientEmail: form.recipientEmail,
                smtpUsername: form.smtpUsername,
                appPassword: form.appPassword,
              })}
              type="button"
            >
              {testEmailMutation.isPending ? '⏳ Sending test…' : '🧪 Test Gmail SMTP'}
            </button>
            <button className="primary-action" disabled={saveEmailMutation.isPending} type="submit">
              {saveEmailMutation.isPending ? '⏳ Saving…' : '💾 Save notification settings'}
            </button>
          </div>

          {saveEmailMutation.isError && (
            <p className="email-feedback error" role="alert">{saveEmailMutation.error.message}</p>
          )}
          {saveEmailMutation.isSuccess && (
            <p className="email-feedback success" role="status">✅ Notification settings saved on the server.</p>
          )}
          {testEmailMutation.isError && (
            <p className="email-feedback error" role="alert">{testEmailMutation.error.message}</p>
          )}
          {testEmailMutation.isSuccess && (
            <p className="email-feedback success" role="status">✅ Test email sent using Gmail SMTP.</p>
          )}
        </form>

        <div className="email-events-heading">
          <div>
            <p className="eyebrow">🔔 EVENT SUBSCRIPTIONS</p>
            <h3>Choose what reaches your inbox</h3>
          </div>
          <span className="email-events-count">
            {EMAIL_NOTIFICATION_EVENT_KEYS.filter((eventType) => form.events[eventType]).length} selected
          </span>
        </div>
        <div className="email-event-grid">
          {EMAIL_NOTIFICATION_EVENT_KEYS.map((eventType) => {
            const event = emailEventDetails[eventType]
            return (
              <label className={`email-event-card ${form.events[eventType] ? 'selected' : ''}`} key={eventType}>
                <input
                  checked={form.events[eventType]}
                  onChange={(change) => setEmailForm((current) => ({
                    ...current,
                    events: { ...(current?.events ?? initialEmailForm.events), [eventType]: change.target.checked },
                  }))}
                  type="checkbox"
                />
                <span className="email-event-icon" aria-hidden="true">{event.icon}</span>
                <span className="email-event-copy">
                  <strong>{event.title}</strong>
                  <small>{event.description}</small>
                </span>
                <span className="email-event-check" aria-hidden="true">{form.events[eventType] ? '✓' : '+'}</span>
              </label>
            )
          })}
        </div>

        <div className="email-provider-note">
          <span aria-hidden="true">🛡️</span>
          <p>
            Gmail SMTP uses encrypted STARTTLS. Your App Password stays on the server;
            <a href="https://myaccount.google.com/apppasswords" rel="noreferrer" target="_blank"> create or manage a Google App Password ↗</a>.
          </p>
        </div>
      </section>

      <MarketCalendarPanel />
    </>
  )
}
