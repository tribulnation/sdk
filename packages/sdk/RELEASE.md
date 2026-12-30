# tribulnation-sdk 5.4.0

Changed:

1. **SDK errors without subclasses are `@final`**: `NetworkError`, `ValidationError`,
   `LogicError`, `LeverageNotSet`, `NotSupported`, `MissingData`, `BadRequest`,
   `AuthError`, `RateLimited`, `OrderNotFound` and `OpenInterestCapped`. A type checker
   reports a class that extends one; nothing changes at runtime, and every `except` works
   as before.

No upgrade of the venue packages is needed.
