"""Own a lazy WanGP process only for the duration of a locked render."""

import asyncio
import os
import socket
import subprocess
import sys
import time
import uuid
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from urllib.parse import urlsplit

_scope = ContextVar("render_server", default=None)


@contextmanager
def render_server():
    # Ripple and scene generation can construct separate clients in one run.
    with ExitStack() as stack:
        token = _scope.set((stack, {}))
        try:
            yield
        finally:
            _scope.reset(token)


def _stop(process, port):
    if process.poll() is not None:
        return
    if os.name == "nt":
        # A Windows venv launcher can own a separate Python interpreter.
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            check=False,
            timeout=20,
        )
    else:
        process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
    # Windows can release the launcher before the child closes its socket.
    deadline = time.monotonic() + 10
    while _listening("127.0.0.1", port):
        if time.monotonic() >= deadline:
            raise RuntimeError(f"WanGP port {port} still listening after shutdown")
        time.sleep(0.1)


def _listening(host, port):
    try:
        with socket.create_connection((host, port), timeout=3):
            return True
    except ConnectionRefusedError:
        return False


def session(endpoint):
    """Name the server started by this run. Someone else's server has no name."""
    scope = _scope.get()
    return scope[1].get(endpoint) if scope else None


def ensure_server(config, rpc):
    scope = _scope.get()
    if scope is None:
        return
    stack, ready = scope
    endpoint = config["endpoint"]
    if endpoint in ready:
        return
    url = urlsplit(endpoint)
    if (
        url.scheme != "http"
        or url.hostname not in ("127.0.0.1", "localhost")
        or url.path.rstrip("/") != "/mcp"
        or url.username is not None
        or url.query
        or url.fragment
    ):
        return
    port = url.port or 80
    if _listening(url.hostname, port):
        ready[endpoint] = None
        return
    if not {"python", "wan", "outputs"} <= config.keys():
        raise RuntimeError(
            "WanGP offline. Configure python, wan and outputs for automatic startup."
        )
    log = config["runs"] / "wangp-server.log"
    command = [
        str(config["python"]),
        "-u",
        "wgp.py",
        "--mcp",
        "--mcp-transport",
        "streamable-http",
        "--mcp-host",
        "127.0.0.1",
        "--mcp-port",
        str(port),
        "--output-dir",
        str(config["outputs"]),
    ]
    print(f"Starting WanGP at {endpoint} (log {log})", file=sys.stderr)
    with log.open("ab") as output:
        process = subprocess.Popen(
            command,
            cwd=config["wan"],
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            start_new_session=os.name != "nt",
            env={**os.environ, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"},
        )
        stack.callback(_stop, process, port)

    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(
                f"WanGP exited with code {process.returncode}. See {log}"
            )
        if _listening(url.hostname, port):
            try:
                tools = asyncio.run(asyncio.wait_for(rpc(endpoint), timeout=10))
            except Exception as exc:
                raise RuntimeError(f"WanGP discovery failed. See {log}") from exc
            missing = {"wangp_generate", "wangp_validate", "wangp_templates"} - set(
                tools
            )
            if missing:
                raise RuntimeError(f"WanGP missing tools {sorted(missing)}. See {log}")
            ready[endpoint] = uuid.uuid4().hex
            return
        time.sleep(0.5)
    raise TimeoutError(f"WanGP startup timed out. See {log}")
