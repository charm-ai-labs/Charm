from abc import ABC, abstractmethod
from typing import Any, AsyncGenerator, Awaitable, Callable, Dict, Optional

from pydantic import BaseModel, ConfigDict, Field

ResourceObserver = Callable[[str, str, str, str | None], Awaitable[None]]


class RunConfig(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    agent_id: str
    run_id: str
    input_payload: Dict[str, Any]
    env_vars: Dict[str, str]
    file_urls: Dict[str, str]
    script_content: str
    host_artifact_path: str
    host_cache_dir: str
    local_source_path: Optional[str] = None
    local_sdk_path: Optional[str] = None
    bundle_local_path: Optional[str] = None
    image: Optional[str] = None
    lifecycle: str = "serverless"
    timeout_seconds: Optional[int] = None
    supabase_client: Optional[Any] = None
    # Trusted host callback. Never serialize operator metadata into a workload.
    resource_observer: Optional[ResourceObserver] = Field(default=None, exclude=True, repr=False)


class ExecutionBackend(ABC):
    async def cancel(self, run_id: str) -> bool:
        """Stop this backend's specific execution and confirm it has stopped."""
        return False

    @abstractmethod
    async def stream_logs(self, config: RunConfig) -> AsyncGenerator[str, None]:
        if False:
            yield ""
        raise NotImplementedError

    @abstractmethod
    async def cleanup(self, run_id: str):
        pass
