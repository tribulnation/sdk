"""TOML `[accounts.<id>]` block generation for `sdk.toml`, from the real `Account`
dataclasses — same idea as `sdk_dev.schema`, but reading `dataclasses.fields()` directly
instead of going through a JSON Schema: every field whose *default* is a `$ENV_VAR`
placeholder string is a credential the reader has to fill in; everything else
(`public`, `validate`, `uta`, `parent_subaccount`, ...) is a non-credential default not
worth showing. Never hand-duplicated, so it can't drift from the real dataclasses.
"""

import dataclasses

# Evm's `venue` field has no default — there are several real EVM chains
# (`Literal['ethereum', 'arbitrum', ...]`), so which one to show can't be introspected.
# This repo's docs only ever demonstrate the 'ethereum' chain; the only manual choice
# this module needs to make.
VENUE_OVERRIDES = {'ethereum': 'ethereum'}

# These venues select defaults in properties rather than dataclass fields.
# Keep the mainnet names explicit in the displayed credential configuration.
CREDENTIAL_OVERRIDES = {
  'lighter': {
    'account_index': '$LIGHTER_ACCOUNT_INDEX',
    'api_key_index': '$LIGHTER_API_KEY_INDEX',
    'api_private_key': '$LIGHTER_API_PRIVATE_KEY',
  },
  'aster': {
    'user': '$ASTER_USER',
    'signer': '$ASTER_SIGNER_PRIVATE_KEY',
  },
  'margin-trade': {
    'address': '$MARGIN_TRADE_ADDRESS',
    'private_key': '$MARGIN_TRADE_PRIVATE_KEY',
  },
  'grvt': {
    'api_key': '$GRVT_API_KEY',
    'private_key': '$GRVT_PRIVATE_KEY',
  },
  'nado': {
    'address': '$NADO_ADDRESS',
    'private_key': '$NADO_PRIVATE_KEY',
  },
  'risex': {
    'address': '$RISEX_ADDRESS',
    'account_key': '$RISEX_ACCOUNT_KEY',
    'signer_key': '$RISEX_SIGNER_KEY',
  },
  'edgex': {'signer_private_key': '$EDGEX_SIGNER_PRIVATE_KEY'},
  'pacifica': {
    'address': '$PACIFICA_ADDRESS',
    'private_key': '$PACIFICA_PRIVATE_KEY',
  },
  'backpack': {'api_secret': '$BACKPACK_API_SECRET'},
  'bitstamp': {
    'api_key': '$BITSTAMP_API_KEY',
    'api_secret': '$BITSTAMP_API_SECRET',
  },
  'evedex': {
    'api_key': '$EVEDEX_API_KEY',
    'private_key': '$EVEDEX_PRIVATE_KEY',
  },
  'okx': {
    'api_key': '$OKX_API_KEY',
    'api_secret': '$OKX_API_SECRET',
    'passphrase': '$OKX_PASSPHRASE',
  },
  'ondo-perps': {
    'api_key': '$ONDO_PERPS_API_KEY',
    'api_secret': '$ONDO_PERPS_API_SECRET',
  },
  'bingx': {
    'api_key': '$BINGX_API_KEY',
    'api_secret': '$BINGX_API_SECRET',
  },
  'gtrade': {
    'address': '$GTRADE_ADDRESS',
    'agent_private_key': '$GTRADE_AGENT_PRIVATE_KEY',
    'rpc_url': '$GTRADE_RPC_URL',
  },
  'gate': {
    'api_key': '$GATE_API_KEY',
    'api_secret': '$GATE_API_SECRET',
  },
  'gmx': {'private_key': '$GMX_PRIVATE_KEY'},
  'phoenix': {
    'address': '$PHOENIX_ADDRESS',
    'private_key': '$PHOENIX_PRIVATE_KEY',
    'rpc_url': '$PHOENIX_RPC_URL',
  },
  'extended': {
    'api_key': '$EXTENDED_API_KEY',
    'stark_private_key': '$EXTENDED_STARK_PRIVATE_KEY',
    'vault': '$EXTENDED_VAULT',
  },
  'deribit': {
    'client_id': '$DERIBIT_CLIENT_ID',
    'client_secret': '$DERIBIT_CLIENT_SECRET',
  },
}


def generate_accounts_toml(*, public: bool = False) -> dict[str, str]:
  """
  Build a `{venue_slug: toml_block}` map, one `[accounts.<slug>]` block per venue, from
  the real `tribulnation.sdk.impl.accounts` dataclasses.

  Args:
    public: Emit explicit public accounts without credential placeholders. This
      expresses account configuration capability, not per-method public support.

  Returns:
    Raw TOML text per venue slug, e.g. `mexc: '[accounts.mexc]\\nvenue = "mexc"\\n...'`.
  """
  from tribulnation.sdk.impl.accounts import (
    BaseAccount,
    Aster,
    Backpack,
    Binance,
    Bingx,
    Bit2Me,
    Bitget,
    Bybit,
    Coinbase,
    Deribit,
    Dydx,
    Evm,
    Extended,
    Grvt,
    Hyperliquid,
    Kraken,
    Kucoin,
    Lighter,
    MarginTrade,
    Mexc,
    Nado,
    Risex,
    Edgex,
    Pacifica,
    Evedex,
    Okx,
    Gate,
    OndoPerps,
    GTrade,
    Bitstamp,
    GMX,
    Phoenix,
  )

  classes: dict[str, type[BaseAccount]] = {
    'aster': Aster,
    'dydx': Dydx,
    'hyperliquid': Hyperliquid,
    'mexc': Mexc,
    'binance': Binance,
    'bitget': Bitget,
    'bit2me': Bit2Me,
    'kraken': Kraken,
    'ethereum': Evm,
    'bybit': Bybit,
    'coinbase': Coinbase,
    'kucoin': Kucoin,
    'lighter': Lighter,
    'margin-trade': MarginTrade,
    'grvt': Grvt,
    'nado': Nado,
    'risex': Risex,
    'edgex': Edgex,
    'pacifica': Pacifica,
    'backpack': Backpack,
    'evedex': Evedex,
    'okx': Okx,
    'gate': Gate,
    'ondo-perps': OndoPerps,
    'bingx': Bingx,
    'gtrade': GTrade,
    'bitstamp': Bitstamp,
    'gmx': GMX,
    'phoenix': Phoenix,
    'extended': Extended,
    'deribit': Deribit,
  }

  blocks: dict[str, str] = {}
  for slug, cls in classes.items():
    if public and not any(f.name == 'public' for f in dataclasses.fields(cls)):
      continue
    lines = [f'[accounts.{slug}]']
    for f in dataclasses.fields(cls):
      if f.name == 'venue':
        value = VENUE_OVERRIDES.get(slug, f.default)
      elif public:
        continue
      elif f.name in CREDENTIAL_OVERRIDES.get(slug, {}):
        value = CREDENTIAL_OVERRIDES[slug][f.name]
      elif isinstance(f.default, str) and f.default.startswith('$'):
        value = f.default
      else:
        continue
      lines.append(f'{f.name} = "{value}"')
    if public:
      lines.append('public = true')
    blocks[slug] = '\n'.join(lines)
  return blocks
