"""Durable run cancellation shared by execution backends."""

import asyncio
import logging
from typing import AsyncGenerator

from .backend.base import ExecutionBackend, RunConfig
from .protocol import sse_pack

logger = logging.getLogger("charm.runner.cancellation")


async def cancellation_requested(config: RunConfig) -> bool:
    run_id = config.env_vars.get("CHARM_RUN_ID")
    client = config.supabase_client
    if not run_id or client is None:
        return False

    def read_status():
        query = client.table("runs").select("status").eq("id", run_id)
        user_id = config.env_vars.get("CHARM_USER_ID")
        if user_id:
            query = query.eq("user_id", user_id)
        result = query.maybe_single().execute()
        return result.data.get("status") if result.data else None

    try:
        return await asyncio.to_thread(read_status) in {"cancelling", "cancelled"}
    except Exception:
        logger.warning("Could not check cancellation for run %s; retrying.", run_id)
        return False


async def stream_with_cancellation(backend: ExecutionBackend, config: RunConfig) -> AsyncGenerator[str, None]:
    # A page disconnect is independent of an explicit, persisted Stop request.
    if await cancellation_requested(config):
        yield sse_pack("cancelled", {"run_id": config.run_id})
        return

    events: asyncio.Queue = asyncio.Queue()

    async def produce():
        try:
            async for event in backend.stream_logs(config):
                await events.put(event)
        except Exception as error:
            await events.put(error)
        finally:
            await events.put(None)

    async def monitor():
        while True:
            if await cancellation_requested(config):
                try:
                    if await backend.cancel(config.run_id):
                        await events.put(sse_pack("cancelled", {"run_id": config.run_id}))
                        return
                except Exception:
                    # Never report stopped until the backend confirms termination.
                    logger.warning("Cancellation not yet confirmed for run %s; retrying.", config.run_id)
            await asyncio.sleep(1)

    producer = asyncio.create_task(produce())
    watcher = asyncio.create_task(monitor())
    try:
        while True:
            event = await events.get()
            if event is None:
                if await cancellation_requested(config):
                    yield sse_pack("cancelled", {"run_id": config.run_id})
                return
            if isinstance(event, Exception):
                raise event
            yield event
            if '"type": "cancelled"' in event or '"type":"cancelled"' in event:
                return
    finally:
        producer.cancel()
        watcher.cancel()
        await asyncio.gather(producer, watcher, return_exceptions=True)
