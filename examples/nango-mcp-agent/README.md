# Self-hosted OAuth MCP example

This read-only Agent uses the normal Store Connect dialog, then calls the GitHub
repository tool through a per-run Charm broker session. It does not modify a repository
or require an LLM key. This validates the authorization and tool execution path before
adding tool selection to a model-driven Agent.

The platform operator installs the GitHub Connector and configures an operator-owned
GitHub OAuth App in self-hosted Nango. Management credentials remain server-side.
The Agent receives only `CHARM_NANGO_MCP_URL` and `CHARM_NANGO_SESSION_TOKEN`.

`auth.mode: mcp` requires an explicit `tools` allowlist and an installed Connector.
Raw-token mode is retired; Agent code must call the scoped broker instead of receiving
provider credentials. See `examples/self-hosted-connections` for all five providers.

For a framework-based Agent, fetch the MCP server's tool definitions each run and add
those tools to the Agent's existing tools. This example pins one read-only tool so the
end-to-end check is deterministic. Other tools must be declared in the manifest first.

Run in Store, connect GitHub, and submit `nangohq/nango`. Confirm the success reply,
refresh and reuse the connection, then disconnect it from Connected apps and run again.
The next run should prompt for authorization. Private repositories may also require
organization approval or additional provider permissions.

The Store presents interactive input as chat. A greeting such as `hi` checks the default
public repository `nangohq/nango`; a valid `owner/repository` checks that repository.
Every success reply follows a real tool call and names the repository that was read.
Provider/session errors still fail the run; input handling never converts them to success.

## Test a release

Use a separate test project for each Agent. Review the code before validation.
Check that `charm push --help` includes `--draft` and `--release-notes` and
confirm the target account and Store environment before uploading.

```bash
charm validate .
charm auth whoami
charm push . --dry-run
charm push . --draft
```

The preview can write a missing top-level `id`. Keep it for subsequent uploads.
Increment `persona.version` and update the optional top-level `release_notes`
for each new build. A plain push can publish immediately. Use Studio to review
the draft and its tools before expanding access. Test consent, disconnect
and reconnect on a listed test Agent with a disposable provider account.
