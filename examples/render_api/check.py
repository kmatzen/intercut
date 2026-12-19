"""Run an end-to-end check against a real loopback Uvicorn server."""

import json
import os
import socket
import subprocess
import threading
import time
from contextlib import contextmanager
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import uvicorn

from .app import app


@contextmanager
def serve():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        config = uvicorn.Config(app, log_level="warning")
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started:
                assert thread.is_alive() and time.monotonic() < deadline
                time.sleep(0.01)
            yield f"http://127.0.0.1:{sock.getsockname()[1]}"
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            assert not thread.is_alive()


def request(url, method="GET", **data):
    body = json.dumps(data).encode() if data else None
    req = Request(url, body, {"Content-Type": "application/json"}, method=method)
    with urlopen(req, timeout=30) as response:
        return json.load(response)


def stream(response):
    assert response.headers.get_content_type() == "text/event-stream"
    for line in response:
        if line.startswith(b"data: "):
            yield json.loads(line[6:])


def check(base):
    def start(seconds):
        job = request(base + "/renders", "POST", seconds=seconds, width=320)
        return base + "/renders/" + job["id"]

    first, second, queued = start(30), start(30), start(2)
    assert request(queued)["state"] == "queued"
    request(queued, "DELETE")
    with urlopen(queued + "/events", timeout=15) as response:
        assert list(stream(response))[-1]["state"] == "cancelled"

    with urlopen(first + "/events", timeout=30) as response:
        updates = stream(response)
        # Cancel only after receiving live progress on this still-open connection.
        running = next(u for u in updates if u["frame"] > 0)
        assert running["state"] == "running"
        request(first, "DELETE")
        assert list(updates)[-1]["state"] == "cancelled"
    assert request(first, "DELETE")["state"] == "cancelled"
    try:
        urlopen(first + "/video", timeout=5)
    except HTTPError as exc:
        assert exc.code == 409
    else:
        raise AssertionError("Served partial video")

    done = start(2)
    with urlopen(done + "/events", timeout=15) as response:
        next(stream(response))  # Disconnect without cancelling.
    with urlopen(done + "/events", timeout=30) as response:
        result = list(stream(response))[-1]
    assert result["state"] == "succeeded" and result["frame"] == 48
    assert request(done) == result
    with urlopen(base + result["video"], timeout=15) as video:
        data = video.read()
    decoded = subprocess.check_output(
        ["ffmpeg", "-v", "error", "-i", "pipe:0", "-f", "framemd5", "-"], input=data
    )
    assert sum(not line.startswith(b"#") for line in decoded.splitlines()) == 48
    assert request(second)["state"] == "running"  # Shutdown must stop the remaining task.


if __name__ == "__main__":
    os.environ.pop("INTERCUT_SOURCE", None)
    with serve() as url:
        check(url)
        folder = app.state.folder
    assert not folder.exists()
    print("Progress, cancellation, reconnect, decode and shutdown passed")
