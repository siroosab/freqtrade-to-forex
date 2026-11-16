import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import {
  getAutoHyperoptSchedule,
  saveAutoHyperoptSchedule,
  type AutoHyperoptPair,
  type AutoHyperoptResult,
  type AutoHyperoptSchedule,
} from '../api/mockApi'
import { useUiStore } from '../store/useUiStore'

const WEEKDAYS = [
  { value: 0, label: 'Monday', short: 'Mon' },
  { value: 1, label: 'Tuesday', short: 'Tue' },
  { value: 2, label: 'Wednesday', short: 'Wed' },
  { value: 3, label: 'Thursday', short: 'Thu' },
  { value: 4, label: 'Friday', short: 'Fri' },
  { value: 5, label: 'Saturday', short: 'Sat' },
  { value: 6, label: 'Sunday', short: 'Sun' },
]

type ScheduleDraft = {
  enabled: boolean
  weekdays: number[]
  time: string
  approvalMode: 'automatic' | 'manual'
  workers: number
  pairs: string[]
}

function pairKey(item: AutoHyperoptPair): string {
  return `${item.pair}|${item.timeframe}|${item.strategyClass}`
}

function normalizeInstrumentPair(pair: string): string {
  return pair.trim().toUpperCase().replace(/_/g, '/')
}

function scheduleDraft(schedule: AutoHyperoptSchedule): ScheduleDraft {
  return {
    enabled: schedule.enabled,
    weekdays: schedule.weekdays,
    time: schedule.time,
    approvalMode: schedule.approvalMode ?? 'automatic',
    workers: schedule.workers,
    pairs: schedule.pairs.map(pairKey),
  }
}

function relativeTime(value: string | null | undefined): string {
  if (!value) return 'No run yet'
  const elapsed = Math.max(0, Date.now() - new Date(value).getTime())
  if (!Number.isFinite(elapsed)) return 'Time unavailable'
  const minutes = Math.floor(elapsed / 60_000)
  if (minutes < 1) return 'Just now'
  if (minutes < 60) return `${minutes}m ago`
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return `${hours}h ago`
  return `${Math.floor(hours / 24)}d ago`
}

function formatServerDateTime(value: string | null | undefined): string {
  if (!value) return 'Unavailable'
  const match = value.match(/^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})(?::(\d{2}))?(?:\.\d+)?(Z|[+-]\d{2}:\d{2})$/)
  if (!match) return 'Unavailable'
  const [, date, time, seconds = '00', offset] = match
  const zone = offset === 'Z' ? 'UTC+00:00' : `UTC${offset}`
  return `${date} ${time}:${seconds} ${zone}`
}

function formatBrowserDateTime(value: string | null | undefined): string {
  if (!value || Number.isNaN(new Date(value).getTime())) return 'Unavailable'
  return new Date(value).toLocaleString(undefined, {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
    second: '2-digit',
    timeZoneName: 'short',
  })
}

function nextRunLabel(schedule: AutoHyperoptSchedule): string {
  if (schedule.scheduler.nextRunAt) {
    return formatServerDateTime(schedule.scheduler.nextRunAt)
  }
  if (!schedule.enabled) return 'Schedule is paused'
  if (schedule.weekdays.length === 0) return 'Select at least one weekday'
  if (schedule.pairs.length === 0) return 'Select at least one approved pair'
  return 'The API did not return a next-run time'
}

function schedulerWindowLabel(schedule: AutoHyperoptSchedule): string {
  if (!schedule.enabled) return 'Schedule disabled'
  if (
    schedule.scheduler.lastTriggeredDate
    && schedule.scheduler.lastTriggeredDate === schedule.scheduler.serverNow?.slice(0, 10)
  ) {
    return 'Already triggered today'
  }
  return schedule.scheduler.scheduleDue ? 'Start time reached' : 'Waiting for selected day/time'
}

function queueLaunchLabel(
  launchStatus: AutoHyperoptSchedule['queue']['launchStatus'],
): string {
  switch (launchStatus) {
    case 'preparing':
      return 'Preparing Hyperopt inputs'
    case 'submitting':
      return 'Sending Hyperopt start request'
    case 'started':
      return 'Hyperopt started'
    case 'failed':
      return 'Hyperopt start failed'
    default:
      return 'Waiting for the first Hyperopt start request'
  }
}

function resultLabel(result: AutoHyperoptResult | null | undefined): string {
  if (!result) return 'No Hyperopt history'
  if (result.status === 'running') return 'Hyperopt in progress'
  if (result.status === 'failed') return 'Hyperopt failed'
  if (result.status === 'stopped') return 'Hyperopt stopped'
  if (result.status === 'interrupted') return 'Interrupted by server restart'
  return 'Hyperopt completed'
}

