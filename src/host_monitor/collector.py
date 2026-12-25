"""Portable psutil snapshots with optional platform probes."""

from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import platform
import socket
import subprocess
import time
from typing import Any

import psutil


def _read(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return ""


def detect_environment() -> dict[str, Any]:
    """Report the host/container boundary without claiming host metrics are container metrics."""
    system = platform.system().lower()
    result: dict[str, Any] = {"os": system, "kind": "host", "container": None}
    if system != "linux":
        return result
    cgroup = _read("/proc/self/cgroup")
    if os.environ.get("KUBERNETES_SERVICE_HOST"):
        result.update(kind="kubernetes", container="kubernetes")
    elif os.environ.get("ATE_TARGET_ACTOR") or "atelet" in cgroup or "agent-substrate" in cgroup:
        result.update(kind="ate", container="ate")
    elif Path("/.dockerenv").exists() or "docker" in cgroup or "containerd" in cgroup:
        result.update(kind="docker", container="docker")
    elif cgroup and ("kubepods" in cgroup or "podman" in cgroup):
        result.update(kind="container", container="podman" if "podman" in cgroup else "kubernetes")
    return result


def _cgroup() -> dict[str, Any] | None:
    if platform.system() != "Linux":
        return None
    root = Path("/sys/fs/cgroup")
    if not root.exists():
        return None
    value: dict[str, Any] = {}
    for key, file in {"memory_limit_bytes": "memory.max", "memory_used_bytes": "memory.current",
                      "swap_limit_bytes": "memory.swap.max", "swap_used_bytes": "memory.swap.current",
                      "cpu_quota": "cpu.max", "cpu_stats": "cpu.stat", "pids_limit": "pids.max",
                      "pids_current": "pids.current"}.items():
        raw = _read(str(root / file))
        if raw:
            value[key] = raw if key in {"cpu_quota", "cpu_stats"} else (int(raw) if raw.isdigit() else None)
    # cgroup v1 is still used on some Docker and Kubernetes hosts.
    v1 = {"memory_limit_bytes": "/sys/fs/cgroup/memory/memory.limit_in_bytes",
          "memory_used_bytes": "/sys/fs/cgroup/memory/memory.usage_in_bytes",
          "cpu_quota_us": "/sys/fs/cgroup/cpu/cpu.cfs_quota_us",
          "cpu_period_us": "/sys/fs/cgroup/cpu/cpu.cfs_period_us"}
    for key, file in v1.items():
        if key not in value and _read(file).lstrip("-").isdigit():
            value[key] = int(_read(file))
    quota = value.get("cpu_quota", "").split()
    if len(quota) == 2 and quota[0].isdigit() and quota[1].isdigit() and int(quota[1]):
        value["cpu_limit_cores"] = round(int(quota[0]) / int(quota[1]), 3)
    elif value.get("cpu_quota_us", -1) > 0 and value.get("cpu_period_us", 0) > 0:
        value["cpu_limit_cores"] = round(value["cpu_quota_us"] / value["cpu_period_us"], 3)
    if value.get("memory_limit_bytes", 0) > (1 << 60):
        value["memory_limit_bytes"] = None  # cgroup v1 unlimited sentinel
    if value.get("memory_limit_bytes") and value.get("memory_used_bytes") is not None:
        value["memory_percent"] = round(100 * value["memory_used_bytes"] / value["memory_limit_bytes"], 1)
    return value or None


def _gpu_nvidia() -> list[dict[str, Any]]:
    try:
        import pynvml  # type: ignore[import-not-found]
        pynvml.nvmlInit()
    except (ImportError, OSError, Exception):
        return []
    rows = []
    try:
        for index in range(pynvml.nvmlDeviceGetCount()):
            try:
                handle = pynvml.nvmlDeviceGetHandleByIndex(index)
                memory = pynvml.nvmlDeviceGetMemoryInfo(handle)
                utilization = pynvml.nvmlDeviceGetUtilizationRates(handle)
                rows.append({"index": index, "vendor": "NVIDIA", "name": str(pynvml.nvmlDeviceGetName(handle)),
                             "utilization_percent": utilization.gpu, "memory_percent": utilization.memory,
                             "memory_total_bytes": memory.total, "memory_used_bytes": memory.used,
                             "temperature_c": pynvml.nvmlDeviceGetTemperature(handle, pynvml.NVML_TEMPERATURE_GPU)})
            except Exception as exc:
                rows.append({"index": index, "error": str(exc)})
    finally:
        pynvml.nvmlShutdown()
    return rows


def _gpu_inventory() -> list[dict[str, Any]]:
    """Best-effort hardware names for GPUs without an available metrics driver."""
    system = platform.system()
    try:
        if system == "Darwin":
            output = subprocess.run(["system_profiler", "SPDisplaysDataType", "-json"],
                                    capture_output=True, text=True, timeout=8, check=True).stdout
            import json
            return [{"index": index, "vendor": "Apple" if "Apple" in str(row.get("spdisplays_vendor")) else None,
                     "name": row.get("sppci_model") or row.get("_name"),
                     "cores": int(row["sppci_cores"]) if str(row.get("sppci_cores", "")).isdigit() else None,
                     "driver": "system_profiler"}
                    for index, row in enumerate(json.loads(output).get("SPDisplaysDataType", []))]
        if system == "Windows":
            command = ("Get-CimInstance Win32_VideoController | "
                       "Select-Object Name,AdapterRAM,DriverVersion | ConvertTo-Json -Compress")
            output = subprocess.run(["powershell", "-NoProfile", "-Command", command],
                                    capture_output=True, text=True, timeout=8, check=True).stdout
            import json
            parsed = json.loads(output) if output.strip() else []
            return [{"index": index, "name": row.get("Name"), "memory_total_bytes": row.get("AdapterRAM"),
                     "driver_version": row.get("DriverVersion"), "driver": "WMI"}
                    for index, row in enumerate(parsed if isinstance(parsed, list) else [parsed])]
        if system == "Linux":
            output = subprocess.run(["lspci", "-mm"], capture_output=True, text=True, timeout=3, check=True).stdout
            rows = [line for line in output.splitlines() if '"VGA compatible controller"' in line or '"3D controller"' in line]
            return [{"index": index, "name": line.split('"')[3] if len(line.split('"')) > 3 else line,
                     "driver": "PCI inventory"} for index, line in enumerate(rows)]
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return []


def _rates(current: dict[str, Any], previous: dict[str, Any], elapsed: float, names: tuple[str, ...]) -> dict[str, float]:
    if elapsed <= 0 or not previous:
        return {}
    return {f"{name}_per_second": round(max(0, getattr(current, name) - getattr(previous, name)) / elapsed, 2)
            for name in names if hasattr(current, name) and hasattr(previous, name)}


def _optional_counter(read, default):
    # Windows hosts can have WMI or PDH disabled while the rest of psutil works.
    try:
        return read()
    except (OSError, RuntimeError):
        return default


class Monitor:
    """Retain counter baselines so disk and network throughput are meaningful."""

    def __init__(self) -> None:
        self._at: float | None = None
        self._disk: dict[str, Any] = {}
        self._network: dict[str, Any] = {}
        self._gpu_static: list[dict[str, Any]] | None = None
        _optional_counter(lambda: psutil.cpu_percent(interval=None), 0)
        _optional_counter(lambda: psutil.cpu_percent(interval=None, percpu=True), [])

    def snapshot(self, *, processes: bool = True, hardware: bool = False, gpu: bool = False,
                 limit: int = 50, environment_hint: str | None = None) -> dict[str, Any]:
        now = time.monotonic()
        elapsed = now - self._at if self._at is not None else 0
        memory = psutil.virtual_memory()
        swap = _optional_counter(psutil.swap_memory, None)
        frequency = _optional_counter(psutil.cpu_freq, None)
        cpu = {"percent": _optional_counter(lambda: psutil.cpu_percent(interval=None), None),
               "per_core_percent": _optional_counter(lambda: psutil.cpu_percent(interval=None, percpu=True), []),
               "logical_count": _optional_counter(psutil.cpu_count, None),
               "physical_count": _optional_counter(lambda: psutil.cpu_count(logical=False), None),
               "frequency_mhz": frequency.current if frequency else None}
        if hasattr(os, "getloadavg"):
            try:
                cpu["load_average"] = list(os.getloadavg())
            except OSError:
                pass
        disks = []
        for partition in _optional_counter(lambda: psutil.disk_partitions(all=False), []):
            try:
                usage = psutil.disk_usage(partition.mountpoint)
                disks.append({"device": partition.device, "mount": partition.mountpoint,
                              "filesystem": partition.fstype, "total_bytes": usage.total,
                              "used_bytes": usage.used, "free_bytes": usage.free, "percent": usage.percent})
            except (OSError, PermissionError):
                continue
        disk_counters = _optional_counter(lambda: psutil.disk_io_counters(perdisk=True), {}) or {}
        disk_io = [{"name": name, "read_bytes": row.read_bytes, "write_bytes": row.write_bytes,
                    "read_count": row.read_count, "write_count": row.write_count,
                    **_rates(row, self._disk.get(name), elapsed,
                             ("read_bytes", "write_bytes", "read_count", "write_count"))}
                   for name, row in disk_counters.items()]
        network_counters = _optional_counter(lambda: psutil.net_io_counters(pernic=True), {}) or {}
        network = [{"name": name, "bytes_sent": row.bytes_sent, "bytes_recv": row.bytes_recv,
                    "packets_sent": row.packets_sent, "packets_recv": row.packets_recv,
                    **_rates(row, self._network.get(name), elapsed, ("bytes_sent", "bytes_recv"))}
                   for name, row in network_counters.items()]
        self._at, self._disk, self._network = now, disk_counters, network_counters
        environment = detect_environment()
        if environment_hint:
            environment["hint"] = environment_hint
        boot_time = _optional_counter(psutil.boot_time, None)
        result: dict[str, Any] = {
            "version": 1, "timestamp": datetime.now(timezone.utc).isoformat(),
            "host": {"name": socket.gethostname(), "platform": platform.platform(),
                     "machine": platform.machine(), "python": platform.python_version(),
                     "boot_time": datetime.fromtimestamp(boot_time, timezone.utc).isoformat() if boot_time else None,
                     "uptime_seconds": max(0, round(time.time() - boot_time)) if boot_time else None},
            "environment": environment, "cpu": cpu,
            "memory": {"total_bytes": memory.total, "available_bytes": memory.available,
                       "used_bytes": memory.used, "percent": memory.percent},
            "swap": {"total_bytes": swap.total, "used_bytes": swap.used, "percent": swap.percent} if swap else {},
            "disks": disks, "disk_io": disk_io, "network": network, "cgroup": _cgroup(),
        }
        if processes:
            rows = []
            for process in psutil.process_iter(["pid", "name", "username", "status", "cpu_percent", "memory_info"]):
                try:
                    info = process.info
                    rows.append({"pid": info["pid"], "name": info["name"], "user": info["username"],
                                 "status": info["status"], "cpu_percent": info["cpu_percent"] or 0,
                                 "memory_bytes": getattr(info["memory_info"], "rss", 0)})
                except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
                    continue
            rows.sort(key=lambda row: (row["memory_bytes"], row["cpu_percent"]), reverse=True)
            result["processes"] = rows[:max(0, min(limit, 500))]
            result["process_count"] = len(rows)
        if hardware:
            sensors = {}
            for name in ("sensors_temperatures", "sensors_fans", "sensors_battery"):
                try:
                    method = getattr(psutil, name, None)
                    value = method() if method else None
                    if value:
                        if isinstance(value, dict):
                            sensors[name] = {key: [item._asdict() for item in items] for key, items in value.items()}
                        else:
                            sensors[name] = value._asdict()
                except (OSError, NotImplementedError):
                    pass
            result["sensors"] = sensors
            try:
                import cpuinfo  # type: ignore[import-not-found]
                info = cpuinfo.get_cpu_info()
                result["hardware"] = {key: info.get(key) for key in ("brand_raw", "arch", "bits", "hz_advertised_friendly")}
            except (ImportError, OSError):
                pass
        if gpu:
            if self._gpu_static is None:
                self._gpu_static = _gpu_inventory()
            dynamic = _gpu_nvidia()
            named = {str(item.get("name", "")).lower() for item in dynamic}
            result["gpus"] = dynamic + [item for item in self._gpu_static
                                        if str(item.get("name", "")).lower() not in named]
        return result
