import base64
import gzip
import json
import re
from pathlib import Path

from charm.contracts.uac import DEFAULT_OPENCLAW_MODEL, OpenClawConfig
from charm.runner.backend.fly_io import FlyIoBackend
from charm.runner.script_builder import BashScriptBuilder


def test_openclaw_defaults_and_explicit_model():
    schema = Path(__file__).parents[1] / "src/charm/contracts/uac.v0.4.2.schema.json"
    model = json.loads(schema.read_text())["$defs"]["OpenClawConfig"]["properties"]["model"]
    assert model["default"] == OpenClawConfig().model == DEFAULT_OPENCLAW_MODEL == "gpt-4o"
    assert OpenClawConfig(model="custom/model").model == "custom/model"


def test_generated_openclaw_scripts_share_the_sdk_default():
    script = BashScriptBuilder.generate({}, {}, {}, adapter_type="openclaw")
    encoded = re.search(r"echo '([A-Za-z0-9+/=]+)' \| base64 -d \| python3", script)
    assert encoded
    patch = base64.b64decode(encoded[1]).decode()
    daemon = base64.b64decode(FlyIoBackend()._generate_bootstrap_script()).decode()
    server = daemon.split("'PYEOF'\n", 1)[1].split("\nPYEOF", 1)[0]
    packed = re.search(r'gzip.decompress\(base64.b64decode\("([A-Za-z0-9+/=]+)"\)\)', server)
    assert packed
    for source in (patch, gzip.decompress(base64.b64decode(packed[1])).decode()):
        compile(source, "<generated>", "exec")
        assert DEFAULT_OPENCLAW_MODEL in source
        assert "__DEFAULT_OPENCLAW_MODEL__" not in source
