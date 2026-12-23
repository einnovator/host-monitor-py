"""Loopback-first REST and WebSocket monitor server."""

from __future__ import annotations

import asyncio
import os
import secrets

from fastapi import FastAPI, Header, HTTPException, Query, WebSocket, WebSocketDisconnect
from typing import Literal

from .collector import Monitor


def create_app(token: str | None = None) -> FastAPI:
    app = FastAPI(title="TaIQ Host Monitor", docs_url=None, redoc_url=None)
    secret = token if token is not None else os.environ.get("HOST_MONITOR_TOKEN", "")
    monitor = Monitor()
    lock = asyncio.Lock()

    def authorize(value: str | None) -> None:
        if secret and not secrets.compare_digest(value or "", f"Bearer {secret}"):
            raise HTTPException(status_code=401, detail="Monitor token required")

    @app.get("/health")
    def health():
        return {"ok": True}

    @app.get("/api/snapshot")
    async def snapshot(authorization: str | None = Header(default=None),
                       processes: bool = True, hardware: bool = False, gpu: bool = False,
                       environment: Literal["vm", "proc", "docker", "kubernetes", "ate"] | None = None):
        authorize(authorization)
        async with lock:
            return await asyncio.to_thread(monitor.snapshot, processes=processes, hardware=hardware, gpu=gpu,
                                           environment_hint=environment)

    @app.websocket("/ws")
    async def stream(socket: WebSocket, interval: float = Query(default=2, ge=0.5, le=60),
                     processes: bool = True, hardware: bool = False, gpu: bool = False,
                     environment: Literal["vm", "proc", "docker", "kubernetes", "ate"] | None = None):
        try:
            authorize(socket.headers.get("authorization"))
        except HTTPException:
            await socket.close(code=1008)
            return
        await socket.accept()
        try:
            while True:
                async with lock:
                    result = await asyncio.to_thread(monitor.snapshot, processes=processes,
                                                     hardware=hardware, gpu=gpu, environment_hint=environment)
                await socket.send_json(result)
                await asyncio.sleep(interval)
        except (WebSocketDisconnect, RuntimeError):
            return

    return app
