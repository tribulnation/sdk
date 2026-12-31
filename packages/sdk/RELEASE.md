# tribulnation-sdk 5.4.0

Changed:

1. **Python 3.11 or newer is required** (was 3.10), here and in the next release of every
   venue package. On 3.10 the gateway did not work: requests with venue settings, and
   replies such as the one to a placed order, failed with `Unsupported wire type
   typing_extensions.Any`. There, pip keeps installing the last releases that allow 3.10.
2. **SDK errors without subclasses are `@final`**: `NetworkError`, `ValidationError`,
   `LogicError`, `LeverageNotSet`, `NotSupported`, `MissingData`, `BadRequest`,
   `AuthError`, `RateLimited`, `OrderNotFound` and `OpenInterestCapped`. A type checker
   reports a class that extends one; nothing changes at runtime, and every `except` works
   as before.

No upgrade of the venue packages is needed.
