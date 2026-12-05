"""Resource sampling, page-error logging, polling filter and the log bundle."""

from __future__ import annotations

import json
import logging
import threading
import time
import zipfile
from pathlib import Path

import pytest

from api import diagnostics


def _group(count: int, private_mb: int) -> dict:
    return {"count": count, "rss": private_mb << 20, "private": private_mb << 20}


def _fake_sample(**overrides) -> dict:
    base = {
        "qimchi": _group(1, 400),
        "workers": _group(4, 800),
        "chrome": _group(9, 1200),
        "webview": _group(6, 600),
        "threads": 40,
        "handles": 900,
        "system": {"available": 8 << 30, "percent": 50.0},
        "gauges": {"plot contexts": 3},
    }
    base.update(overrides)
    return base


def test_a_resource_line_names_each_group_and_the_growth():
    baseline = _fake_sample()
    later = _fake_sample(qimchi=_group(1, 500))

    line = diagnostics.format_sample(later, baseline)

    assert line.startswith("[resources] qimchi 500 MB | workers 4x 800 MB")
    assert "chrome 9x 1.2 GB" in line
    assert "(+100 MB since start)" in line
    assert "threads 40 handles 900" in line
    assert "plot contexts=3" in line


def test_an_unknown_webview_is_reported_as_unavailable_not_zero():
    line = diagnostics.format_sample(_fake_sample(webview=None), None)
    assert "webview unavailable" in line


class _FakeProcess:
    def __init__(self, name: str, *args: str) -> None:
        self.info = {"name": name}
        self._cmdline = [name, *args]

    def cmdline(self) -> list[str]:
        return self._cmdline


@pytest.mark.parametrize(
    ("process", "kind"),
    [
        (_FakeProcess("msedgewebview2.exe", "--embedded-browser-webview=1"), "browser"),
        (_FakeProcess("msedgewebview2.exe", "--type=renderer"), "renderer"),
        (_FakeProcess("msedgewebview2.exe", "--type=gpu-process"), "gpu"),
        (
            _FakeProcess(
                "msedgewebview2.exe",
                "--type=utility",
                "--utility-sub-type=network.mojom.NetworkService",
            ),
            "network",
        ),
        (_FakeProcess("msedgewebview2.exe", "--type=utility"), "utility"),
        (_FakeProcess("msedgewebview2.exe", "--type=crashpad-handler"), "other"),
        (_FakeProcess("com.apple.WebKit.WebContent"), "renderer"),
        (_FakeProcess("WebKitGPUProcess"), "gpu"),
    ],
)
def test_each_webview_process_is_named_by_its_role(process, kind):
    assert diagnostics._webview_kind(process) == kind


def test_the_webview_is_broken_down_by_role():
    webview = _group(4, 3000)
    webview["kinds"] = {
        "browser": {"count": 1, "private": 200 << 20},
        "renderer": {"count": 2, "private": 2500 << 20},
        "gpu": {"count": 1, "private": 300 << 20},
    }

    line = diagnostics.format_sample(_fake_sample(webview=webview), None)

    assert "webview 4x 2.9 GB (renderer 2x 2.4 GB, gpu 300 MB, browser 200 MB)" in line


def test_sampling_this_process_works_and_counts_gauges():
    diagnostics.register_gauge("test items", lambda: 7)
    diagnostics.register_gauge("broken", lambda: 1 / 0)
    try:
        current = diagnostics.sample()
    finally:
        diagnostics._GAUGES.pop("test items", None)
        diagnostics._GAUGES.pop("broken", None)

    assert current["qimchi"]["count"] == 1
    assert current["qimchi"]["private"] > 0
    assert current["gauges"]["test items"] == 7
    assert "broken" not in current["gauges"]


def test_a_missing_macos_lookup_falls_back_without_breaking(monkeypatch):
    monkeypatch.setattr(diagnostics.sys, "platform", "darwin")
    monkeypatch.setattr(diagnostics, "_responsible_pid_state", "unavailable")

    current = diagnostics.sample()

    # No WebView descendants here, so it cannot be measured on macOS.
    assert current["webview"] is None
    assert current["qimchi"]["count"] == 1


def test_a_failing_sample_logs_nothing_and_raises_nothing(monkeypatch):
    def broken():
        raise RuntimeError("psutil is gone")

    monkeypatch.setattr(diagnostics, "sample", broken)
    assert diagnostics._Sampler().snapshot("test") is None


def _access_record(path: str, status: int) -> logging.LogRecord:
    return logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:1", "GET", path, "1.1", status),
        None,
    )


def test_polling_is_left_out_of_the_access_log_unless_it_fails():
    quiet = diagnostics.QuietPollingFilter()

    assert not quiet.filter(_access_record("/health", 200))
    assert not quiet.filter(_access_record("/transform-plot", 200))
    assert not quiet.filter(_access_record("/plot/", 200))
    assert quiet.filter(_access_record("/plot/", 500))
    assert quiet.filter(_access_record("/plot-contexts/release", 200))
    assert quiet.filter(_access_record("/health", 500))
    assert quiet.filter(_access_record("/load/", 200))


