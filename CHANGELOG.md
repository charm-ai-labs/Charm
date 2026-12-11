# Changelog

## Unreleased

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
