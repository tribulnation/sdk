# tribulnation-margin-trade 0.4.2

Requires SDK >=4.1.0 and typed-margin-trade >=0.1.3 (was >=0.1.1).

Fixed:

1. The venue stopped sending `startPosition` on fills, so `trades_history` failed
   validation with typed-margin-trade 0.1.2. typed-margin-trade 0.1.3 makes the field
   optional; the adapter never read it. The report tests now use a fill without it.
