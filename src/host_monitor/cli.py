"""Click command line for snapshots, watch mode, and the optional server."""

from __future__ import annotations

import json
import time

import click

from .collector import Monitor


@click.group()
def main() -> None:
    """Inspect host, VM, or container resource use."""


@main.command()
@click.option("--processes/--no-processes", default=True)
@click.option("--hardware", is_flag=True, help="Probe sensors and CPU model when available.")
@click.option("--gpu", is_flag=True, help="Probe NVIDIA NVML when available.")
@click.option("--limit", default=50, type=click.IntRange(0, 500))
@click.option("--environment", type=click.Choice(["vm", "proc", "docker", "kubernetes", "ate"]))
def snapshot(processes: bool, hardware: bool, gpu: bool, limit: int, environment: str | None) -> None:
    """Print one JSON snapshot."""
    click.echo(json.dumps(Monitor().snapshot(processes=processes, hardware=hardware,
                                             gpu=gpu, limit=limit, environment_hint=environment), separators=(",", ":")))


@main.command()
@click.option("--interval", default=2.0, type=click.FloatRange(min=0.5))
@click.option("--processes/--no-processes", default=True)
@click.option("--hardware", is_flag=True)
@click.option("--gpu", is_flag=True)
@click.option("--environment", type=click.Choice(["vm", "proc", "docker", "kubernetes", "ate"]))
def watch(interval: float, processes: bool, hardware: bool, gpu: bool, environment: str | None) -> None:
    """Print newline-delimited JSON snapshots until interrupted."""
    monitor = Monitor()
    try:
        while True:
            click.echo(json.dumps(monitor.snapshot(processes=processes, hardware=hardware, gpu=gpu,
                                                   environment_hint=environment),
                                  separators=(",", ":")))
            time.sleep(interval)
    except KeyboardInterrupt:
        pass


@main.command()
@click.option("--host", default="127.0.0.1", show_default=True)
@click.option("--port", default=8765, type=click.IntRange(1, 65535), show_default=True)
@click.option("--token", envvar="HOST_MONITOR_TOKEN", help="Bearer token for REST and WebSocket.")
def serve(host: str, port: int, token: str | None) -> None:
    """Serve authenticated REST snapshots and a WebSocket stream."""
    if host not in {"127.0.0.1", "::1", "localhost"} and not token:
        raise click.UsageError("HOST_MONITOR_TOKEN is required for a non-loopback listener")
    try:
        import uvicorn
        from .server import create_app
    except ImportError as exc:
        raise click.ClickException("Install taiq-host-monitor[server] to run the server") from exc
    uvicorn.run(create_app(token), host=host, port=port, log_level="warning")
