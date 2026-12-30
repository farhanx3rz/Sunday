"""Outbound-only WebSocket transport with bounded reconnect and OFFLINE LOCK gate."""
from __future__ import annotations

import asyncio
import json
import logging
import ssl
from typing import Awaitable, Callable

import websockets

logger = logging.getLogger("sunday_worker.transport")


class WorkerTransport:
    def __init__(
        self,
        config,
        credential: str,
        on_message: Callable[[dict, Callable[[dict], Awaitable[None]]], Awaitable[None]],
        offline_locked: Callable[[], bool],
        on_connected: Callable[[Callable[[dict], Awaitable[None]]], Awaitable[None]] | None = None,
        on_offline_lock: Callable[[], None] | None = None,
    ) -> None:
        self.config, self.credential, self.on_message, self.offline_locked = config, credential, on_message, offline_locked
        self.connected = False
        self._stopping = False
        self.on_connected = on_connected
        self.on_offline_lock = on_offline_lock

    def _trigger_offline_lock_cleanup(self) -> None:
        if self.on_offline_lock is not None:
            try:
                self.on_offline_lock()
            except Exception:
                pass

    async def run(self) -> None:
        self.config.validate()
        delay = 1.0
        while not self._stopping:
            if self.offline_locked():
                self.connected = False
                self._trigger_offline_lock_cleanup()
                await asyncio.sleep(1)
                continue
            headers = {"Authorization": f"Bearer {self.credential}", "x-sunday-device-id": self.config.device_id, "x-sunday-device-epoch": str(self.config.credential_epoch)}
            try:
                tls_context = (
                    ssl.create_default_context(cafile=self.config.tls_ca_file)
                    if self.config.tls_ca_file
                    else (ssl.create_default_context() if self.config.cloud_url.lower().startswith("wss://") else None)
                )
                max_size = int(getattr(self.config, "ws_max_message_size", 1024 * 1024) or 1024 * 1024)
                connect_kwargs: dict = {"additional_headers": headers, "max_size": max_size}
                if tls_context is not None:
                    connect_kwargs["ssl"] = tls_context
                async with websockets.connect(self.config.cloud_url, **connect_kwargs) as socket:
                    self.connected, delay = True, 1.0
                    send_lock = asyncio.Lock()
                    sem = asyncio.Semaphore(max(1, int(getattr(self.config, "max_concurrent_tasks", 8) or 8)))
                    pending_tasks: set[asyncio.Task[None]] = set()
                    transport_error: list[BaseException] = []

                    async def send(payload: dict) -> None:
                        # Protocol objects only; callers never receive a socket or
                        # a general network primitive.
                        encoded = json.dumps(payload, separators=(",", ":"), default=str)
                        async with send_lock:
                            await socket.send(encoded)

                    async def _dispatch_task(msg_data: dict) -> None:
                        async with sem:
                            try:
                                await self.on_message(msg_data, send)
                            except asyncio.CancelledError:
                                raise
                            except (OSError, websockets.WebSocketException) as exc:
                                if not transport_error:
                                    transport_error.append(exc)
                                try:
                                    await socket.close(code=1011, reason="transport error")
                                except Exception:
                                    pass
                            except Exception:
                                logger.exception("unhandled exception in concurrent worker task")

                    if self.on_connected:
                        await self.on_connected(send)

                    # Poll the durable lock signal while the control channel
                    # is idle.  Waiting solely for an inbound frame leaves an
                    # established connection alive indefinitely after lock.
                    try:
                        while True:
                            if transport_error:
                                raise transport_error[0]
                            if self.offline_locked():
                                try:
                                    await socket.close(code=1008, reason="OFFLINE LOCK")
                                finally:
                                    self.connected = False
                                    self._trigger_offline_lock_cleanup()
                                break
                            try:
                                message = await asyncio.wait_for(socket.recv(), timeout=1.0)
                            except asyncio.TimeoutError:
                                if transport_error:
                                    raise transport_error[0]
                                continue
                            parsed_msg = json.loads(message)
                            if isinstance(parsed_msg, dict) and parsed_msg.get("message_type") in {"device.task", "device.stream_signal"}:
                                task = asyncio.create_task(_dispatch_task(parsed_msg))
                                pending_tasks.add(task)
                                task.add_done_callback(pending_tasks.discard)
                            else:
                                try:
                                    await self.on_message(parsed_msg, send)
                                except (ValueError, TypeError, KeyError) as msg_exc:
                                    logger.warning("ignoring malformed inbound worker control frame (%s: %s)", type(msg_exc).__name__, msg_exc)
                    finally:
                        if pending_tasks:
                            for t in list(pending_tasks):
                                if not t.done():
                                    t.cancel()
                            await asyncio.gather(*pending_tasks, return_exceptions=True)
            except (OSError, websockets.WebSocketException, json.JSONDecodeError) as exc:
                self.connected = False
                logger.warning("device control channel unavailable (%s: %s); reconnecting if permitted", type(exc).__name__, exc)
                if not self._stopping and not self.offline_locked():
                    await asyncio.sleep(delay)
                    delay = min(delay * 2, 30.0)

    def stop(self) -> None:
        self._stopping = True
