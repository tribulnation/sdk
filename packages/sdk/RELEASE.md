# tribulnation-sdk 4.5.1

A patch release: the gateway no longer stalls its event loop logging one traceback per
stream when a venue connection that carries many subscriptions drops. Nothing is removed
or renamed; adapters keep their current releases and floors.

Fixed:

1. The gateway logs stream failures that share one root exception (every stream of a
   dropped websocket ends in the socket's stored close exception) once with their
   traceback, then a single summary line with the count and the first stream ids, instead
   of a full chained traceback per stream. 300 such failures went from 91 ms to 5 ms of
   blocked event loop (from 1.39 s when the shared exception's traceback grows with each
   re-raise). Unrelated failures, including a different error raised while a stream handles
   the shared one, keep their own traceback. Every stream still sends its end message, and
   pending summaries are flushed on shutdown (`gateway/stream_failures.py`).

Changed:

1. `market.Settings` types an `evedex` entry (`tribulnation.evedex.market.common.Settings`),
   e.g. `time_in_force` for EVEDEX limit orders, which needs tribulnation-evedex >=0.1.3.
   The import is type-only; the `evedex` extra keeps its floor.

Note for margin.trade users: the venue stopped sending `startPosition` on fills, so
`trades_history` failed validation with typed-margin-trade 0.1.2. Upgrade to
typed-margin-trade 0.1.3 (`pip install -U typed-margin-trade`); the margin-trade adapter's
floor rises in its next release.
