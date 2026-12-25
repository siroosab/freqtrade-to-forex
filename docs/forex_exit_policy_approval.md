# Forex Exit Policy Approval

This document separates implemented technical behavior from policy decisions that require explicit operator approval. It does not define or recommend risk limits.

## Approval status

| Area | Technical implementation | Policy decision required |
|---|---|---|
| Losing-trade exits | Existing strategy/ROI/reversal behavior is evaluated separately from broker protection | Approve whether strategy, reversal, and ROI exits may close losing trades |
| Maximum risk | Account, margin, and aggregate stop-risk controls exist | Approve every numeric limit and exception |
| Profit-taking | Broker targets, strategy exits, ROI and Fast Trade can interact | Approve target precedence and giveback behavior |
| Trailing activation | Fixed/trailing/virtual protection has separate paths | Approve activation timing, gap, pause, resume and fixed-to-trailing replacement |
| Profit protection | Positive-trade monitoring and pre-close protection exist | Approve the minimum profit, time window and protected-profit percentage |
| Conflicting exits | Broker, strategy, reversal and ROI events are independent | Approve the precedence and tie-breaking table |
| Emergency exits | Account/market-close controls exist behind separate features | Approve emergency-close scope, ownership and cancellation behavior |

## Technical precedence

The implementation currently uses this ownership order unless a broker or explicit feature changes it:

1. Confirmed broker stop, target or close fill.
2. Tagged automated strategy and reversal exits.
3. Approved pair/strategy ROI exit.
4. Virtual-stop, fixed-stop or trailing-stop policy.
5. Account-wide pre-close or Fast Trade protection.
6. Manual operator action.

This precedence is implementation documentation, not approval for production use. A conflict must be tested before enabling overlapping features.

## Policy questions requiring explicit approval

The operator must provide:

- Maximum loss per trade.
- Maximum account, daily, weekly and portfolio loss.
- Maximum simultaneous exposure and correlation allowance.
- Whether losing strategy/reversal/ROI exits are allowed.
- Take-profit rule and maximum giveback from MFE.
- Trailing-stop activation threshold.
- Fixed-to-trailing replacement behavior.
- Whether pre-close may cancel pending orders or change protections.
- Whether Fast Trade may close or modify profitable trades.
- Emergency close scope: all positions or tagged automated positions only.
- Minimum instrument, spread, latency and data-quality conditions for entry.
- Stop-confirmation failure response: pause, alert, close, or operator decision.

## Required policy fields

Persist approved policy as an immutable snapshot containing:

- Policy version.
- Approver identity.
- Approval timestamp and expiry.
- Account ID hash.
- Strategy revision hash.
- Instrument whitelist.
- Runtime environment.
- Numeric risk and exit settings.
- Feature flags.
- Configuration digest.

Do not activate a Live account from an unbound or caller-only approval.

## Broker-confirmation rule

No stop update is considered successful until the broker Trade snapshot confirms the intended fixed price or trailing distance. A missing, stale, rejected or mismatched stop must block new risk increases and raise an alert. It must not be converted into a successful virtual-stop update.

## Official API contract references

Use these official OANDA v20 references for implementation review:

- Trade endpoints: https://developer.oanda.com/rest-live-v20/trade-ep/
- Trade definitions: https://developer.oanda.com/rest-live-v20/trade-df/
- Order definitions: https://developer.oanda.com/rest-live-v20/order-df/
- Transaction definitions: https://developer.oanda.com/rest-live-v20/transaction-df/

The repository's request payloads are mocked/unit-tested but are not production evidence until a disposable Practice account confirms them.

## Practice/shadow test steps

1. Run only mocked HTTP tests. Do not submit Practice or Live orders.
2. Run:

```powershell
python -m pytest tests/forex/test_trailing_manager.py tests/forex/test_auto_execution.py tests/forex/test_oanda.py -q
```

3. Verify the following scenarios:
   - fixed stop accepted and re-read;
   - fixed stop missing after update;
   - trailing stop accepted and re-read;
   - trailing stop rejected;
   - stale or missing broker snapshot;
   - concurrent stop updates;
   - pre-close cancellation and tightening;
   - Fast Trade close/failure;
   - MFE/MAE across restart;
   - full and partial paper closes.
4. If explicit OANDA Practice order testing is approved later, use a disposable Practice account and minimum unit size. Do not enable Live controls.
