import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState, type ChangeEvent } from 'react'
import {
  getMarketCalendar,
  MarketCalendarRequestError,
  resetMarketCalendar,
  submitMarketCalendar,
  type MarketCalendarSummary,
} from '../api/mockApi'

const CHATGPT_PROMPT = `You are preparing a market-hours calendar for an automated forex bot that trades on an OANDA UK account.

1. Open and read these two pages completely:
   - https://www.oanda.com/uk-en/trading/hours-of-operation/
   - https://www.oanda.com/uk-en/trading/holiday-trading-hours/
2. Return ONE JSON object and nothing else: no Markdown, no comments, no trailing commas.
3. Use exactly this structure:

{
  "schemaVersion": 1,
  "source": "OANDA UK",
  "generatedAt": "YYYY-MM-DD",
  "validFrom": "YYYY-01-01",
  "validUntil": "YYYY-12-31",
  "closuresTimezone": "America/New_York",
  "weekly": {
    "forex":     { "timezone": "America/New_York", "days": ["Sun","Mon","Tue","Wed","Thu"], "open": "17:05", "close": "16:59" },
    "metals":    { "timezone": "America/New_York", "days": ["Sun","Mon","Tue","Wed","Thu"], "open": "18:05", "close": "16:59" },
    "forex_try": { "timezone": "Europe/Berlin",    "days": ["Mon","Tue","Wed","Thu","Fri"], "open": "08:00", "close": "17:00" }
  },
  "closures": [
    { "group": "forex", "name": "Christmas Day", "start": "YYYY-12-24T16:59", "end": "YYYY-12-25T17:05" }
  ]
}

Rules:
- "weekly" describes the regular sessions. A session starts at "open" on each listed day and ends at the next "close" (the next day when close is earlier than open). Only "forex" is mandatory; add "metals" and "forex_try" when the pages describe them.
- "closures" lists every holiday closure, early close and late open for the year, as a closed interval. Use "group": "forex", "metals", "forex_try" or "all" (when every group is affected).
- "start" is when trading stops and "end" is when it resumes. For an early close at 13:00 with a normal reopen, start = 13:00 and end = the next normal open. For a full-day closure, start = the normal close before it and end = the next normal open.
- All closure times are Eastern Time (America/New_York), formatted YYYY-MM-DDTHH:MM, matching the holiday page.
- If the page says an instrument group reopens without a time, use 17:05 for forex and 18:05 for metals.
- Cover the whole calendar year and any dates listed for the following January 1st.
- Set "validUntil" to the last day of the year covered.
- Do not invent dates. If something is unclear, omit it.`

function errorIssues(error: unknown): string[] {
  if (error instanceof MarketCalendarRequestError) return error.issues
  return [error instanceof Error ? error.message : 'Unexpected error']
}

const statusPill: Record<MarketCalendarSummary['status'], { className: string; label: string }> = {
  built_in: { className: 'neutral', label: '⚪ Built-in schedule' },
  active: { className: 'positive', label: '🟢 Calendar active' },
  expiring: { className: 'neutral', label: '🟡 Expiring soon' },
  expired: { className: 'negative', label: '🔴 Calendar expired' },
}

