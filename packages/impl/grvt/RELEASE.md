# tribulnation-grvt 0.6.0

Requires SDK >=4.6.0 (was >=4.2.0: `place_order(..., confirm=timedelta)`,
[ADR 0076](../../../dev-docs/adr/0076-confirmed-order-placement.md)), typed-grvt >=0.2.0
and typed-core >=0.13, both unchanged. A minor release: `MARKET` orders are now
price-protected and `place_order` confirms orders (#498).

Changed:

1. **`MARKET` honours `price`**, on perpetuals and spot. It is sent as a limit order
   immediate-or-cancel at `price` rounded to the instrument's tick on the protective
   side (buys down, sells up), so it never rests and never fills worse than `price`
   ([ADR 0081](../../../dev-docs/adr/0081-market-orders-price-protected.md)). It used to
   go out as GRVT's own market order, which refuses a limit price (`2020`), so its fill
   was unbounded.
   - **Fills:** a tight `price` can now fill partly or not at all, where it used to fill
     in full. One that matches nothing ends `REJECTED` (reason `IOC_CANCEL`), nothing
     filled or resting; it does not raise.
   - A `price` that rounds to zero raises `ValueError` before signing.
   - The first `MARKET` order on a client reads the instrument list once, for the tick
     size; later orders reuse it.
   - `query_order` of a `MARKET` order now shows its limit price. A venue market order
     placed outside the SDK, or by an earlier version, still reads with price `0`.

Added:

1. **`place_order(order, *, settings, confirm: timedelta | None = None)`** on perpetual
   and spot markets. With a `timedelta`, the call waits up to that long for the order to
   be final and returns `filled_qty` as its total unsigned fill; not final in time,
   `filled_qty` is `None`. GRVT's reply is always the order as accepted (`PENDING`), so
   confirmation polls `query_order` by client order id until the order is `FILLED`,
   `CANCELLED` or `REJECTED`; an order with no state or status `UNSPECIFIED` keeps
   polling. An immediate-or-cancel order that matched nothing, or one refused after
   acceptance (such as a post-only order that would cross), confirms with `filled_qty`
   `0`, not `OrderRejected`. `confirms_orders()` is `True`.

Why: a hedger needs one call that takes liquidity up to a price and says how much filled
(ADR 0081). GRVT's `MARKET` neither bounded the price nor reported the fill.

Unchanged: every read, cancels, `LIMIT` and `POST_ONLY` (sent at `price` as given, good
till time, expiring 29 days after signing), the `time_in_force` setting (still refused
on `MARKET` and `POST_ONLY`), `set_leverage` and the credential modes. `confirm=None`,
the default, behaves as in 0.5.1. A refusal before acceptance (off-tick price `2064`,
size off the step `2065`, below the minimum notional `2066`, margin) still raises
`OrderRejected` with nothing to confirm. Protection and confirmation are unit-tested
against a fake typed client; no protected or confirmed order has been placed live with
this release.

Release qualification on 2026-12-19 passed the read suites and market consistency
(account `grvt`, the read-only key). Committed evidence under `release-evidence/grvt/`
matches pinned Catalogue `ae579e546653a998abe87996be09e12ad06f5cf3`; offline release
verification passes.
