# OANDA Practice Health Check

This check performs read-only requests. It does not create, modify, or cancel orders.

## PowerShell

Set the credentials in the current terminal session:

```powershell
$env:OANDA_TOKEN = "<your-oanda-practice-token>"
$env:OANDA_ACCOUNT_ID = "<your-practice-account-id>"
$env:OANDA_ENVIRONMENT = "practice"
$env:OANDA_INSTRUMENTS = "EUR_USD,GBP_USD"
```

Run the health check:

```powershell
python -m freqtrade.forex health
```

Use a smaller instrument set when needed:

```powershell
python -m freqtrade.forex health --instruments EUR_USD
```

The command reports account balance/NAV, margin available, instrument metadata, bid/ask prices, and spread. It does not print the API token.

## Environment variables

- `OANDA_TOKEN`: personal v20 API token.
- `OANDA_ACCOUNT_ID`: Practice account ID.
- `OANDA_ENVIRONMENT`: `practice` by default; do not set to `live` for this check unless explicitly intended.
- `OANDA_INSTRUMENTS`: comma-separated instrument names.
- `OANDA_TRANSACTION_CURSOR_PATH`: cursor file used by transaction streaming.

The Practice config template is `config_examples/config_oanda_practice.example.json`. The current execution mode defaults to `dry_run`; the health command remains read-only regardless of that mode.

## Live-price dry-run

The `DryRunSession` reads current OANDA prices and simulates fills in memory. Long
entries use the ask price, short entries use the bid price, and mark-to-market
uses the opposite side of the spread. No order endpoint is called in this mode.

Keep `OANDA_EXECUTION_MODE=dry_run` while validating signals and risk sizing.
The scheduled Forex strategy executor is a separate, explicit opt-in: select
Practice in Setup, approve a strategy revision, configure its risk controls,
and choose **Start automatic strategy execution immediately after saving**.
That worker submits protected market orders to the Practice account and
manages its tagged trades with strategy exits, reversals, and the approved ROI
schedule. Configured Take Profit orders are handled by OANDA and take
precedence over strategy/ROI exits.

The **Portfolio risk cockpit** also has an account-wide entry-price reference:
use the market quote, the existing weighted order-book depth estimate, or a
specific order-book row (1–10). This reference is used for automatic entry risk
and position-size estimates across every configured pair; orders are still
submitted as market orders. If the selected row is unavailable for a pair, that
entry is blocked rather than priced from a different row.

The cockpit also offers **Correlated-pair fill protection**. When enabled,
related entry orders may remain pending together; as soon as a related position
is detected, pending orders whose pair shares either currency with an open trade
are cancelled (for example, an open `TRY/JPY` position cancels a pending
`USD/JPY` order). This protection is disabled by default.

Live uses the same order lifecycle but is only available after an admin
confirms the Live account in Setup. Starting Live additionally requires the
explicit confirmation prompt there. The approval is stored server-side; no
`OANDA_LIVE_CONFIRM` environment variable is used. Any account setup change
stops the current automated strategy loop. For requirements and safety checks,
see [Forex Setup](./forex_setup.md).

## Strategy worker

The scheduled worker runs one strategy step per interval and is guarded to
`dry_run` mode. Its default first pair/timeframe target is `EUR/USD` on `5m`.
The worker can be bounded with `max_steps` in tests or controlled experiments;
it does not wait after the final bounded step.

## Paper report

Show persisted paper trades and P/L without OANDA credentials:

```powershell
python -m freqtrade.forex paper-report --ledger user_data/oanda/paper.sqlite
```

The JSON report separates realized and unrealized P/L and lists each trade's
instrument, units, entry/exit prices, and status.

## API

Start the local API on loopback:

```powershell
uvicorn freqtrade.forex.api:app --host 127.0.0.1 --port 8090
```

Available endpoints:

- `GET http://127.0.0.1:8090/api/v1/health`
- `GET http://127.0.0.1:8090/api/v1/paper/report`
- `GET http://127.0.0.1:8090/api/v1/paper/trades`

The health and paper endpoints above are read-only.

## Practice dashboard risk controls

The Risk page reads open trade status, P/L, quotes, and candles from OANDA rather
than the local paper ledger. Stop loss and take profit updates, plus trailing
stop changes, are sent to OANDA's trade protection API. The price, percent, and
pip views use the selected instrument's live OANDA pip size.

Average-entry controls create a separate OANDA limit order in the same direction
as the selected trade. The API only accepts it while the parent trade is at a
loss and the limit price is adverse to both the entry and current quote. Its
unit size is editable (initially suggested from the open trade). The server
checks linked pending orders every five seconds and cancels one when its parent
trade is no longer open. Averaging can increase exposure and should be tested
carefully.

These dashboard order controls are restricted to the OANDA Practice
environment. Risk policy settings are separate from protective orders actually
applied to a broker trade.

## One-step dry-run

After setting the Demo credentials in the same PowerShell session, run one
strategy step:

```powershell
$env:OANDA_TOKEN = "<your-oanda-practice-token>"
$env:OANDA_ACCOUNT_ID = "<your-practice-account-id>"
$env:OANDA_ENVIRONMENT = "practice"
$env:OANDA_EXECUTION_MODE = "dry_run"
python -m freqtrade.forex dry-run --pair EUR/USD --timeframe 5m --steps 1
```

The command reads candles and live prices, calculates the GBP account
conversion when needed, and simulates any signal into the local SQLite ledger.
It never calls the OANDA order endpoint. Keep the token in the terminal only;
do not paste it into chat or commit it to the repository.

## Historical backtest

Run a read-only EMA backtest using OANDA candles:

```powershell
python -m freqtrade.forex backtest --pair EUR/USD --timeframe 5m --count 500 --stop-pips 10
```

The result includes candle count, starting/ending balance, net P/L, trade
count, win rate, observed spread, quote conversion, and total costs. Add
explicit assumptions for execution costs when doing a conservative run:

```powershell
python -m freqtrade.forex backtest --pair EUR/USD --timeframe 5m --count 500 `
	--stop-pips 10 --slippage 0.00001 --financing-rate-per-day 0.00001
```

The backtest uses the account currency balance and does not place orders.

## Hyperopt

Optimize the EMA and stop parameters with the same execution-cost assumptions:

```powershell
python -m freqtrade.forex hyperopt --pair EUR/USD --timeframe 5m --count 500 `
	--slippage 0.00001 --financing-rate-per-day 0.00001
```

The optimizer ranks candidates by net P/L with a drawdown penalty. Treat the
best result as a research candidate only; validate it on a separate time range
before using it in dry-run.

## Ledger backup and recovery

Create a consistent SQLite backup while the process may still be writing:

```powershell
python -m freqtrade.forex paper-backup `
	--ledger user_data/oanda/paper.sqlite `
	--destination user_data/oanda/backups/paper.sqlite
```

The backup uses SQLite online backup and replaces the destination atomically.
For recovery, stop the worker, verify the backup with `paper-report`, restore it
to a new ledger path, and only then resume the worker. Keep one backup outside
the application data directory.

## Emergency close

During a Practice or Live incident, activate the risk kill switch and stop new
strategy iterations first. Reconcile account and open positions, then close
each instrument through the broker-backed close path with a unique client order
id. Verify zero net units at the broker before restarting. Do not delete the
ledger or issue an untracked second close after a timeout.
