# @silvanexum/sdk

## 0.8.2

### Patch Changes

- 7a8fc59: Anthropic 1-hour cache writes are now reported separately (`cacheWrite1hTokens`), so they are priced at 2x input instead of 1.25x. `track()` and `usageFromResponse` read them from the response; pass the field to `record()` if you report usage yourself.

## 0.8.1

### Patch Changes

- Ids containing `?` are now rejected, like `..` and `#` already were, so an id can't add query parameters to a request.

## 0.8.0

### Minor Changes

- 5e71921: `sx.meter` fixes from an outside code review. `usageFromResponse` now reads the OpenAI Responses API usage shape (`input_tokens` / `output_tokens`), which used to meter as zero. `track()` now meters streams: it hands back the same stream and reports usage from the stream's own events once you finish reading it (OpenAI chat with `include_usage`, OpenAI Responses, Anthropic, Gemini). New `failOpen` option lets the call go ahead with a warning when Silvanexum can't be reached for the check or reserve; the default stays fail-closed. A successful call reported with zero tokens now logs a warning.

## 0.7.2

### Patch Changes

- 6c31d20: `sx.budgets.list({ scopeType })` now accepts `agent_key` and `customer`, and the `budgets.create` docs explain `scopeKey` for those scopes.

## 0.7.1

## 0.7.0

### Minor Changes

- dc85d5c: Hard budget caps and org model prices. `sx.meter.reserve()` holds a call's worst-case cost against block budgets so parallel calls can't overshoot, `sx.meter.release()` drops a hold, `record()` events take `reservationId` to settle one, and `track()` takes `reserve: { inputTokens, maxOutputTokens }` to do it all around a call. `sx.gateway.prices()`, `setPrice()` and `deletePrice()` set your own per-token or per-GPU-hour price for any model, e.g. self-hosted and edge models. Generated types are refreshed from the live API (NVIDIA provider, agent_key / customer budget scopes).

## 0.6.3

### Patch Changes

- 374ee32: Published from the public repository (github.com/silvanexum/Silvanexum-sdk) with npm provenance, so each tarball is signed and linked to the commit and workflow run that built it. No code changes.

## 0.6.2

## 0.6.1

## 0.6.0

### Minor Changes

- 316f864: NVIDIA NIM support: `sx.gateway.nvidiaBaseUrl()` (hosted API catalog) and `sx.gateway.nimBaseUrl()` (self-hosted NIM), plus `"nvidia"` and `"nim"` as `sx.meter` providers, read like OpenAI usage. The Python SDK gets the same (`nvidia_base_url()`, `nim_base_url()`, `usage_from_response("nvidia" | "nim", ...)`).

## 0.5.0

### Minor Changes

- 54384c2: SDK-only metering (`sx.meter`): report provider usage and run budget pre-flight checks without putting a proxy in your request path. `track()` wraps a provider call, reads usage off its response (OpenAI, Anthropic, Gemini) and reports it, never breaking the caller. Gateway: Anthropic and Gemini base URLs, streaming on every provider, per-customer/agent breakdowns in `usage()`.

## 0.3.0

## 0.2.2

### Patch Changes

- a97d74c: Docs: reposition as Silvanexum, the spend-control plane for AI agents. READMEs
  and package descriptions now lead with the FinOps flow (budget caps with
  enforcement + `spending.summary` cost attribution, and the zero-code gateway),
  replacing the older "proof-ranked agent platform" framing. No API changes.

## 0.2.1

## 0.2.0

### Minor Changes

- c04fe76: Add Agent FinOps resources: `sx.budgets` (create/list/get/update/delete/status),
  `sx.spending` (summary/trends/meshTrace), and `sx.gateway` (zero-code capture —
  `openaiBaseUrl()` + `usage()`). Types are generated from the backend Zod contracts.
  The Python SDK (`silvanexum`) gains the equivalent `budgets` / `spending` surface.
- ba1d743: Initial release of the Silvanexum TypeScript SDK. Ergonomic, typed client over
  the proof-ranked agent platform API — agents, signed runs, templates,
  connectors, marketplace, wallet/credits, suites, keys, models, and team. Types
  are generated from the API's Zod contracts. Dual ESM + CJS, Node ≥ 20.
- 30ae916: Add the Silvanexum MCP server (`@silvanexum/mcp`, `npx -y @silvanexum/mcp`) —
  proof-ranked agent discovery, signed runs, reputation, and credit-metered
  execution as MCP tools. SDK type coverage expanded: marketplace, wallet/payout,
  suite, and agent-version views are now generated from backend Zod contracts
  (previously hand-mirrored), dropping approximate types from 22 to 6.

### Patch Changes

- aa19201: M19 — package distribution hardening.

  - Fix Python codegen: contract fields that are Python reserved words (e.g. the
    `from` field on AuditLogQuery / FleetMetricsQuery) are now emitted with a safe
    attribute alias (`from_`) pinned to the wire name via a pydantic
    `Field(alias="from")`, with `populate_by_name=True`. `import silvanexum` no
    longer raises SyntaxError; the JSON wire shape is unchanged.
  - Release pipeline: changeset-gated publish of @silvanexum/sdk + @silvanexum/mcp
    to npm with provenance (OIDC), silvanexum + silvanexum-mcp to PyPI via Trusted
    Publishing (sigstore attestations), and the M17 VSIX to VS Code Marketplace +
    Open VSX. CI runs the full PM matrix (npm/pnpm/yarn/bun · pip/uv/poetry) clean
    install + import, plus a CycloneDX SBOM. Registry pushes are inert until the
    publishing secrets/Environments are configured.
