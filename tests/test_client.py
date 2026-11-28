"""The Python client of `wildid serve`, against a real server on 127.0.0.1 with the fake
classifier: no model, no network beyond the loopback."""

from __future__ import annotations

import subprocess
import sys
import threading

import pytest
from test_cli import FakeClassifier

from wildid import client
from wildid.serve import ServerState, create_server, remove_discovery, write_discovery


class Running:
    """A server on a thread, announced in serve.json like `wildid serve` announces itself."""

    def __init__(self, *, ready: bool = True, error: str | None = None):
        self.state = ServerState(model_name="fake")
        if ready:
            self.state.classifiers["fake"] = FakeClassifier()
            self.state.ready = True
        self.state.error = error
        self.server = create_server(self.state, 0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        write_discovery(self.server.server_address[1], self.state.token, "fake")

    def make_ready(self) -> None:
        self.state.classifiers["fake"] = FakeClassifier()
        self.state.ready = True

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        remove_discovery()


@pytest.fixture
def running(isolated_cache):
    servers: list[Running] = []

    def start(**kwargs) -> Running:
        servers.append(Running(**kwargs))
        return servers[-1]

    yield start
    for server in servers:
        server.stop()


def test_plugin_defaults_are_the_identify_dialog_as_it_comes():
    # WildidIdentify.lua: model bioclip-2, k 3, crop on, min score 0.5, root WildID, no place
    assert client.plugin_defaults() == {
        "model": "bioclip-2",
        "k": 3,
        "crop": True,
        "min_score": 0.5,
        "keyword_root": "WildID",
    }
    assert client.CHUNK == 24


def test_health_is_none_without_a_server(isolated_cache):
    assert client.health() is None


def test_health_and_classify_against_a_running_server(running, bear_jpg):
    server = running()
    state = client.health()
    assert state["ready"] is True and state["protocol"] == 1
    doc = client.classify([str(bear_jpg)], {"model": "fake", "k": 2, "crop": None})
    (result,) = doc["results"]
    assert result["ok"] and len(result["predictions"]) == 2
    assert server.state.clf.calls  # the fake really ran


def test_the_token_is_sent_and_a_wrong_one_is_refused(running, bear_jpg):
    server = running()
    write_discovery(server.server.server_address[1], "not-the-token", "fake")
    with pytest.raises(client.ServerError, match="missing or wrong token"):
        client.classify([str(bear_jpg)], {"model": "fake"})
    assert client.health() is None  # a server that refuses us is no server to us


def test_the_servers_own_words_reach_the_caller(running, bear_jpg):
    running()
    with pytest.raises(client.ServerError, match="unknown model 'nope'"):
        client.classify([str(bear_jpg)], {"model": "nope"})
    with pytest.raises(client.ServerError, match="'paths' must be a non-empty list"):
        client.classify([], {"model": "fake"})


def test_classify_without_a_server_says_so(isolated_cache, bear_jpg):
    with pytest.raises(client.ServerError, match="not running"):
        client.classify([str(bear_jpg)], {})


def test_chunks_arrive_in_order_and_stop_when_cancelled(running, tmp_path):
    from PIL import Image

    running()
    paths = []
    for i in range(7):
        paths.append(str(tmp_path / f"{i}.jpg"))
        Image.new("RGB", (32, 24), (i, i, i)).save(paths[-1])
    seen = list(client.classify_chunks(paths, {"model": "fake"}, chunk=3))
    assert [part for part, _ in seen] == [paths[0:3], paths[3:6], paths[6:7]]
    assert [len(doc["results"]) for _, doc in seen] == [3, 3, 1]
    assert [r["path"] for _, doc in seen for r in doc["results"]] == paths

    taken = []
    for part, _doc in client.classify_chunks(
        paths, {"model": "fake"}, chunk=3, cancelled=lambda: len(taken) >= 1
    ):
        taken.append(part)
    assert taken == [paths[0:3]]


def test_ensure_ready_uses_a_running_server_and_starts_nothing(running):
    running()
    states = []
    started = []
    state = client.ensure_ready(start=lambda: started.append(1), on_state=states.append)
    assert state["ready"] and started == [] and states == [client.READY]


def test_ensure_ready_starts_the_server_and_waits_for_its_model(running, isolated_cache):
    box: dict = {}
    states: list[str] = []
    naps: list[float] = []

    def start() -> None:
        box["server"] = running(ready=False)

    def sleep(seconds: float) -> None:
        naps.append(seconds)
        if len(naps) == 3:
            box["server"].make_ready()

    state = client.ensure_ready(start=start, on_state=states.append, sleep=sleep, poll_s=0.5)
    assert state["ready"]
    assert states[0] == client.STARTING and states[-1] == client.READY
    assert client.LOADING in states
    assert len(naps) == 3


def test_ensure_ready_passes_on_why_the_model_did_not_load(running):
    running(ready=False, error="bioclip-2 is not in the local cache; run `wildid prefetch`")
    with pytest.raises(client.ServerError, match="WildID server: bioclip-2 is not in the local"):
        client.ensure_ready(start=lambda: None, sleep=lambda s: None)


def test_ensure_ready_gives_up_after_the_wait_and_can_be_cancelled(isolated_cache):
    naps: list[float] = []
    with pytest.raises(client.ServerError, match="did not become ready within 3 s"):
        client.ensure_ready(start=lambda: None, wait_s=3, poll_s=1, sleep=naps.append)
    assert naps == [1, 1, 1]
    with pytest.raises(client.Cancelled):
        client.ensure_ready(start=lambda: None, cancelled=lambda: True, sleep=naps.append)


def test_another_protocol_is_refused(running, monkeypatch):
    import wildid.serve

    running()
    monkeypatch.setattr(wildid.serve, "PROTOCOL", 2)
    with pytest.raises(client.ServerError, match="speaks protocol 2 but this program expects 1"):
        client.ensure_ready(start=lambda: None)


def test_warmup_loads_the_named_model(running):
    running()
    assert client.warmup("fake")["already_loaded"] is True
    with pytest.raises(client.ServerError, match="unknown model"):
        client.warmup("nope")


def test_start_server_runs_the_plain_serve_command_on_its_own(monkeypatch):
    calls = []
    monkeypatch.setattr(subprocess, "Popen", lambda args, **kwargs: calls.append((args, kwargs)))
    client.start_server()
    ((args, kwargs),) = calls
    # no arguments after `serve`: the server's own defaults, idle exit included
    assert args[1:] == ["-m", "wildid", "serve"]
    assert kwargs["stdin"] is subprocess.DEVNULL and kwargs["stdout"] is subprocess.DEVNULL
    if sys.platform == "win32":
        assert args[0].lower().endswith(("pythonw.exe", "python.exe"))
    else:
        assert args[0] == sys.executable
    for key, value in client.server_start_options(sys.platform).items():
        assert kwargs[key] == value


def test_on_windows_the_server_gets_a_console_without_a_window():
    # Without any console (DETACHED_PROCESS, 0x8) uv's launcher starts the real python.exe
    # into a new console WITH a window: seen on the Windows runner, open while the server ran.
    detached_process, create_new_console = 0x00000008, 0x00000010
    options = client.server_start_options("win32")
    assert set(options) == {"creationflags"}
    flags = options["creationflags"]
    assert flags & client.CREATE_NO_WINDOW and flags & client.CREATE_NEW_PROCESS_GROUP
    assert not flags & detached_process and not flags & create_new_console
    if sys.platform == "win32":  # the values are Windows' own
        assert client.CREATE_NO_WINDOW == subprocess.CREATE_NO_WINDOW
        assert client.CREATE_NEW_PROCESS_GROUP == subprocess.CREATE_NEW_PROCESS_GROUP
    assert client.server_start_options("linux") == {"start_new_session": True}
    assert client.server_start_options("darwin") == {"start_new_session": True}


def test_requests_never_go_through_a_proxy(running, monkeypatch):
    # a proxy variable in the environment must not send 127.0.0.1 traffic anywhere else
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    running()
    assert client.health()["ready"] is True
