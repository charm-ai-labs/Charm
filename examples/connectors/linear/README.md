# Optional Linear Connector

This package demonstrates adding a sixth OAuth2 bearer service without changing Core,
Runner or Store. It is an authoring example, not a preconfigured or live-verified integration.

Validate `connector.json`, have the deployment operator install it and configure their
Linear OAuth App in Nango, then merge `auth.fragment.yaml` into a complete Agent.
The fragment is not a standalone publishable manifest. The existing MCP example client
can call `linear__get-viewer` with `{"input": {}}` using the execution session.

The tool requests the `read` scope and uses a fixed GraphQL query for only the viewer's
ID and name. It exposes no arbitrary GraphQL or HTTP proxy. The API endpoint and viewer
query are documented at https://linear.app/developers/graphql.

Add an appropriately licensed official Linear PNG as `logo_png` before contributing
this package to a hosted catalog. The example intentionally contains no OAuth credentials.

Full authoring, operator installation and security guidance: `docs/guides/connectors.mdx`.