export function AutoHyperoptPage() {
  const queryClient = useQueryClient()
  const setupInstruments = useUiStore((state) => state.selectedInstruments)
  const scheduleQuery = useQuery({
    queryKey: ['auto-hyperopt-schedule'],
    queryFn: getAutoHyperoptSchedule,
    refetchInterval: (query) => ['queued', 'running'].includes(query.state.data?.queue.status ?? '')
      ? 1500
      : 5000,
  })
  const [draft, setDraft] = useState<ScheduleDraft | null>(null)
  const activeQueue = scheduleQuery.data?.queue.status === 'running'
    || scheduleQuery.data?.queue.status === 'queued'
  const currentDraft = draft ?? (scheduleQuery.data ? scheduleDraft(scheduleQuery.data) : null)
  const currentEnabled = currentDraft?.enabled ?? false
  const currentWeekdays = currentDraft?.weekdays ?? [0, 3]
  const currentTime = currentDraft?.time ?? '12:00'
  const currentApprovalMode = currentDraft?.approvalMode ?? 'automatic'
  const currentWorkers = currentDraft?.workers ?? scheduleQuery.data?.availableWorkers ?? 1
  const currentSelectedPairs = currentDraft?.pairs ?? []

  const approvedPairs = scheduleQuery.data?.availablePairs ?? []
  const setupInstrumentSet = new Set(setupInstruments.map(normalizeInstrumentPair))
  const sortedApprovedPairs = [...approvedPairs].sort((left, right) => (
    Number(setupInstrumentSet.has(normalizeInstrumentPair(right.pair)))
    - Number(setupInstrumentSet.has(normalizeInstrumentPair(left.pair)))
  ))
  const selectedPairDetails = currentSelectedPairs.flatMap((key) => {
    const item = approvedPairs.find((candidate) => pairKey(candidate) === key)
    return item ? [{ pair: item.pair, timeframe: item.timeframe, strategyClass: item.strategyClass }] : []
  })

  const saveMutation = useMutation({
    mutationFn: saveAutoHyperoptSchedule,
    onSuccess: async (savedSchedule) => {
      setDraft(scheduleDraft(savedSchedule))
      await queryClient.invalidateQueries({ queryKey: ['auto-hyperopt-schedule'] })
    },
  })

  const toggleWeekday = (day: number) => {
    setDraft((current) => {
      const base = current ?? currentDraft ?? {
        enabled: false,
        weekdays: [0, 3],
        time: '12:00',
        approvalMode: 'automatic',
        workers: scheduleQuery.data?.availableWorkers ?? 1,
        pairs: [],
      }
      const currentDays = base.weekdays
      return {
        ...base,
        weekdays: currentDays.includes(day)
          ? currentDays.filter((value) => value !== day)
          : [...currentDays, day].sort((left, right) => left - right),
      }
    })
  }

  const togglePair = (item: AutoHyperoptPair) => {
    const key = pairKey(item)
    setDraft((current) => {
      const base = current ?? currentDraft ?? {
        enabled: false,
        weekdays: [0, 3],
        time: '12:00',
        approvalMode: 'automatic',
        workers: scheduleQuery.data?.availableWorkers ?? 1,
        pairs: [],
      }
      const currentPairs = base.pairs
      return {
        ...base,
        pairs: currentPairs.includes(key)
          ? currentPairs.filter((value) => value !== key)
          : [...currentPairs, key],
      }
    })
  }

  const saveSchedule = () => {
    saveMutation.mutate({
      enabled: currentEnabled,
      weekdays: currentWeekdays,
      time: currentTime,
      approvalMode: currentApprovalMode,
      workers: currentWorkers,
      pairs: selectedPairDetails,
    })
  }

  const schedule = scheduleQuery.data
  const queue = schedule?.queue
  const daysLabel = currentWeekdays.length
    ? WEEKDAYS.filter((day) => currentWeekdays.includes(day.value)).map((day) => day.short).join(', ')
    : 'No days selected'

  return (
    <>
      <header className="topbar">
        <div>
          <p className="eyebrow">AUTOMATED STRATEGY RESEARCH</p>
          <h2>Scheduled Hyperopt queue</h2>
        </div>
        <span className={`pill ${schedule?.enabled ? 'positive' : 'neutral'}`}>
          {schedule?.enabled ? 'Schedule enabled' : 'Schedule paused'}
        </span>
      </header>

      {scheduleQuery.isPending && (
        <section className="panel auto-hyperopt-empty"><p>Loading approved strategies and schedule…</p></section>
      )}
      {scheduleQuery.isError && (
        <section className="panel auto-hyperopt-empty" role="alert">
          <p>Automatic Hyperopt schedule unavailable: {scheduleQuery.error.message}</p>
        </section>
      )}

      {schedule && (
        <>
          {activeQueue && (
            <section className="auto-hyperopt-running" role="status" aria-live="polite">
              <span className="auto-hyperopt-pulse" />
              <div>
                <strong>
                  {queue?.launchStatus === 'started'
                    ? 'Hyperopt is running'
                    : queue?.launchStatus === 'failed'
                      ? 'Hyperopt could not start'
                    : queue?.status === 'queued'
                      ? 'Automatic Hyperopt queue was triggered'
                      : 'Automatic Hyperopt is preparing'}
                  {queue?.activePair ? ` · ${queue.activePair}` : ''}
                </strong>
                <p>
                  {queueLaunchLabel(queue?.launchStatus)} · pair {queue?.position ?? 0} of {queue?.total ?? 0}.
                  {queue?.hyperoptStartedAt
                    ? ` Started at ${formatServerDateTime(queue.hyperoptStartedAt)}.`
                    : queue?.launchRequestedAt
                      ? ` Start request sent at ${formatServerDateTime(queue.launchRequestedAt)}.`
                      : ''}
                  {' '}The next pair starts only after this Hyperopt finishes. Manual Hyperopt and Backtests are locked while the queue is active.
                </p>
              </div>
            </section>
          )}

          <section className="summary-grid auto-hyperopt-summary">
            <article className="summary-card auto-hyperopt-summary-card auto-hyperopt-summary-card--pairs">
              <span>💱 Selected instruments</span>
              <strong>{selectedPairDetails.length}</strong>
            </article>
            <article className="summary-card auto-hyperopt-summary-card auto-hyperopt-summary-card--days">
              <span>📆 Weekly schedule</span>
              <strong>{daysLabel}</strong>
            </article>
            <article className="summary-card auto-hyperopt-summary-card auto-hyperopt-summary-card--time">
              <span>🕒 Queue start</span>
              <strong>{currentTime}</strong>
              <small>
                🌐 {schedule.scheduler.serverTimezone ?? 'Server local time'}
              </small>
            </article>
            <article className="summary-card auto-hyperopt-summary-card auto-hyperopt-summary-card--queue">
              <span>📦 Last queue</span>
              <strong>{queue?.status ?? 'idle'}</strong>
            </article>
          </section>

          <section className="panel auto-hyperopt-diagnostics" aria-live="polite">
            <div className="auto-hyperopt-diagnostics-heading">
              <p className="eyebrow">Scheduler diagnostics</p>
              <h3>🔎 Scheduler health</h3>
            </div>
            <div className={`auto-hyperopt-diagnostic-card ${schedule.scheduler.running ? 'is-positive' : 'is-warning'}`}>
              <span><span aria-hidden="true">⚙️</span> Scheduler</span>
              <strong>{schedule.scheduler.running ? 'Running' : 'Not running'}</strong>
            </div>
            <div className="auto-hyperopt-diagnostic-card is-blue">
              <span><span aria-hidden="true">🕰️</span> Server clock</span>
              <strong>{formatServerDateTime(schedule.scheduler.serverNow)}</strong>
            </div>
            <div className="auto-hyperopt-diagnostic-card is-violet">
              <span><span aria-hidden="true">📅</span> Today’s schedule</span>
              <strong>{schedulerWindowLabel(schedule)}</strong>
            </div>
            <div className="auto-hyperopt-diagnostic-card is-cyan">
              <span><span aria-hidden="true">⏭️</span> Next scheduled run</span>
              <strong>{nextRunLabel(schedule)}</strong>
            </div>
            <div className="auto-hyperopt-diagnostic-card is-slate">
              <span><span aria-hidden="true">🔄</span> Last scheduler check</span>
              <strong>{formatServerDateTime(schedule.scheduler.lastCheckedAt)}</strong>
            </div>
            <div className="auto-hyperopt-diagnostic-card is-green">
              <span><span aria-hidden="true">🚀</span> Last Hyperopt start</span>
              <strong>
                {queue?.hyperoptStartedAt
                  ? `${queue.activePair ?? 'Pair'} · ${formatServerDateTime(queue.hyperoptStartedAt)}`
                  : 'No start recorded'}
              </strong>
            </div>
            <div className={`auto-hyperopt-diagnostic-card ${queue?.launchStatus === 'failed' ? 'is-warning' : 'is-amber'}`}>
              <span><span aria-hidden="true">📡</span> Start command</span>
              <strong>
                {queue?.launchStatus === 'failed'
                  ? `Failed · ${queue.launchError ?? 'see API log'}`
                  : queueLaunchLabel(queue?.launchStatus)}
              </strong>
            </div>
            <p className="auto-hyperopt-diagnostic-reason">
              {schedule.scheduler.lastDecision ?? 'Waiting for the scheduler status.'}
            </p>
          </section>

          <section className="panel auto-hyperopt-schedule-panel">
            <div className="panel-header">
              <div>
                <p className="eyebrow">01 · 🗓️ Schedule</p>
                <h3>Choose when the queue starts</h3>
              </div>
              <label className="auto-hyperopt-enable">
                <input
                  type="checkbox"
                  checked={currentEnabled}
                  onChange={(event) => setDraft((current) => ({
                    ...(current ?? currentDraft ?? {
                      enabled: false,
                      weekdays: [0, 3],
                      time: '12:00',
                      approvalMode: 'automatic',
                      workers: schedule?.availableWorkers ?? 1,
                      pairs: [],
                    }),
                    enabled: event.target.checked,
                  }))}
                  disabled={activeQueue}
                />
                <span>{currentEnabled ? 'Enabled' : 'Paused'}</span>
              </label>
            </div>

            <div className="auto-hyperopt-settings">
              <div className="auto-hyperopt-days">
                <span className="auto-hyperopt-field-label">Run on these weekdays</span>
                <div className="weekday-picker">
                  {WEEKDAYS.map((day) => (
                    <label className="weekday-option" key={day.value}>
                      <input
                        type="checkbox"
                        checked={currentWeekdays.includes(day.value)}
                        onChange={() => toggleWeekday(day.value)}
                        disabled={activeQueue}
                      />
                      <span>{day.label}</span>
                    </label>
                  ))}
                </div>
              </div>
              <label className="auto-hyperopt-time">
                <span className="auto-hyperopt-field-label">🕒 Queue start time</span>
                <input
                  type="time"
                  value={currentTime}
                  onChange={(event) => setDraft((current) => ({
                    ...(current ?? currentDraft ?? {
                      enabled: false,
                      weekdays: [0, 3],
                      time: '12:00',
                      approvalMode: 'automatic',
                      workers: schedule?.availableWorkers ?? 1,
                      pairs: [],
                    }),
                    time: event.target.value,
                  }))}
                  disabled={activeQueue}
                />
                <small>
                  🌐 {schedule.scheduler.serverTimezone ?? 'Server local time'} · API clock: {formatServerDateTime(schedule.scheduler.serverNow)}
                  <br />
                  💻 Your local clock: {formatBrowserDateTime(schedule.scheduler.serverNow)}. This schedule follows server time.
                </small>
              </label>
              <label className="auto-hyperopt-time">
                <span className="auto-hyperopt-field-label">🧠 CPU worker processes</span>
                <select
                  value={currentWorkers}
                  onChange={(event) => setDraft((current) => ({
                    ...(current ?? currentDraft ?? {
                      enabled: false,
                      weekdays: [0, 3],
                      time: '12:00',
                      approvalMode: 'automatic',
                      workers: schedule?.availableWorkers ?? 1,
                      pairs: [],
                    }),
                    workers: Number(event.target.value),
                  }))}
                  disabled={activeQueue}
                >
                  {Array.from({ length: schedule?.availableWorkers ?? 1 }, (_, index) => index + 1).map((count) => (
                    <option key={count} value={count}>{count}</option>
                  ))}
                </select>
                <small>
                  Available to Hyperopt: {schedule?.availableWorkers ?? 1}. One CPU is reserved for live trading and the UI when possible; a single-CPU server can use one worker. This limit applies to every pair in the queue.
                </small>
              </label>
              <label className="auto-hyperopt-time">
                <span className="auto-hyperopt-field-label">✅ Hyperopt result approval</span>
                <select
                  value={currentApprovalMode}
                  onChange={(event) => setDraft((current) => ({
                    ...(current ?? currentDraft ?? {
                      enabled: false,
                      weekdays: [0, 3],
                      time: '12:00',
                      approvalMode: 'automatic',
                      workers: schedule?.availableWorkers ?? 1,
                      pairs: [],
                    }),
                    approvalMode: event.target.value === 'manual' ? 'manual' : 'automatic',
                  }))}
                  disabled={activeQueue}
                >
                  <option value="automatic">🤖 Automatically approve each successful run (default)</option>
                  <option value="manual">🕒 Add to Results and require manual approval</option>
                </select>
                <small>
                  {currentApprovalMode === 'automatic'
                    ? 'Successful scheduled results become the active approved strategy immediately.'
                    : 'Successful scheduled results appear in Results · 03 and stay unapproved until you approve them.'}
                </small>
              </label>
            </div>
            <p className="auto-hyperopt-note">
              Each selected pair runs in order, one at a time. The next pair waits for the previous Hyperopt to finish,
              including when it fails.
            </p>
          </section>

          <section className="panel auto-hyperopt-pairs-panel">
            <div className="panel-header">
              <div>
                <p className="eyebrow">02 · 🎯 Approved strategies</p>
                <h3>Choose instruments for the queue</h3>
              </div>
              <span className="pill neutral">{schedule.availablePairs.length} approved</span>
            </div>

            {schedule.availablePairs.length === 0 ? (
              <div className="auto-hyperopt-empty">
                <strong>No approved strategies found</strong>
                <p>Approve a completed Hyperopt result first. Only the currently approved pair, timeframe, and strategy can be queued.</p>
              </div>
            ) : (
              <div className="auto-hyperopt-pair-list">
                {sortedApprovedPairs.map((item) => {
                  const selectedInSetup = setupInstrumentSet.has(normalizeInstrumentPair(item.pair))
                  const result = item.lastHyperopt
                  const netPl = result?.netPl
                  const numericNetPl = netPl == null ? null : Number(netPl)
                  const parsedNetPl = numericNetPl != null && Number.isFinite(numericNetPl)
                    ? numericNetPl
                    : null
                  const resultTone = parsedNetPl == null
                    ? 'neutral'
                    : parsedNetPl >= 0 ? 'positive' : 'negative'
                  return (
                    <label className="auto-hyperopt-pair-row" key={pairKey(item)}>
                      <input
                        type="checkbox"
                        checked={currentSelectedPairs.includes(pairKey(item))}
                        onChange={() => togglePair(item)}
                        disabled={activeQueue}
                      />
                      <span className="auto-hyperopt-pair-main">
                        <strong>
                          {selectedInSetup && (
                            <span
                              className="auto-hyperopt-setup-pair-marker"
                              role="img"
                              aria-label="Selected in Setup"
                              title="Selected in Setup"
                            >
                              💱
                            </span>
                          )}
                          {item.pair}
                        </strong>
                        <small>{item.timeframe} · {item.strategyClass}</small>
                      </span>
                      <span className="auto-hyperopt-pair-settings">
                        <small className="auto-hyperopt-pair-meta-label">🛠 Hyperopt settings</small>
                        <strong>{item.settings?.attempts ?? '—'} attempts</strong>
                        <small>
                          {item.settings?.stopDistanceMode ?? 'static'} stop · ROI {item.settings?.optimizeRoi === false ? 'off' : 'on'}
                        </small>
                        <small>
                          Analyze per epoch {item.settings?.analyzePerEpoch === true ? 'on' : 'off'}
                        </small>
                      </span>
                      <span className="auto-hyperopt-last-result">
                        <small className="auto-hyperopt-pair-meta-label">📈 Last result</small>
                        <strong className={`auto-hyperopt-result ${resultTone}`}>
                          {parsedNetPl == null
                            ? resultLabel(result)
                            : `${parsedNetPl > 0 ? '+' : ''}${netPl}`}
                        </strong>
                        <small>
                          {result?.status === 'failed'
                            ? `${result.error || 'Hyperopt failed'} · ${relativeTime(result.completedAt)}`
                            : `${resultLabel(result)} · ${relativeTime(result?.completedAt)}`}
                        </small>
                      </span>
                    </label>
                  )
                })}
              </div>
            )}
          </section>

          <section className="panel auto-hyperopt-footer">
            <div>
              <p className="eyebrow">03 · 📦 Queue status</p>
              <h3>
                {queue?.message
                  ?? `Next run: ${nextRunLabel(schedule)}`}
              </h3>
              <p>
                Saved Hyperopt options (including ROI and strategy-exit choices) are reused from each approved revision.
                The broker spread is refreshed at run time; if no quote is available, the approved spread is retained.
              </p>
            </div>
            <button
              className="primary-action"
              type="button"
              onClick={saveSchedule}
              disabled={activeQueue || saveMutation.isPending || (currentEnabled && (!currentWeekdays.length || !selectedPairDetails.length))}
            >
              {saveMutation.isPending ? 'Saving…' : 'Save schedule'}
            </button>
            {saveMutation.error && <p role="alert">Schedule could not be saved: {saveMutation.error.message}</p>}
            {saveMutation.isSuccess && <p className="auto-hyperopt-saved" aria-live="polite">Schedule saved successfully.</p>}
          </section>
        </>
      )}
    </>
  )
}
