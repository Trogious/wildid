"""Client for the local `wildid serve` daemon: the Python twin of the Lightroom plug-in's
`WildidServer.lua`. Standard library only and light to import (no model code), so a program
that only hands files to a warm server starts at once.

Nothing about the server changes here (ADR 0009). The client follows the rules the plug-in
follows: it finds the server through `serve.json`, sends the bearer token with every
request, refuses a server that speaks another protocol, sends its work in chunks, and starts
the server on demand with the server's own defaults, so that it loads the default model and
leaves again after its idle time. It never asks the server to fetch anything.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path

from wildid.constants import DEFAULT_MIN_SCORE, DEFAULT_MODEL, KEYWORD_ROOT

# The plug-in's numbers (WildidServer.lua, WildidIdentify.lua): keep the two in step.
HEALTH_TIMEOUT_S = 10.0
CLASSIFY_TIMEOUT_S = 600.0  # a CPU-only chunk with a cold detector can take minutes
WARMUP_TIMEOUT_S = 600.0  # a cold ViT-H load on a slow disk
READY_WAIT_S = 300.0  # model load including the first torch import
POLL_S = 0.5
CHUNK = 24

STARTING = "starting"  # no server answers yet; one was just started
LOADING = "loading"  # the server answers and is loading its model
READY = "ready"

# 127.0.0.1 is never reached through a proxy, whatever the environment says.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class ServerError(RuntimeError):
    """Something the person at the screen should read; the message is complete as it is.
    `status` is the HTTP status when the server itself refused the request (400: the request
    was wrong, a place list is missing; 503: the model cannot be loaded)."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class Cancelled(Exception):
    """The caller asked to stop waiting."""


def plugin_defaults() -> dict:
    """The request the Lightroom plug-in sends when its Identify dialog is left as it comes:
    the default model, three candidates, the detector crop on, no place list."""
    return {
        "model": DEFAULT_MODEL,
        "k": 3,
        "crop": True,
        "min_score": DEFAULT_MIN_SCORE,
        "keyword_root": KEYWORD_ROOT,
    }


def _entry() -> dict | None:
    from wildid.serve import read_discovery

    entry = read_discovery()
    if not isinstance(entry, dict):
        return None
    if not isinstance(entry.get("port"), int) or not isinstance(entry.get("token"), str):
        return None
    return entry


def _call(method: str, path: str, payload: dict | None, timeout: float) -> dict:
    """One request. ServerError when the server refuses it; ConnectionError when no server
    answers at all."""
    entry = _entry()
    if entry is None:
        raise ConnectionError("serve.json not found: the WildID server is not running")
    headers = {"Authorization": f"Bearer {entry['token']}"}
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(
        f"http://127.0.0.1:{entry['port']}{path}", data=data, headers=headers, method=method
    )
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            body = response.read()
            status = response.status
    except urllib.error.HTTPError as exc:
        body = exc.read()
        status = exc.code
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        raise ConnectionError(f"no response from the WildID server ({reason})") from exc
    try:
        document = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ServerError(f"bad response from the WildID server: {exc}") from exc
    if status != 200:
        message = document.get("error") if isinstance(document, dict) else None
        raise ServerError(str(message or f"HTTP {status}"), status=status)
    if not isinstance(document, dict):
        raise ServerError("bad response from the WildID server: not a JSON object")
    return document


def health(timeout: float = HEALTH_TIMEOUT_S) -> dict | None:
    """GET /health, or None when no server answers."""
    try:
        return _call("GET", "/health", None, timeout)
    except (ConnectionError, ServerError):
        return None


def check_protocol(state: dict) -> None:
    from wildid.results import PROTOCOL

    theirs = state.get("protocol")
    if theirs is not None and theirs != PROTOCOL:
        raise ServerError(
            f"the WildID server speaks protocol {theirs} but this program expects {PROTOCOL}. "
            "Stop the server (it also stops by itself after 15 quiet minutes) and try again."
        )


# Windows process creation flags, by value: `subprocess` has the names on Windows only.
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_NO_WINDOW = 0x08000000


def server_start_options(platform: str) -> dict:
    """How the server process is set apart from the program that starts it.

    On Windows it gets a console of its own that has no window. It must not be started
    without any console (DETACHED_PROCESS): the environment's interpreter is uv's launcher,
    which starts the real `python.exe`, a console program, and a console program whose
    parent has no console is given a new one with a visible window. The first run of the
    Windows check showed exactly that window, open for as long as the server lived."""
    if platform == "win32":
        return {"creationflags": CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def start_server() -> None:
    """Start `wildid serve` on its own, exactly as the installed launcher does: no arguments,
    so the server's own defaults apply, and no window."""
    executable = Path(sys.executable)
    if sys.platform == "win32":
        windowless = executable.with_name("pythonw.exe")
        if windowless.exists():
            executable = windowless
    subprocess.Popen(  # noqa: S603
        [str(executable), "-m", "wildid", "serve"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        **server_start_options(sys.platform),
    )


def ensure_ready(
    *,
    start: Callable[[], None] = start_server,
    wait_s: float = READY_WAIT_S,
    poll_s: float = POLL_S,
    on_state: Callable[[str], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> dict:
    """Start the server when none answers, wait until its model is loaded, and return its
    /health. Raises ServerError with the server's own words when the model cannot load, when
    it does not come up in time, or when it speaks another protocol."""

    def tell(state: str) -> None:
        if on_state is not None:
            on_state(state)

    state = health()
    if state is None:
        tell(STARTING)
        start()
    waited = 0.0
    while True:
        if state is not None:
            check_protocol(state)
            if state.get("ready"):
                tell(READY)
                return state
            if state.get("error"):
                raise ServerError(f"WildID server: {state['error']}")
            tell(LOADING)
        if waited >= wait_s:
            raise ServerError(f"the WildID server did not become ready within {wait_s:.0f} s")
        if cancelled is not None and cancelled():
            raise Cancelled
        sleep(poll_s)
        waited += poll_s
        state = health()


def _post(path: str, payload: dict, timeout: float) -> dict:
    try:
        return _call("POST", path, payload, timeout)
    except ConnectionError as exc:
        raise ServerError(str(exc)) from exc


def warmup(model: str) -> dict:
    """POST /warmup: load a model now; a no-op when it is loaded already."""
    return _post("/warmup", {"model": model}, WARMUP_TIMEOUT_S)


def classify(paths: Sequence[str], options: dict) -> dict:
    """POST /classify for one chunk of paths. Returns the run document."""
    payload = {key: value for key, value in options.items() if value is not None}
    payload["paths"] = [str(p) for p in paths]
    return _post("/classify", payload, CLASSIFY_TIMEOUT_S)


def classify_chunks(
    paths: Sequence[str],
    options: dict,
    *,
    chunk: int = CHUNK,
    cancelled: Callable[[], bool] | None = None,
) -> Iterator[tuple[list[str], dict]]:
    """The paths in chunks, as the plug-in sends them: one (paths, run document) pair per
    chunk, in order. Stops before the next chunk when `cancelled` says so."""
    size = max(1, int(chunk))
    for start in range(0, len(paths), size):
        if cancelled is not None and cancelled():
            return
        part = [str(p) for p in paths[start : start + size]]
        yield part, classify(part, options)
