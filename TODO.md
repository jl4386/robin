# Robin — TODO

## Future Enhancements

### Multi-Broker Portfolio Context
Add Coinbase and Schwab as read-only context sources so the agent can see
full portfolio across all brokers when making decisions.

- **Coinbase MCP**: Official MCP at https://docs.cdp.coinbase.com/agentic-wallet/mcp/welcome
  - Read balances, positions, trade history
  - Can also execute crypto trades if desired
- **Schwab MCP**: Community-built at https://github.com/sudowealth/schwab-mcp
  - Read positions, balances, cost basis, transactions
  - Read-only (no trading) — fine for context
- Both use OAuth 2.0 — same pattern as our Robinhood auth
- Agent reads all three each cycle, but only trades through Robinhood
- Benefits: avoid concentration, understand total risk exposure, cross-broker awareness
