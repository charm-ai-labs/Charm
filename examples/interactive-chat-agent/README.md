# Scoped interactive chat

This is the migration of the MIT-licensed Interactive Chat Agent by John. It
retains multi-turn history and the managed LLM proxy, and replaces raw Google
token access with one declared `google__get-userinfo` operation. It requests
basic identity/profile scopes, not Gmail access.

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
