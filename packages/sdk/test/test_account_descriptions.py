"""Account field docstrings reach the JSON schema (`tn engine schema` shows them)."""

import pydantic

from tribulnation.sdk import Account


def test_field_docstrings_are_schema_descriptions():
  schema = pydantic.TypeAdapter(Account).json_schema()
  kucoin = schema['$defs']['Kucoin']['properties']
  assert kucoin['api_passphrase']['description'].startswith('Passphrase')
  assert kucoin['hosts']['description']
