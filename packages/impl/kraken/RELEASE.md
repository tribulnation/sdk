# tribulnation-kraken 0.13.1

Requires SDK >=5.0.0,<6 and typed-kraken >=0.6.3 (unchanged).

Fixed:

1. **A perpetual's `depth_stream` can be closed and opened again at once.** The new stream could
   fail with `NetworkError` (`out of sequence: got N after 0`), because Kraken still sent an
   update of the closed one. Updates before the new snapshot are now skipped. After it, a lost
   update still fails the stream.
