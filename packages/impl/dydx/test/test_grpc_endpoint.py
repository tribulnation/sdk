"""Configured gRPC endpoints: a scheme picks TLS or plaintext and the default port."""

import pytest
from typed_core.grpc import GrpcClient

from tribulnation.dydx.market.exchange import Exchange
from tribulnation.dydx.market.impl.mixin import grpc_client

ADDRESS = 'dydx1x'


@pytest.mark.parametrize(
  ('endpoint', 'expected'),
  [
    ('10.0.0.1:9090', ('10.0.0.1', 9090, False)),
    ('10.0.0.1', ('10.0.0.1', 9090, False)),
    ('http://10.0.0.1:19090', ('10.0.0.1', 19090, False)),
    ('grpc://node.example.com', ('node.example.com', 9090, False)),
    ('https://grpc.example.com', ('grpc.example.com', 443, True)),
    ('https://grpc.example.com/', ('grpc.example.com', 443, True)),
    ('HTTPS://grpc.example.com:9443', ('grpc.example.com', 9443, True)),
    ('grpcs://grpc.example.com', ('grpc.example.com', 443, True)),
  ],
)
def test_endpoint_forms(endpoint: str, expected: tuple[str, int, bool]):
  """Plaintext stays the default; `https://`/`grpcs://` switch to TLS on port 443."""
  client = grpc_client(endpoint)
  assert (client.host, client.port, client.ssl) == expected


@pytest.mark.parametrize(
  'endpoint',
  ['wss://grpc.example.com', 'https://grpc.example.com/path', 'https://', ''],
)
def test_malformed_endpoints_are_rejected(endpoint: str):
  """An unknown scheme, a path or a missing host fails rather than dialing garbage."""
  with pytest.raises(ValueError):
    grpc_client(endpoint)


def test_tls_validator_serves_chain_and_broadcasts():
  """A TLS validator endpoint is the chain client's transport, broadcasts included."""
  client = Exchange.new(
    address=ADDRESS,
    public=True,
    validator_grpc='https://grpc.example.com',
    validator_rpc='https://rpc.example.com/',
  ).client
  grpc: GrpcClient = client.chain_grpc_client
  assert (grpc.host, grpc.port, grpc.ssl) == ('grpc.example.com', 443, True)
  assert client.node.chain.grpc_client is grpc
  assert client.chain_comet_client.base_url == 'https://rpc.example.com'


def test_tls_full_node():
  """`full_node_grpc` takes the same forms."""
  node = Exchange.new(
    address=ADDRESS,
    public=True,
    full_node_grpc='https://node.example.com:9443',
    full_node_rpc='https://node.example.com:26657',
  ).shared.full_node
  assert node is not None
  grpc: GrpcClient = node.grpc_client
  assert (grpc.host, grpc.port, grpc.ssl) == ('node.example.com', 9443, True)
