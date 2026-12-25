from host_monitor import Monitor, detect_environment
from host_monitor import collector
from host_monitor.server import create_app
from fastapi.testclient import TestClient


def test_snapshot_contains_portable_basics():
    monitor = Monitor()
    result = monitor.snapshot(processes=False)
    assert result["version"] == 1
    assert result["host"]["name"]
    assert result["cpu"]["logical_count"] >= 1
    assert result["memory"]["total_bytes"] > 0
    assert isinstance(result["disks"], list)
    assert isinstance(result["network"], list)
    assert result["environment"]["kind"] == detect_environment()["kind"]
    assert "processes" not in result


def test_server_authenticates_rest_and_websocket():
    client = TestClient(create_app("test-token"))
    assert client.get("/health").status_code == 200
    assert client.get("/api/snapshot").status_code == 401
    response = client.get("/api/snapshot?processes=false", headers={"Authorization": "Bearer test-token"})
    assert response.status_code == 200
    assert response.json()["cpu"]["logical_count"] >= 1
    with client.websocket_connect("/ws?processes=false", headers={"Authorization": "Bearer test-token"}) as socket:
        assert socket.receive_json()["version"] == 1


def test_linux_cgroup_limits_are_distinct_from_host_memory(monkeypatch):
    monkeypatch.setattr(collector.platform, "system", lambda: "Linux")
    monkeypatch.setattr(collector.Path, "exists", lambda path: True)
    values = {"memory.max": "2147483648", "memory.current": "1073741824",
              "cpu.max": "150000 100000", "pids.max": "100", "pids.current": "5"}
    monkeypatch.setattr(collector, "_read", lambda path: values.get(collector.Path(path).name, ""))
    limits = collector._cgroup()
    assert limits["memory_percent"] == 50.0
    assert limits["cpu_limit_cores"] == 1.5
    assert limits["pids_current"] == 5


def test_snapshot_survives_unavailable_windows_performance_counters(monkeypatch):
    def disabled():
        raise RuntimeError("PdhAddEnglishCounterW failed")

    monkeypatch.setattr(collector.psutil, "swap_memory", disabled)
    monkeypatch.setattr(collector.psutil, "cpu_freq", disabled)
    monkeypatch.setattr(collector.psutil, "disk_io_counters", lambda **kwargs: disabled())
    monkeypatch.setattr(collector.psutil, "net_io_counters", lambda **kwargs: disabled())
    result = Monitor().snapshot(processes=False)
    assert result["swap"] == {}
    assert result["cpu"]["frequency_mhz"] is None
    assert result["memory"]["total_bytes"] > 0
    assert result["disk_io"] == []
    assert result["network"] == []
