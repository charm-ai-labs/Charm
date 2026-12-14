import json
from types import SimpleNamespace

import pytest

from charm.adapters.custom import CharmCustomAdapter
from charm.contracts.uac import CharmConfig
from charm.core.callbacks import CharmCallbackHandler
from charm.core.wrapper import CharmWrapper
from charm.runner.continuation import RESUME_KEY, prepare_resume_inputs


def config(key="prompt"):
    return SimpleNamespace(
        runtime=SimpleNamespace(capabilities=SimpleNamespace(resume_input_key=key), telemetry=[]),
        interface=SimpleNamespace(input={"properties": {"prompt": {"type": "string"}}}),
    )


def test_resume_routes_original_task_and_interruption_records_into_declared_prompt():
    records = {"version": 1, "original_input": {"prompt": "Finish the report"},
               "partial_output": "Research complete", "tool_records_complete": False}
    payload = {"prompt": "Finish the report", "limit": 10, RESUME_KEY: records}
    result = prepare_resume_inputs(payload, config())
    assert RESUME_KEY not in result
    assert result["limit"] == 10
    assert "Research complete" in result["prompt"]
    assert "Verify the current external state" in result["prompt"]
    assert payload["prompt"] == "Finish the report"


def test_normal_agent_invocation_keeps_its_original_input():
    payload = {"repository": "owner/repo"}
    assert prepare_resume_inputs(payload, None) is payload


@pytest.mark.parametrize("settings", [None, config(None), config("repository")])
def test_fixed_argument_agents_fail_closed_instead_of_replaying_original_work(settings):
    with pytest.raises(ValueError, match="verified conversation Resume"):
        prepare_resume_inputs({RESUME_KEY: {"version": 1}}, settings)


def test_custom_agent_resumes_from_observed_work_instead_of_replaying_completed_action():
    actions = []

    def agent(prompt):
        if "Continuation records (JSON):\n" in prompt:
            context = json.loads(prompt.split("Continuation records (JSON):\n", 1)[1])
            assert context["partial_output"] == "Step one completed"
            actions.append("step-two")
        else:
            actions.append("step-one")
        return "Done"

    wrapper = CharmWrapper(CharmCustomAdapter(agent), config())
    wrapper.invoke({"prompt": "Do both steps"})
    result = wrapper.invoke({"prompt": "Do both steps", RESUME_KEY: {
        "version": 1, "partial_output": "Step one completed",
    }})
    assert result["status"] == "success"
    assert actions == ["step-one", "step-two"]


def test_parallel_tool_progress_is_correlated_without_arguments_or_results(monkeypatch):
    from charm.core.io import CharmEmitter

    events = []
    monkeypatch.setattr(CharmEmitter, "emit_tool_progress", lambda *args: events.append(args))
    callback = CharmCallbackHandler()
    callback.on_tool_start({"name": "first"}, "private-argument", run_id="one")
    callback.on_tool_start({"name": "second"}, "private-argument", run_id="two")
    callback.on_tool_end("private-result", run_id="one")
    callback.on_tool_error(RuntimeError("private-error"), run_id="two")
    assert events == [("first", "started", "one"), ("second", "started", "two"),
                      ("first", "completed", "one"), ("second", "failed", "two")]


def test_manifest_resume_input_must_be_a_public_string_field():
    data = {"version": "0.4", "persona": {"name": "Resume", "description": "Example"},
            "interface": {"input": {"properties": {"prompt": {"type": "string"}}}, "output": {}},
            "runtime": {"adapter": {"type": "custom", "entry_point": "main:run"},
                        "capabilities": {"resume_input_key": "repository"}}}
    with pytest.raises(ValueError, match="free-form string"):
        CharmConfig(**data)
    data["runtime"]["capabilities"]["resume_input_key"] = "prompt"
    assert CharmConfig(**data).runtime.capabilities.resume_input_key == "prompt"


@pytest.mark.parametrize("framework", ["langchain", "crewai", "langgraph"])
def test_continuation_prompt_reaches_each_framework_adapter(framework, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    module = pytest.importorskip(f"charm.adapters.{framework}")
    observed = []

    class Agent:
        def invoke(self, inputs, **_kwargs):
            observed.append(inputs)
            return {"output": "continued"}

        def kickoff(self, inputs):
            observed.append(inputs)
            return {"output": "continued"}

        def get_state(self, _config):
            return SimpleNamespace(next=())

    cls = {"langchain": "CharmLangChainAdapter", "crewai": "CharmCrewAIAdapter", "langgraph": "CharmLangGraphAdapter"}[framework]
    wrapper = CharmWrapper(getattr(module, cls)(Agent(), config()), config())
    assert wrapper.invoke({"prompt": "Original", RESUME_KEY: {"version": 1, "partial_output": "Already done"}})["status"] == "success"
    assert "Already done" in observed[0]["prompt"]
    assert RESUME_KEY not in observed[0]
