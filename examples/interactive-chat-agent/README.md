# Scoped interactive chat

This is the migration of the MIT-licensed Interactive Chat Agent by John. It
retains multi-turn history, disables automatic model retries and replaces raw Google
token access with one declared `google__get-userinfo` operation. It requests
basic identity/profile scopes, not Gmail access.

For local testing, supply `OPENAI_API_KEY` through your environment and confirm
that your provider offers `gpt-6.1-terra`. Check pricing before sending requests.
Never include a key in the bundle. This example declares a personal model key,
so use it locally or upload a private draft. A public hosted release requires a
separately approved model integration and a new build without personal keys.
The application calls Google through its scoped Connector before sending a
text request. The model receives no tool definitions. Direct Terra tool calls
would require the Responses API.

Use an SDK/platform containing Google Connector 1.0.1. Provider credentials stay
in Nango; the Agent receives only its short-lived run-bound MCP session. No
Google Client Secret, refresh token or access token belongs in this bundle.
The platform runtime supplies MCP v1 and httpx. The bundle retains the original
Agent's langchain-core and langchain-openai requirements for worker installation.

When publishing a migration, retain the existing Agent ID in the deployment
manifest and publish a new version. Never rewrite a published historical version
or move installation pointers before verifying the new version. Existing users
must approve the new tool policy and, if needed, grant the identity scopes.

Acceptance: connect/allow, send a message, verify a multi-turn reply, verify an
undeclared tool is denied and confirm no provider token reaches the Agent. This
sample does not claim native process Pause/Resume or exactly-once external writes.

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
