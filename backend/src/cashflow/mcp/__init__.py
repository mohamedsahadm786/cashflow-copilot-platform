"""Cashflow Copilot as an MCP server (phase 4.4, ADR-030).

`app` builds the process (Streamable HTTP, stateless), `gate` checks every request (Origin,
token, grant, rate limit, step-up), `tools` registers the six tools on the official SDK,
`queries` reads the ledger for them. The authorization server is the API (`cashflow.oauth`).
"""
