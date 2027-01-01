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
