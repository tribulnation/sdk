<!-- github-only -->
<table><tr>
<td align="center"><a href="../index.md">Docs</a></td>
<td align="center"><a href="../market/index.md">Market</a></td>
<td align="center"><a href="../earn/index.md">Earn</a></td>
<td align="center"><a href="../wallet/index.md">Wallet</a></td>
<td align="center"><a href="../report/index.md">Report</a></td>
<td align="center"><b>Reference</b></td>
<td align="center"><a href="https://tribulnation.com/sdk/docs/support">Support matrix</a></td>
</tr></table>
<!-- /github-only -->

# Error Handling

> [!NOTE]
> <!-- tldr -->
> Every failure talking to a venue subclasses `Error`, whatever the venue. Invalid input,
> such as a malformed or unknown ID, raises a plain `ValueError`.

```python
from tribulnation.sdk import Error, RateLimited

try:
  await sdk.place_order('mexc_account1:spot:BTCUSDT', order)
except RateLimited:
  ...
except Error as e:
  print(f'Order failed: {e}')
```

## The hierarchy

- `Error` — base class for everything below.
  - `NetworkError` — the venue could not be reached.
  - `ValidationError` — the response did not match the expected shape.
  - `ApiError` — the venue returned an error or could not supply required data.
    - `MissingData` — a successful response omitted required market data;
      `market_id` identifies the native instrument and `field` the SDK field.
    - `BadRequest` — invalid request or input.
    - `AuthError` — invalid or missing credentials.
    - `RateLimited` — the venue's rate limit was hit.
    - `OrderRejected` — the venue answered that an order was not accepted: nothing
      rests and nothing filled.
      - `PositionLimitExceeded` — the order would take the position past a size limit.
        - `OpenInterestCapped` — the market's open interest is at its cap.
    - `OrderNotFound` — the venue answered that the order to cancel doesn't exist.
  - `LeverageNotSet` — the account has no leverage set on this market (also a
    `ValueError`).
  - `LogicError` — a bad assumption on the SDK's side, i.e. a bug.

Implementations translate their venue's errors into these classes at the edge, so
`RateLimited` from MEXC and `RateLimited` from dYdX are the same exception.

## Errors outside the hierarchy

Two standard exceptions are not `Error` subclasses, so `except Error` does not catch them:

1. `ValueError` — the call itself is invalid: a market or exchange ID that is malformed
   or names no configured account, a spot ID passed to `perp_market()`, order fields the
   venue doesn't accept (each venue's page lists its own), and on some venues (Binance,
   Coinbase, dYdX, Hyperliquid) a market the venue doesn't list.
2. `NotImplementedError` — the venue doesn't support the method; the
   [support matrix](https://tribulnation.com/sdk/docs/support) lists which are.

```python
from tribulnation.sdk import Error

try:
  market = await sdk.market('mexc_account1:spot:BTCUSDT')
except ValueError:
  ...  # a typo in the ID or a missing account: fix the call
except Error:
  ...  # the venue could not answer
```

## Rejected or unknown?

When `place_order` fails, the question that matters is whether the order exists.
`OrderRejected` is the only definitive answer: the venue processed the request and
refused the order, so it is dead and can be sent again, e.g. an IOC with nothing to
match against. Every other error may be ambiguous. A `NetworkError` or a 5xx `ApiError`
can arrive after the venue accepted the order, so check `open_orders` or your fills
before re-sending. The same goes for an order through the [gateway](../gateway.md) that
gets no reply in time: it raises `NetworkError` and may be live. Venues raise `OrderRejected` only where their answer makes the
refusal certain (currently Hyperliquid, Aster, Lighter, GRVT, Extended, Nado, OKX, BingX,
edgeX, Pacifica, Bitstamp, Gate, Backpack, GMX, Ondo Perps and Phoenix); elsewhere refusals stay `ApiError` or `BadRequest`.

```python
from tribulnation.sdk import OrderRejected

try:
  await sdk.place_order(market_id, order)
except OrderRejected:
  ...  # nothing was placed: safe to re-send
```

`OrderRejected` subclasses `ApiError`, so existing `except ApiError` handlers still catch
it. It keeps its class across the [gateway](../gateway.md).

Two related notes: [Context](context.md) retries whichever of these you choose — usually
`NetworkError` and `RateLimited` — and errors raised while *acquiring* a resource are not
translated, as covered in [Async Usage](async-usage.md).

<!-- next -->

---

← [Async Usage](async-usage.md) · **Next:** [Context, Logging & Retries](context.md) →

<!-- /next -->
