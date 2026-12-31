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
