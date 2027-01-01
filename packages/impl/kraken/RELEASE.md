# tribulnation-kraken 0.15.0

Requires SDK >=5.0.0,<6 and typed-kraken >=0.7.0 (was >=0.6.4).

**Upgrade before 1 March 2027 if you stream perpetuals.** Kraken shuts down its Futures
WebSocket that day, and older versions of this package stop receiving books and fills.

**The perpetual `trades_stream` now needs a Spot API key.** Kraken's new WebSocket does not take
Futures keys. If your account has only `futures_api_key`/`futures_private_key`, also give it
`api_key`/`private_key` (or `KRAKEN_API_KEY`/`KRAKEN_PRIVATE_KEY`) from the same Kraken account,
with WebSocket turned on. Without them the stream raises `AuthError` when it opens. Books, orders
and account reads work as before.

Changed, all for perpetuals:

1. **`depth_stream` and `trades_stream` use Kraken's unified WebSocket.** Every book is checked
   against Kraken's checksum, and a lost update fails the stream with `NetworkError`, as before.
2. **`depth_stream` subscribes at the smallest of 10, 25, 100, 500 or 1000 levels** holding
   `levels`, instead of the whole book. A book has at most 1000 levels per side, also without
   `levels` or with more.
3. **`kraken_testnet` has no streams.** Kraken offers none for its Futures demo environment, so
   they raise `NotImplementedError`.

# tribulnation-kraken 0.14.0

Requires SDK >=5.0.0,<6 and typed-kraken >=0.6.4 (was >=0.6.3).

Requires **Python 3.11 or newer** (was 3.10).

A minor release: `depth_stream(levels=1)` on Spot reads the best bid/offer feed
([ADR 0099](../../../dev-docs/adr/0099-one-level-streams-read-the-bbo-feed.md)).

Changed:

1. **Spot `depth_stream(levels=1)` reads the `ticker` channel**, sent on subscribe and on every
   change of the best bid or offer, instead of the first level of `book`. It is as fast as
   `book`, with fewer messages, and runs beside a deeper stream of the same pair. Every other
   `levels` is as before.
2. **Spot stream books have a time**: `Book.time` is Kraken's `timestamp`, on both channels. It
   was `None`. It is the time of the last change, so on a quiet pair the first book's can be old.

On perpetuals, `levels=1` still trims the `book` feed, which is faster than their ticker.

Fixed:

1. **One Spot client streams the books of several markets**, and one market's book at several
   depths. With typed-kraken 0.6.3 only one book could be open at a time: a second one failed
   with `RuntimeError` (`Already subscribed to channel "book"`).

# tribulnation-kraken 0.13.1

Requires SDK >=5.0.0,<6 and typed-kraken >=0.6.3 (unchanged).

Fixed:

1. **Spot stream books no longer hold levels that are gone.** Kraken sends no removal for a level
   that better ones push out of the subscribed depth: the client has to cut its book after each
   update. Ours did not, so such levels came back when the better ones went, at times as the best
   price. Any Spot `depth_stream` could be affected; in our sample only those at 10 and 25 levels
   gave a wrong best price. In a minute of live books of four pairs, all now match Kraken's
   checksum. Perpetuals stream the whole book and were not affected.
2. **A perpetual's `depth_stream` can be closed and opened again at once.** The new stream could
   fail with `NetworkError` (`out of sequence: got N after 0`), because Kraken still sent an
   update of the closed one. Updates before the new snapshot are now skipped. After it, a lost
   update still fails the stream.
