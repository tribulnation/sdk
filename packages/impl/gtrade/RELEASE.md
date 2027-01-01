# tribulnation-gtrade 0.1.1

Requires SDK >=5.1.0,<6 and typed-gtrade >=0.3.0 (unchanged).

Requires **Python 3.11 or newer** (was 3.10).

Changed:

1. **`estimated_depth_stream`, new in SDK 5.4, raises `NotImplementedError`**: gTrade's depth is
   indicative, and an estimate from it would look executable.
