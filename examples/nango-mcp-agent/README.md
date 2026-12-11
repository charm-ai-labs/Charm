# Managed OAuth MCP example

This read-only Agent uses the normal Store Connect dialog, then calls the GitHub
repository tool through a per-run Nango Agent Session. It does not modify a repository
or require an LLM key. This validates the authorization and tool execution path before
adding tool selection to a model-driven Agent.

The platform operator enables the `github` Nango Cloud managed integration and configures
it in both Store and Runner. Keep the Environment API key in those servers' secret stores.
The Agent receives only `CHARM_NANGO_MCP_URL` and `CHARM_NANGO_SESSION_TOKEN`.

`auth.mode: mcp` opts into managed tools. Every provider must declare an explicit `tools`
allowlist. The default `tokens` mode and its OAuth scopes remain available for Agents
that call provider APIs directly; the two permission models must not be mixed.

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
