# Changelog

## Unreleased

### Hosted runtime

- Pin the managed OpenClaw CLI to 2026.12.21 and verify the matching model transport and required local agent flags during the image build. Local SDK installations are unchanged.

### 0.7.0rc2 candidate

- Check the pinned image before waking a stopped Fly machine. Check the machine, disk and pause state again after startup and resource registration. If the assignment changes, the job stops before sending its input.
- Add a single-operation hosted tool example. Distinguish preview usage from approved wallet holds and delayed supplier receipts. The SDK cannot enable a supplier or authorize a debit.
- Test this candidate using the exact wheel from TestPyPI. Stable publication requires a separate version change, verified deployment and release tag.

#### Included from the first candidate

- Report the installed package version consistently in Python and in the CLI. Validate the manifest format independently. Existing `0.4.x` manifests need no version change. Detect the final release when upgrading from a release candidate.

- Confirm the exact workspace before resuming a daemon. Respect manual pauses. Let the host record a managed execution without serializing the callback into an Agent.

- Allow a managed OpenClaw draft to request the reviewed Terra, Sol or Astra IDs with a matching model and a separate foreground Responses approval. Existing defaults and personal credentials are unchanged. Hermes managed jobs still require a Chat Completions model.

- Support stateless Responses calls and streaming on separately approved custom Staging routes. Add trial helpers for Brave Search, Serper, Browserless and JigsawStack. Hosted access and wallet settlement remain disabled by default.

- Add opt-in Staging helpers for Tavily basic search and Firecrawl single-page reads with an approved Runner. No provider key is exposed to Agents.

- Accept short-lived custom daemon job sessions in managed SDK requests. Keep the original session and UUID4 intact. Native engine tokens remain separate.

- Allow managed foreground jobs in private daemon manifests for matching test Runners. Personal keys, unsupported images and conflicting native model settings remain blocked.

- Verify daemon ownership and the mounted workspace before reuse or control. A missing or mismatched binding now blocks the operation until reviewed. Deploy the matching Runner for automatic low-balance pauses.

- Document private draft uploads for projects with personal key declarations and the Store restrictions on publishing, purchase and version changes.

- Default OpenClaw to `gpt-6.1-terra` when `runtime.config.model` is omitted, including in older projects run with this SDK. The adapter, launchers, schema and starters agree. Set a model explicitly to keep a previous choice. Check pricing and Responses API support before upgrading. Hermes examples use the OpenRouter ID `openai/gpt-6.1-terra`. The interactive chat example uses Terra without custom sampling or automatic retries. A model name does not grant hosted access or authorize charges.

- Support streaming, function declarations and reasoning effort on approved managed test routes. An incomplete stream raises an error without retrying.

- Add optional `runtime.managed_model` and a single-attempt client for approved test runs. The candidate Runner stops injecting shared provider credentials. Existing agents that relied on implicit keys need an explicit supported credential or a newly approved version before rollout.

- Keep files on failed scaffolding and check template destinations before writing. Use regular manifest and ignore files. An unreadable `.charmignore` now stops packaging.

- Align the release tutorials, manifest examples and template guide with draft uploads and hosted runtime checks. Fix offline Python scaffolding and preserve nested YAML fields during interactive setup. Stop if the Agent ID cannot be saved. Bundles now exclude `.env.*`, `credentials.json`, `.charmignore` and `.gitignore` by default and honor trailing slashes on directory exclusions.

- Align editor completion for release notes and persistent data contracts with the SDK. Document ended rollouts, withdrawal recovery and the difference between a switch and a successful first run.

- Document the Store preview’s single installed version in the Agent header, version confirmation buttons and when automatic updates take effect.

- Accept optional top-level `release_notes` in `charm.yaml`. The CLI flag overrides it for a single upload. Existing manifests need no changes.

- Recover interrupted scoped writes with a conditional journal. Verify the exact daemon build and persistent state before completing managed transitions. Pair with the release recovery migration and matching Runner. No automatic cross-schema migration is provided.

- Add `charm push --draft` and `--release-notes`. Report pending registration separately from publication.
- Add the optional `runtime.capabilities.data_schema` compatibility declaration.
- Verify scoped workspace backups and stage conflict-free OpenClaw changes before activation. Older unverified snapshots require manual recovery. Deploy alongside the matching Store database and Runner changes.

## 0.6.1 — 2026-12-14

- Require Python 3.11 or newer and refresh the development lockfile. This removes
  the Python 3.10 CrewAI dependency branch that selected unpatched Pillow 12.3.
  Production runtime builds continue to use Python 3.12. Version 0.6.1 supersedes
  the 0.6.0 TestPyPI-only candidate; no 0.6.0 production package was published.

- Require patched GitPython (>=3.1.59) for repository operations, including installations
  that inherit an older runtime environment.

- Require a manual production runtime-image build from an exact SDK commit on main.
  Version runtime tags by SDK commit and verify image revision and MCP compatibility;
  Core merges no longer replace production runtime tags automatically.

- Publish a developer-facing supported-App/tool matrix and explicit request/contribution
  paths, distinguishing bundled coverage from deployment availability.

- **Breaking:** Retire raw OAuth token authentication in hosted publishing and execution.
  OAuth Agents must explicitly use MCP mode and reviewed tool allowlists. Historical
  pinned/rollback versions are blocked too. Migrate code and publish a verified new
  version before upgrading the platform; unpublish Agents awaiting a larger rewrite.
- Add Google Connector 1.0.1 with read-only account identity and a migrated interactive
  chat example retaining conversation history and managed LLM access. Update manifests
  pinned to Google Connector 1.0.0 before activating the new package. Provider grants
  stay on the broker. The CLI's existing Git URL credential stripping is regression-tested.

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

- Discover operator-installed self-hosted Connectors through the platform catalog.
  Custom integration IDs remain supported without a hardcoded offline allowlist.

- Add a framework-independent conversation Resume contract through
  `runtime.capabilities.resume_input_key`. The SDK and Runner normalize original task,
  recent conversation, partial output and interruption records into that verified
  free-form input. Ordinary invocations retain their existing inputs.
- Emit correlated tool start/completion/failure metadata without arguments or results.
- Resume starts a new execution; it does not freeze processes or guarantee exactly-once
  provider writes. Existing Agents retain Run and Stop until continuation support is
  verified and declared. No generic Pause capability is enabled.
- Deploy the server-only Resume context migration and matching Runner SDK/API/worker
  before enabling Store clients.
