"""Shared with the standalone launchers, which can run before the SDK is loaded."""

TERRA_MODEL = "gpt-6.1-terra"
DEFAULT_OPENCLAW_MODEL = TERRA_MODEL
MANAGED_RESPONSES_MODELS = frozenset({TERRA_MODEL, "gpt-6.1-sol", "gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.3-astra"})


def configure_openclaw_model(
    config: dict, model: str, proxy_base: str, proxy_key: str, provider: str = "openai"
) -> None:
    """Use the selected model without treating a model name as a credential."""
    selected = model.strip() or DEFAULT_OPENCLAW_MODEL
    defaults = config.setdefault("agents", {}).setdefault("defaults", {})
    if not proxy_base or not proxy_key:
        defaults["model"] = {"primary": selected if "/" in selected else "openai/" + selected}
        return
    model_id = selected.split("/", 1)[-1]
    defaults["model"] = {"primary": f"{provider}/{model_id}"}
    # Other providers retain their existing transport. Only a managed job
    # receives a job-scoped proxy key and the managed Responses endpoint.
    responses = model_id == TERRA_MODEL or (proxy_key.startswith("job.") and model_id in MANAGED_RESPONSES_MODELS)
    config.setdefault("models", {}).setdefault("providers", {})[provider] = {
        "baseUrl": proxy_base,
        "apiKey": proxy_key,
        "api": "openai-responses" if responses else "openai-completions",
        "models": [{"id": model_id, "name": model_id}],
    }
