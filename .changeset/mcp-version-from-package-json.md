---
"@silvanexum/mcp": patch
---

Report the real package version in the MCP handshake and startup banner. The server now reads its version from `package.json` instead of a hard-coded `0.4.0`.
