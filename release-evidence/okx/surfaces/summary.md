# Local SDK evidence: okx

Run completed: 2026-12-27T14:54:28.315567+00:00

This records a trusted local run, not cryptographic proof. Release policy must separately validate required check coverage and statuses.

Waived account reads: declared reads the qualification account cannot observe, recorded as skips that do not block release. A waived read that passed means its waiver may be stale. See impl.toml and ADR 0042.

- `market.test_account_read["perp:BTC-USDT-SWAP", "collateral"]`: waived:account_setting, passed
- `market.test_account_read["perp:BTC-USDT-SWAP", "perp_collateral"]`: waived:account_setting, passed
- `market.test_account_read["perp:BTC-USDT-SWAP", "available_notional"]`: waived:account_setting, passed
- `market.test_account_read["perp:BTC-USDT-SWAP", "remaining_position_limit"]`: waived:account_setting, skipped
- `market.test_account_read["perp:BTC-USDT-SWAP", "collateral_id"]`: waived:account_setting, passed
- `market.test_account_read["perp:BTC-USD_UM_XPERP-310404", "collateral"]`: waived:account_setting, skipped
- `market.test_account_read["perp:BTC-USD_UM_XPERP-310404", "perp_collateral"]`: waived:account_setting, skipped
- `market.test_account_read["perp:BTC-USD_UM_XPERP-310404", "available_notional"]`: waived:account_setting, skipped
- `market.test_account_read["perp:BTC-USD_UM_XPERP-310404", "remaining_position_limit"]`: waived:account_setting, passed
- `market.test_account_read["perp:BTC-USD_UM_XPERP-310404", "collateral_id"]`: waived:account_setting, skipped