export function MarketCalendarPanel() {
  const queryClient = useQueryClient()
  const [content, setContent] = useState('')
  const [fileName, setFileName] = useState<string | null>(null)
  const [copied, setCopied] = useState(false)
  const [uploadError, setUploadError] = useState<string[]>([])
  const calendarQuery = useQuery({ queryKey: ['market-calendar'], queryFn: getMarketCalendar, retry: false })
  const validateMutation = useMutation({
    mutationFn: () => submitMarketCalendar(content, true),
  })
  const saveMutation = useMutation({
    mutationFn: () => submitMarketCalendar(content, false),
    onSuccess: (summary) => {
      queryClient.setQueryData(['market-calendar'], summary)
      void queryClient.invalidateQueries({ queryKey: ['market-status'] })
      setContent('')
      setFileName(null)
      validateMutation.reset()
    },
  })
  const resetMutation = useMutation({
    mutationFn: resetMarketCalendar,
    onSuccess: (summary) => {
      queryClient.setQueryData(['market-calendar'], summary)
      void queryClient.invalidateQueries({ queryKey: ['market-status'] })
    },
  })

  const summary = calendarQuery.data
  const pill = summary ? statusPill[summary.status] : null
  const document = summary?.calendar
  const busy = validateMutation.isPending || saveMutation.isPending

  const readFile = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0]
    event.target.value = ''
    if (!file) return
    saveMutation.reset()
    validateMutation.reset()
    if (file.size > 256 * 1024) {
      setFileName(null)
      setContent('')
      setUploadError(['The file is larger than 256 KB. Upload only the JSON calendar.'])
      return
    }
    setUploadError([])
    setContent(await file.text())
    setFileName(file.name)
  }
  const copyPrompt = async () => {
    try {
      await navigator.clipboard.writeText(CHATGPT_PROMPT)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 2000)
    } catch {
      setCopied(false)
    }
  }

  const validationIssues = validateMutation.isError ? errorIssues(validateMutation.error) : saveMutation.isError ? errorIssues(saveMutation.error) : []

  return (
    <section className="panel page-panel market-calendar-panel">
      <div className="settings-section-heading">
        <div>
          <p className="eyebrow">🗓️ OANDA TRADING HOURS</p>
          <h3>Market hours &amp; holiday calendar</h3>
          <p className="settings-intro">
            Weekly sessions, holiday closures and early closes used by the dashboard, the automatic
            executor and the protections. Refresh it once a year.
          </p>
        </div>
        {pill && <span className={`pill ${pill.className}`}>{pill.label}</span>}
      </div>

      {calendarQuery.isError && (
        <p className="email-feedback error" role="alert">
          The calendar could not be loaded: {errorIssues(calendarQuery.error).join('; ')}
        </p>
      )}
      {summary && <p className="settings-intro">{summary.message}</p>}
      {summary?.warnings.map((warning) => (
        <p className="email-feedback error" key={warning} role="status">⚠️ {warning}</p>
      ))}

      <details className="market-calendar-details">
        <summary>📋 Stored calendar{summary && summary.status !== 'built_in' ? ` (${summary.closureCount} closures, valid until ${summary.validUntil})` : ''}</summary>
        {document ? (
          <div className="market-calendar-stored">
            <p>
              Source: {document.source} · generated {document.generatedAt ?? 'n/a'} · valid {document.validFrom ?? '…'} to {document.validUntil}
              {summary?.uploadedAt ? ` · uploaded ${new Date(summary.uploadedAt).toLocaleString()}` : ''}
            </p>
            <table>
              <thead><tr><th>Group</th><th>Days</th><th>Open</th><th>Close</th><th>Time zone</th></tr></thead>
              <tbody>
                {Object.entries(document.weekly).map(([group, rule]) => (
                  <tr key={group}><td>{group}</td><td>{rule.days.join(', ')}</td><td>{rule.open}</td><td>{rule.close}</td><td>{rule.timezone}</td></tr>
                ))}
              </tbody>
            </table>
            <table>
              <thead><tr><th>Group</th><th>Closure</th><th>Stops ({document.closuresTimezone})</th><th>Resumes</th></tr></thead>
              <tbody>
                {document.closures.length === 0 && <tr><td colSpan={4}>No holiday closures.</td></tr>}
                {document.closures.map((item) => (
                  <tr key={`${item.group}-${item.start}-${item.end}`}><td>{item.group}</td><td>{item.name}</td><td>{item.start.replace('T', ' ')}</td><td>{item.end.replace('T', ' ')}</td></tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <p>No OANDA calendar has been uploaded. Only the built-in weekly Sunday–Friday session is enforced, and holidays are detected through OANDA's live tradeable flag.</p>
        )}
      </details>

      <div className="market-calendar-upload">
        <label className="field-block">
          <span>📁 Upload the JSON file</span>
          <input accept=".json,application/json,text/plain" onChange={readFile} type="file" />
          {fileName && <small>Loaded {fileName}</small>}
        </label>
        <label className="field-block">
          <span>📋 …or paste the JSON from ChatGPT</span>
          <textarea
            onChange={(event) => {
              setContent(event.target.value)
              setFileName(null)
              setUploadError([])
              validateMutation.reset()
              saveMutation.reset()
            }}
            placeholder='{"schemaVersion": 1, ...}'
            rows={8}
            spellCheck={false}
            value={content}
          />
        </label>
        <div className="email-action-row">
          <button className="secondary-action" disabled={busy || !content.trim()} onClick={() => validateMutation.mutate()} type="button">
            {validateMutation.isPending ? '⏳ Checking…' : '🧪 Validate only'}
          </button>
          <button className="primary-action" disabled={busy || !content.trim()} onClick={() => saveMutation.mutate()} type="button">
            {saveMutation.isPending ? '⏳ Saving…' : '💾 Validate & save calendar'}
          </button>
          {summary && summary.status !== 'built_in' && (
            <button className="secondary-action" disabled={resetMutation.isPending} onClick={() => { if (window.confirm('Remove the uploaded calendar and return to the built-in schedule?')) resetMutation.mutate() }} type="button">
              🗑️ Remove calendar
            </button>
          )}
        </div>
        {[...uploadError, ...validationIssues].length > 0 && (
          <div className="email-feedback error" role="alert">
            <strong>The calendar was not saved. The previous calendar is still in use.</strong>
            <ul>{[...uploadError, ...validationIssues].map((issue) => <li key={issue}>{issue}</li>)}</ul>
          </div>
        )}
        {validateMutation.isSuccess && (
          <div className="email-feedback success" role="status">
            ✅ The JSON is valid ({validateMutation.data.closureCount} closures, valid until {validateMutation.data.validUntil}). Click save to apply it.
            {validateMutation.data.warnings.map((warning) => <div key={warning}>⚠️ {warning}</div>)}
          </div>
        )}
        {saveMutation.isSuccess && <p className="email-feedback success" role="status">✅ Calendar saved and applied.</p>}
        {resetMutation.isError && <p className="email-feedback error" role="alert">{errorIssues(resetMutation.error).join('; ')}</p>}
      </div>

      <details className="market-calendar-details">
        <summary>📖 How to get the calendar from ChatGPT (English guide &amp; prompt)</summary>
        <div className="market-calendar-guide">
          <ol>
            <li>Once a year (for example early January), open ChatGPT with browsing enabled.</li>
            <li>Copy the prompt below and send it. ChatGPT reads the two OANDA UK pages and answers with a JSON object.</li>
            <li>Copy the answer (or save it as a <code>.json</code> file) and paste or upload it above.</li>
            <li>Click <strong>Validate only</strong>. Fix any listed problem by replying to ChatGPT with the error text, then validate again.</li>
            <li>Click <strong>Validate &amp; save</strong>. An invalid file is never saved, and the previous calendar stays active.</li>
            <li>Spot-check a few holiday dates against OANDA's holiday page; ChatGPT can make mistakes.</li>
          </ol>
          <div className="email-action-row">
            <button className="secondary-action" onClick={copyPrompt} type="button">{copied ? '✅ Copied' : '📋 Copy prompt'}</button>
          </div>
          <pre className="market-calendar-prompt">{CHATGPT_PROMPT}</pre>
        </div>
      </details>
    </section>
  )
}
