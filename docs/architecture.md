<!-- github-only -->
<table><tr>
<td align="center"><b>Docs</b></td>
<td align="center"><a href="market/index.md">Market</a></td>
<td align="center"><a href="earn/index.md">Earn</a></td>
<td align="center"><a href="wallet/index.md">Wallet</a></td>
<td align="center"><a href="report/index.md">Report</a></td>
<td align="center"><a href="reference/index.md">Reference</a></td>
<td align="center"><a href="https://tribulnation.com/sdk/docs/support">Support matrix</a></td>
</tr></table>
<!-- /github-only -->

# Browser-session module boundaries

These boundaries govern the new optional browser-login slice. Existing market,
gateway wire and resource-ownership contracts remain in their corresponding ADRs.

| Module | Responsibility | Allowed dependencies |
| --- | --- | --- |
| `sdk.gateway.config` | Gateways, shared listener configuration and safe origin validation | Standard library, pydantic |
| `sdk.gateway.browser` | One-time login capabilities, HTTP routes, listener lifetime | Gateway config/page, SDK routing/accounts, optional EVEDEX adapter |
| `sdk.gateway.login_page` | Self-contained browser wallet interaction | No imports from the SDK or adapters |
| `evedex.browser_session` | Ownerless login, account validation, refresh ownership | Typed EVEDEX, token store, standard library, pydantic/eth-account |
| `evedex.session_store` | Private atomic storage and exclusive process lease | Typed token shape, standard library, pydantic |
| `evedex.core` | Venue resource composition | Browser session/store; existing venue dependencies |

HTTP concerns stay in the gateway; persistent token/session ownership stays with the
adapter; the Typed client only accepts an explicit ownerless session. These are new
modules because storage, browser HTTP and venue request middleware have separate
lifecycles and dependencies. Engine adds no parallel session implementation.

<!-- next -->

---

← [Gateway wire protocol](gateway-protocol.md)

<!-- /next -->
