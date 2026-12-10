# tribulnation-aster 0.17.1

Requires SDK >=4.6.0 and typed-aster >=0.7.0, unchanged.

Fixed:

1. Perpetual `available_notional` and `remaining_position_limit` raised `BadRequest` (`-4028 Invalid leverage`) on a symbol whose leverage setting is above the maximum Aster now allows, a setting the account keeps after Aster lowers it: the open-interest allowance was read at that leverage. The allowance is now read at the symbol's maximum (its brackets' highest `initialLeverage`, reused for 15 minutes), and the refused leverage is not sent again while the maximum stays below it. With no maximum to be read, there is no open-interest bound (#462).
2. A failing open-interest allowance read counted as never read, so it took every free turn of the shared request budget (one every 30 s) and kept other symbols from theirs. It now waits its turn like an allowance answered at that time (#462).

Every other method is unchanged.

Release qualification on 2026-12-10 passed the read suites (private account) and market consistency with typed-aster 0.8.0. Committed evidence under `release-evidence/aster/` matches pinned Catalogue `ae579e546653a998abe87996be09e12ad06f5cf3`; offline release verification passes.