@pytest.mark.asyncio
async def test_page_errors_are_logged_and_rate_limited(monkeypatch):
    monkeypatch.setattr(diagnostics, "_client_log_times", diagnostics.deque())
    monkeypatch.setattr(diagnostics, "_CLIENT_LOG_LIMIT", 2)
    # Not caplog: newer pytest versions also capture this logger, so every
    # record would be counted twice.
    records: list[logging.LogRecord] = []
    handler = logging.Handler()
    handler.emit = records.append
    diagnostics.frontend_logger.addHandler(handler)
    try:
        for i in range(3):
            await diagnostics.client_log(
                diagnostics.ClientLog(
                    message=f"boom {i}", stack="at x", source="app.js:1"
                )
            )
    finally:
        diagnostics.frontend_logger.removeHandler(handler)

    logged = [r.getMessage() for r in records]
    assert logged == ["boom 0 [app.js:1]\nat x", "boom 1 [app.js:1]\nat x"]


@pytest.mark.asyncio
async def test_a_heap_heartbeat_is_kept_for_the_next_resource_line(monkeypatch):
    monkeypatch.setattr(diagnostics, "_page_heap", {})
    result = await diagnostics.client_log(
        diagnostics.ClientLog(level="info", heap_used=50 << 20, heap_total=80 << 20)
    )
    assert result == {"logged": False}
    assert "page heap 50 MB" in diagnostics.format_sample(
        _fake_sample(page_heap=diagnostics._page_heap), None
    )


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    logs = home / "logs"
    logs.mkdir(parents=True)
    for name in ("qimchi.log", "qimchi.log.1", "qimchi_debug.log", "unrelated.txt"):
        (logs / name).write_text(name, encoding="utf-8")
    monkeypatch.setenv("QIMCHI_HOME", str(home))
    monkeypatch.setattr(diagnostics, "LOG_PATH", logs / "qimchi.log")
    return home


def test_the_bundle_holds_the_logs_and_the_system_details(home, tmp_path):
    target = tmp_path / "bundle.zip"
    (home / "updates").mkdir()
    (home / "updates" / "install.log").write_text("installing", encoding="utf-8")
    (home / "updates" / "qimchi-setup.exe").write_bytes(b"MZ")
    (home / "updates" / "setup.log").write_text("setup", encoding="utf-8")
    (home / "updates" / "setup.log.1").write_text("previous setup", encoding="utf-8")
    (home / "updates" / "pending.json").write_text("{}", encoding="utf-8")
    (home / "updates" / "qimchi-v1.dmg").write_bytes(b"dmg")

    manifest = diagnostics.build_bundle(target, include_crash_reports=False)

    with zipfile.ZipFile(target) as bundle:
        names = set(bundle.namelist())
        info = json.loads(bundle.read("system-info.json"))
    assert {"logs/qimchi.log", "logs/qimchi.log.1", "logs/qimchi_debug.log"} <= names
    assert "logs/unrelated.txt" not in names
    assert {
        "logs/updates/install.log",
        "logs/updates/setup.log",
        "logs/updates/setup.log.1",
        "logs/updates/pending.json",
    } <= names
    assert not any(name.endswith((".exe", ".dmg")) for name in names)
    assert info["bundle"]["logs"] == manifest["logs"]
    assert "platform" in info


def test_crash_reports_are_added_only_when_asked_and_only_recent_ones(home, tmp_path):
    reports = home / "webview" / "EBWebView" / "Crashpad" / "reports"
    reports.mkdir(parents=True)
    (reports / "new.dmp").write_bytes(b"x")
    old = reports / "old.dmp"
    old.write_bytes(b"x")
    two_months_ago = time.time() - 60 * 24 * 3600
    import os

    os.utime(old, (two_months_ago, two_months_ago))

    without = tmp_path / "without.zip"
    diagnostics.build_bundle(without, include_crash_reports=False)
    with zipfile.ZipFile(without) as bundle:
        assert not any(n.startswith("crash-reports/") for n in bundle.namelist())

    with_reports = tmp_path / "with.zip"
    manifest = diagnostics.build_bundle(with_reports, include_crash_reports=True)
    assert manifest["crash_reports"] == ["new.dmp"]


@pytest.mark.asyncio
async def test_the_desktop_app_saves_the_bundle_and_says_where(
    home, tmp_path, monkeypatch
):
    folder = tmp_path / "exports"
    monkeypatch.setenv("QIMCHI_DESKTOP", "1")
    monkeypatch.setenv("QIMCHI_EXPORT_DIR", str(folder))
    from api import settings

    monkeypatch.setattr(settings, "export_settings", lambda: settings.ExportSettings())

    result = await diagnostics.bundle_logs(
        diagnostics.BundleRequest(), diagnostics.BackgroundTasks()
    )

    path = Path(result["path"])
    assert path.parent == folder and path.name.startswith("qimchi-logs-")
    assert zipfile.is_zipfile(path)


