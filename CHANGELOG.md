# Changelog

## Unreleased

- Add declarative Connector packages, five built-in OAuth/tool examples, exact community
  connector version declarations, offline validation/install commands and an optional
  Linear example. Operator-reviewed packages drive tool policy, branding, scopes and
  request/response checks without executing third-party plugin code.

- Require patched certifi, AnyIO and PyJWT versions for TLS trust/hostname validation
  and asymmetric-key validation in authentication dependencies.

- Document self-hosted scoped MCP tools, per-Agent permission approval, five-provider
  operation coverage, session boundaries and migration from token-mode Agents. The
  existing MCP manifest and client contract also work with the self-hosted endpoint.

- Require the compatible MCP v1 maintenance line (`>=1.30.0,<2`) so inherited older
  installations cannot fail against current Pydantic or lack the Streamable HTTP
  client API. Test real imports instead of only mocked connection results.

- Expand managed connection discovery to the complete Nango catalog. Document OAuth,
  API-key and operator-setup paths separately, including the full dated inventory and
  actual verification limits. The CLI no longer warns merely because an integration
  is outside its former six-provider list. Existing token-mode behavior is retained.

- Add a framework-independent conversation Resume contract through
  `runtime.capabilities.resume_input_key`. The SDK and Runner normalize original task,
  recent conversation, partial output and interruption records into that verified
  free-form input. Ordinary invocations retain their existing inputs.
- Emit correlated tool start/completion/failure metadata without arguments or results.
- Resume starts a new execution; it does not freeze processes or guarantee exactly-once
  provider writes. Existing Agents retain Run and Stop until continuation support is
  verified and declared. No generic Pause capability is enabled.
- Deploy the server-only Resume context migration and matching Runner SDK/API/worker
  before enabling Store clients. This change does not publish a new package release.
