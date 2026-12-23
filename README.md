# TaIQ Host Monitor

`taiq-host-monitor` is a Python library, Click CLI, and optional REST/WebSocket server for host and sandbox resource monitoring. It runs on Windows, macOS, and Linux. The base snapshot uses `psutil` for CPU, memory, swap, storage, network, and process data. Disk and network rates become available after the second snapshot.

```bash
pip install -e .
host-monitor snapshot
host-monitor snapshot --hardware --gpu
host-monitor watch --interval 2
```

The Python API keeps counter baselines in one `Monitor` instance:

```python
from host_monitor import Monitor

monitor = Monitor()
first = monitor.snapshot(processes=True)
next_snapshot = monitor.snapshot(hardware=True, gpu=True)
```

For server mode install `taiq-host-monitor[server]` and run:

```bash
HOST_MONITOR_TOKEN=<secret> host-monitor serve --host 127.0.0.1 --port 8765
curl -H "Authorization: Bearer <secret>" http://127.0.0.1:8765/api/snapshot
```

`/health` is unauthenticated. `/api/snapshot` and `/ws` require the bearer token if configured. A non-loopback listener requires a token. The WebSocket streams a snapshot every two seconds by default; `interval` can be 0.5–60 seconds. Keep the listener on loopback when accessing it over SSH.

The snapshot records the detected environment (`host`, `docker`, `kubernetes`, `ate`, or generic `container`) and Linux cgroup memory, CPU and PID limits when readable. A control plane can separately supply an environment hint; the hint does not overwrite what the process detected. Optional NVML and hardware probes are enabled with `--gpu` and `--hardware`. GPU metrics depend on device visibility and driver permissions. Process command lines are intentionally excluded from default snapshots because they may contain credentials.

The TaIQ integration lives in `forgeiq/plugins/common/monitor`. Its VM adapter starts a loopback server over SSH, transfers this package into `/tmp/taiq-host-monitor` on Unix or the remote temporary directory on Windows if missing, and returns a one-time SSH snapshot when server setup is unavailable. The common `MonitorTarget` and `MonitorAdapter` contract supports future Proc, Docker, Kubernetes and ATE adapters.
