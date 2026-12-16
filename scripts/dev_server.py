#!/usr/bin/env python3
"""Local preview server that reloads the browser when a site file changes.

Serves the repository like `python3 -m http.server`, with caching off, and
adds one same-origin script to each HTML page. The script listens on an
event stream and reloads the page when a file under the repository changes.
The pages' Content-Security-Policy allows it: the script and the stream are
both served from this origin ('self').

Standard library only; for local use, never deployed.

    python3 scripts/dev_server.py            # http://localhost:8767/
    python3 scripts/dev_server.py --port 9000

Listens on both 127.0.0.1 and ::1, and exits if another server holds the port.
"""
import argparse
import http.server
import os
import socket
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WATCH_SUFFIXES = {".html", ".css", ".js", ".svg", ".png", ".jpg", ".jpeg", ".webp", ".json", ".xml"}
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".claude"}
SCRIPT_PATH = "/__livereload.js"
EVENTS_PATH = "/__livereload"
SCRIPT = b"""(() => {
  const connect = () => {
    const events = new EventSource('/__livereload');
    events.addEventListener('reload', () => location.reload());
    events.onerror = () => { events.close(); setTimeout(connect, 1000); };
  };
  connect();
})();
"""
TAG = f'<script src="{SCRIPT_PATH}"></script>'.encode()

state = {"version": 0}
changed = threading.Condition()


def snapshot():
    mtimes = {}
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            if Path(name).suffix.lower() in WATCH_SUFFIXES:
                path = os.path.join(dirpath, name)
                try:
                    mtimes[path] = os.stat(path).st_mtime_ns
                except OSError:
                    pass
    return mtimes


def watch(interval):
    before = snapshot()
    while True:
        time.sleep(interval)
        now = snapshot()
        if now != before:
            before = now
            with changed:
                state["version"] += 1
                changed.notify_all()


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, format, *args):
        if EVENTS_PATH not in self.path:
            super().log_message(format, *args)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == SCRIPT_PATH:
            return self.send_bytes(SCRIPT, "text/javascript; charset=utf-8")
        if path == EVENTS_PATH:
            return self.stream_events()
        file = Path(self.translate_path(path))
        if file.is_dir():
            file = file / "index.html"
            if not path.endswith("/"):
                return super().do_GET()  # let the base class redirect to the slash form
        if file.suffix == ".html" and file.is_file():
            body = file.read_bytes()
            at = body.lower().rfind(b"</body>")
            body = body[:at] + TAG + body[at:] if at != -1 else body + TAG
            return self.send_bytes(body, "text/html; charset=utf-8")
        return super().do_GET()

    def send_bytes(self, body, content_type):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def stream_events(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        seen = state["version"]
        try:
            self.wfile.write(b": connected\n\n")
            self.wfile.flush()
            while True:
                with changed:
                    changed.wait_for(lambda: state["version"] != seen, timeout=15)
                if state["version"] != seen:
                    seen = state["version"]
                    self.wfile.write(b"event: reload\ndata: 1\n\n")
                else:
                    self.wfile.write(b": keep-alive\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8767)
    parser.add_argument("--interval", type=float, default=0.5, help="seconds between file checks")
    args = parser.parse_args()
    # Listen on both loopback addresses: browsers often resolve localhost to ::1 first, and
    # another server holding either one would otherwise answer instead, without live reload.
    servers = []
    for family, host in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
        server_class = type("Server", (http.server.ThreadingHTTPServer,), {"address_family": family, "daemon_threads": True})
        try:
            servers.append(server_class((host, args.port), Handler))
        except OSError as error:
            for started in servers:
                started.server_close()
            raise SystemExit(f"Port {args.port} on {host} is already in use ({error.strerror}). "
                             f"Stop the other server (for example python3 -m http.server) or pass --port.")
    threading.Thread(target=watch, args=(args.interval,), daemon=True).start()
    for server in servers[1:]:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"Serving {ROOT} at http://localhost:{args.port}/ with live reload (Ctrl+C to stop)")
    try:
        servers[0].serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
