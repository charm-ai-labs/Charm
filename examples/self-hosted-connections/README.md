# Five self-hosted connection examples

These examples use Charm-owned provider Apps and the operator's Nango instance.
The Agent needs only its scoped execution session. Operators configure the Apps;
ordinary users only Connect and Allow. Management credentials stay server-side.

Create a project directory, copy `check.py` and one of the five manifest files
into it, and rename the chosen manifest to `charm.yaml`. Use a platform/SDK that
contains the referenced Connector version. Then run `charm validate` and
`charm push` with your own Agent ID. Never copy an existing publisher's ID.

| Manifest | Declared tool | Read check |
| --- | --- | --- |
| `google.yaml` | `get-userinfo` | Basic account identity, without Gmail/Calendar access |
| `slack.yaml` | `get-team-info` | Workspace information |
| `github.yaml` | `get-repository` | The public `nangohq/nango` repository |
| `notion.yaml` | `get-bot-user` | Connected integration identity |
| `discord.yaml` | `get-user` | Connected account identity |

The common code discovers the one allowed tool and rejects other tools. It
reports success only after the provider operation completes; it does not display
account contents or log credentials. These are read examples, not certification
of every write operation or runtime. Discord Bot channel access additionally
requires server installation, server authority and resource-bound tool approval;
account login alone does not establish Bot access.

Acceptance: Connect/Allow, run, refresh and reuse the grant, then disconnect and
confirm a later run asks to connect again. Test another account cannot use the
grant and undeclared tools are rejected. Use staging before production. Provider
Apps, grants and configuration must be verified independently in each environment.

The five versioned Connector definitions in `src/charm/connectors/builtin/` are
the package-authoring examples. Follow `docs/guides/connectors.mdx` to add a
reviewed community Connector. Installing a package does not create its provider
App or prove that a provider login works. Unsupported Apps fail closed until an operator installs and configures their Connector.