def test_uncaught_thread_errors_are_logged(caplog, monkeypatch):
    monkeypatch.setattr(diagnostics, "_hooks_installed", False)
    monkeypatch.setattr(threading, "excepthook", lambda args: None)
    monkeypatch.setattr(diagnostics.sys, "excepthook", lambda *args: None)
    diagnostics.install_exception_hooks()
    diagnostics.logger.propagate = True
    caplog.set_level(logging.ERROR)
    try:
        worker = threading.Thread(target=lambda: 1 / 0, name="doomed")
        worker.start()
        worker.join()
    finally:
        diagnostics.logger.propagate = False

    assert any("thread doomed" in r.getMessage() for r in caplog.records)


def test_the_log_keeps_writing_after_uvicorn_configures_logging(tmp_path, monkeypatch):
    import importlib

    import uvicorn

    monkeypatch.setenv("QIMCHI_LOG_PATH", str(tmp_path / "qimchi.log"))
    from api import logger as logger_module

    fresh = importlib.reload(logger_module)
    try:
        test_logger = fresh.get_logger("qimchi-survival-test")
        # uvicorn applies a dictConfig at startup, which closes every handler.
        uvicorn.Config(lambda: None, log_level="info")
        test_logger.info("written after uvicorn started")
        for handler in test_logger.handlers:
            handler.flush()
        text = (tmp_path / "qimchi.log").read_text(encoding="utf-8")
    finally:
        for handler in list(test_logger.handlers):
            handler.stop_writing()
            test_logger.removeHandler(handler)
        monkeypatch.delenv("QIMCHI_LOG_PATH")
        importlib.reload(logger_module)

    assert "written after uvicorn started" in text


def test_resource_line_reports_cpu_per_group_and_webview_role():
    webview = _group(3, 600) | {
        "cpu": 20.4,
        "kinds": {
            "gpu": {"count": 1, "private": 100 << 20, "cpu": 8.0},
            "renderer": {"count": 2, "private": 500 << 20, "cpu": 12.4},
        },
    }
    current = _fake_sample(
        cores=8,
        qimchi=_group(1, 400) | {"cpu": 3.2},
        workers=_group(4, 800) | {"cpu": 40.0},
        chrome=_group(9, 1200) | {"cpu": 11.0},
        webview=webview,
        system={"available": 8 << 30, "percent": 50.0, "cpu": 90.0},
    )

    line = diagnostics.format_sample(current, None)

    assert (
        "cpu of 8 cores qimchi 3%, workers 40%, chrome 11%, "
        "webview 20% (renderer 12%, gpu 8%), system 90%"
    ) in line


def test_first_sample_omits_cpu_and_next_sample_counts_work_since_it(monkeypatch):
    monkeypatch.setattr(diagnostics, "_cpu", diagnostics._CpuMeter())

    first = diagnostics.sample()
    assert "cpu" not in first["qimchi"]
    assert "cpu of" not in diagnostics.format_sample(first, None)

    deadline = time.process_time() + 0.3
    while time.process_time() < deadline:
        pass
    second = diagnostics.sample()

    assert second["qimchi"]["cpu"] > 0
    assert "cpu of" in diagnostics.format_sample(second, None)


def test_cpu_counts_a_new_process_fully_and_resets_for_a_reused_pid():
    meter = diagnostics._CpuMeter()

    class _Proc:
        def __init__(self, pid, created, seconds):
            self.pid, self._created, self._seconds = pid, created, seconds

        def cpu_times(self):
            return type("T", (), {"user": self._seconds, "system": 0.0})()

        def create_time(self):
            return self._created

    seen = {1: (100.0, 5.0)}
    assert meter.used(_Proc(1, 100.0, 7.5), 200.0, seen) == 2.5
    assert meter.used(_Proc(2, 250.0, 1.0), 200.0, seen) == 1.0
    assert meter.used(_Proc(1, 300.0, 1.0), 200.0, seen) == 1.0
    assert meter.used(_Proc(3, 150.0, 9.0), 200.0, seen) == 0.0


@pytest.mark.asyncio
async def test_busy_page_is_logged_and_quiet_page_is_not():
    records: list[logging.LogRecord] = []
    handler = logging.Handler()
    handler.emit = records.append
    diagnostics.frontend_logger.addHandler(handler)
    try:
        for busy in (2400.0, 120.0):
            await diagnostics.client_log(
                diagnostics.ClientLog(
                    level="info",
                    long_tasks=12,
                    long_task_ms=busy,
                    longest_task_ms=900,
                    period_ms=60_000,
                )
            )
    finally:
        diagnostics.frontend_logger.removeHandler(handler)

    info = [r.getMessage() for r in records if r.levelno >= logging.INFO]
    assert info == [
        "[page] busy 2.4 s of the last 60 s in 12 long tasks (longest 900 ms)"
    ]


def test_system_cpu_is_measured_between_samples_across_threads(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.setattr(diagnostics, "_cpu", diagnostics._CpuMeter())
    # Each sample on a fresh thread, as asyncio.to_thread may do.
    samples = []
    for _ in range(3):
        with ThreadPoolExecutor(1) as pool:
            samples.append(pool.submit(diagnostics.sample).result())
        time.sleep(0.2)

    assert "cpu" not in samples[0]["system"]
    for later in samples[1:]:
        assert 0 <= later["system"]["cpu"] <= 100
