"""OAuth 2.1 authorization server for MCP clients (phase 4.4, ADR-030).

Our API is the authorization server; the `mcp` process (`cashflow.mcp`) is the protected
resource. The pieces:

- `scopes`   the two scopes and what each needs from the user's role;
- `clients`  the pre-registered public clients (MCP spec: pre-registration first);
- `pkce`     S256 only (plain refused);
- `resource` the MCP server's canonical URI (RFC 8707) and its metadata URL (RFC 9728);
- `tokens`   audience-bound access tokens for the MCP resource (never our API's);
- `service`  authorize → consent → code (60 s, single use) → tokens, refresh rotation with
             reuse detection, revocation (logout, role change, the client).
"""
