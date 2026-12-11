"""Exercise real MCP imports; mocked provider tests cannot detect dependency drift."""

import subprocess
import sys


def test_mcp_runtime_imports_and_http_client_contract():
    result = subprocess.run([
        sys.executable, "-c",
        "import inspect; from mcp import ClientSession; "
        "from mcp.client.streamable_http import streamable_http_client; "
        "from mcp.server.fastmcp.utilities.func_metadata import func_metadata; "
        "assert 'http_client' in inspect.signature(streamable_http_client).parameters; "
        "assert callable(ClientSession) and callable(func_metadata)",
    ], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
