"""`baton web`: a local, read-only web UI over project status and saved artifacts."""

import argparse
from dataclasses import dataclass
from datetime import UTC, datetime
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import signal
import sys
import threading
from time import monotonic
import traceback
from types import FrameType
from typing import Any, Callable, Iterator
from urllib.parse import parse_qs, unquote
import webbrowser

from .. import review_delta, watch
from ..artifacts import read_artifact
from ..errors import ProjectError
from ..review_records import RUN_ID
from ..slots import SLOT_NAMES
from . import attention, prs, views

HOST = "127.0.0.1"
DEFAULT_PORT = 8742
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; "
       "base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
# Mermaid's SVG output carries <style> elements and style attributes, so only pages with diagrams relax style-src.
MERMAID_CSP = CSP.replace("style-src 'self'", "style-src 'self' 'unsafe-inline'")
MERMAID_SCRIPT = "/static/vendor/mermaid.min.js"
DIAGRAM_VIEWER = (
    '<dialog id="diagram-viewer" class="diagram-viewer" aria-labelledby="diagram-viewer-title">'
    '<header class="diagram-toolbar"><h2 id="diagram-viewer-title">Mermaid diagram</h2>'
    '<div class="diagram-controls"><button type="button" data-zoom="out" aria-label="Zoom out">−</button>'
    '<output aria-label="Zoom level"></output>'
    '<button type="button" data-zoom="in" aria-label="Zoom in">+</button>'
    '<button type="button" data-zoom="fit">Fit to screen</button>'
    '<form method="dialog"><button autofocus>Close</button></form></div></header>'
    '<div class="diagram-viewport" role="region" aria-label="Scrollable diagram" tabindex="0">'
    '<div class="diagram-canvas"></div></div></dialog>'
)
STATIC_ROOT = Path(__file__).resolve().parent / "static"
STATIC_TYPES = {
    "app.css": "text/css; charset=utf-8",
    "app.js": "text/javascript; charset=utf-8",
    "favicon.png": "image/png",
    "vendor/markdown-it.umd.min.js": "text/javascript; charset=utf-8",
    "vendor/mermaid.min.js": "text/javascript; charset=utf-8",
    "vendor/markdown-it.LICENSE.txt": "text/plain; charset=utf-8",
    "vendor/mermaid.LICENSE.txt": "text/plain; charset=utf-8",
}
_static_cache: dict[str, tuple[bytes, str]] = {}


def static_file(name: str) -> tuple[bytes, str] | None:
    """A packaged static file and its ETag; only the fixed list is served."""
    if name not in STATIC_TYPES:
        return None
    if name not in _static_cache:
        data = (STATIC_ROOT / name).read_bytes()
        _static_cache[name] = (data, '"' + hashlib.sha256(data).hexdigest()[:32] + '"')
    return _static_cache[name]


def layout(page: views.Page) -> str:
    mermaid = f' data-mermaid="{MERMAID_SCRIPT}"' if page.mermaid else ""
    viewer = DIAGRAM_VIEWER if page.mermaid else ""
    return ("<!doctype html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            f"<title>{views.e(page.title)} · Baton</title><link rel=\"stylesheet\" href=\"/static/app.css\">"
            '<link rel="icon" href="/static/favicon.png" type="image/png">'
            "<script src=\"/static/vendor/markdown-it.umd.min.js\" defer></script>"
            "<script src=\"/static/app.js\" defer></script></head>"
            f"<body{mermaid}><header class=\"top\"><a class=\"brand\" href=\"/\">Baton</a>"
            "<span class=\"muted\">read-only</span>"
            "<form action=\"/search\" method=\"get\"><input type=\"search\" name=\"q\" placeholder=\"Search projects\" "
            "aria-label=\"Search projects\"></form></header>"
            f"<main>{page.body}</main><footer class=\"muted\">Third-party licenses: "
            "<a href=\"/static/vendor/markdown-it.LICENSE.txt\">markdown-it</a>, "
            f'<a href="/static/vendor/mermaid.LICENSE.txt">Mermaid</a></footer>{viewer}</body></html>\n')


class RequestManager(watch.ObservationManager):
    """A manager for one request: the registry location and archive listing are read once, not per lookup."""

    def __init__(self, deadline: float | None = None) -> None:
        super().__init__(deadline)
        self._archived: list[dict[str, Any]] | None = None

    def pause_needs_confirmation(self, project: dict[str, Any]) -> bool:
        owner = project.get("owner")
        if owner is None:
            return False
        try:
            record = self.owner_exit_record(project)
            limit = 4096
            data = read_artifact(record.parent, Path(record.name), limit=limit)
            return len(data) > limit or json.loads(data) != owner
        except (OSError, ProjectError, ValueError, RecursionError):
            return True

    def archived_projects(self) -> Iterator[dict[str, Any]]:
        if self._archived is None:
            self._archived = list(super().archived_projects())
        return iter(self._archived)


@dataclass
class LocalSnapshot:
    manager: RequestManager
    projects: list[dict[str, Any]]
    evidence: dict[str, dict[str, Any]]
    warnings: list[str]
    observed_at: str
    available: bool


class Dashboard:
    def __init__(self, *, notify: bool) -> None:
        self.monitor = watch.WebMonitor(notify=notify)
        self.lock = threading.Lock()
        self.closing = threading.Event()
        self.local: LocalSnapshot | None = None
        self.share_until = 0.0
        self.refresh: threading.Thread | None = None
        self.refresh_failed = False
        self.next_slot = 0

    def scan(self) -> LocalSnapshot:
        deadline = monotonic() + 5
        observed_at = datetime.now(UTC).isoformat(timespec="seconds")
        manager = RequestManager(deadline)
        try:
            warnings = watch.load_projects(manager)
        except ProjectError:
            return LocalSnapshot(manager, [], {}, ["Project registry unavailable."], observed_at, False)
        order = SLOT_NAMES[self.next_slot:] + SLOT_NAMES[:self.next_slot]
        self.next_slot = (self.next_slot + 1) % len(SLOT_NAMES)
        selected = [manager.state["projects"][slot] for slot in order if slot in manager.state["projects"]]
        return LocalSnapshot(manager, selected, attention.scan(manager, selected, deadline),
                             warnings, observed_at, True)

    def _refresh(self, head: bool) -> None:
        try:
            local = self.scan()
        except (OSError, ProjectError, ValueError, KeyError, TypeError, AttributeError):
            local = None
        with self.lock:
            if self.closing.is_set():
                return
            self.refresh_failed = local is None or not local.available
            if local is not None and local.available:
                self.local = local
                if not head:
                    self.monitor.snapshot(local.projects, start=True)

    def show(self, *, head: bool) -> views.Page:
        with self.lock:
            if self.closing.is_set():
                return views.Page("Coordinator slots", "Dashboard is stopping.", 503, fragment=True)
            refreshing = self.refresh is not None and self.refresh.is_alive()
            if self.local is None:
                self.local = self.scan()
                self.share_until = monotonic() + 15
            elif monotonic() >= self.share_until and not refreshing:
                # Measure from launch so the next 15-second poll can trigger another scan.
                self.share_until = monotonic() + 15
                self.refresh = threading.Thread(target=self._refresh, args=(head,))
                self.refresh.start()
                refreshing = True
            local = self.local
            if local.available:
                start = not head and not refreshing and not self.refresh_failed
                observations, warnings = self.monitor.snapshot(local.projects, start=start)
            else:
                observations, warnings = [], []
            if self.refresh_failed:
                warnings = [*warnings, "Local refresh failed. Showing previous scan."]
        return views.attention_page(local.manager, local.projects, local.evidence, observations,
                                    local.warnings, warnings, local.observed_at)

    def close(self) -> None:
        self.closing.set()
        with self.lock:
            self.monitor.close()
        if self.refresh is not None:
            self.refresh.join()


def review_delta_route(uuid: str, subpath: str) -> views.Page:
    prefix, _, run_id = subpath.partition("/")
    if prefix != "delta" or not views.UUID.fullmatch(uuid) or not RUN_ID.fullmatch(run_id):
        return views.not_found()
    manager = RequestManager(monotonic() + 5)
    if not views.registry_ready(manager):
        return views.not_initialized()
    try:
        watch.load_projects(manager)
    except ProjectError:
        return views.error_page(503, "Project registry unavailable", "Retry the review comparison.")
    projects = [project for project in manager.state["projects"].values() if project["uuid"] == uuid]
    if len(projects) != 1 or projects[0]["state"] not in ("active", "paused"):
        return views.not_found("No active or paused project has this UUID.")
    project = projects[0]
    try:
        comparison = review_delta.compare(project, run_id)
    except ProjectError as error:
        return views.error_page(404, "Review delta unavailable", review_delta.display_text(str(error)))
    return views.review_delta_page(project, comparison)


def route(path: str, query: dict[str, list[str]]) -> views.Page:
    """Render a decoded request path that is not a static file."""
    if path == "/":
        deadline = monotonic() + 5
        manager = RequestManager(deadline)
        try:
            if not manager.repo.is_dir() or not manager.layout.is_dir():
                return views.not_initialized()
            warnings = watch.load_projects(manager)
        except ProjectError as error:
            if "Conflicting" in str(error):
                return views.error_page(503, "Project registry conflict", str(error))
            return views.error_page(503, "Project registry unavailable", "Retry the dashboard refresh.")
        try:
            archive_page = int((query.get("archive_page") or ["1"])[0])
        except ValueError:
            archive_page = 1
        return views.overview(manager, warnings, archive_page)
    parts = path.split("/", 4)
    if len(parts) == 5 and parts[1] == "project" and parts[3] == "reviews":
        return review_delta_route(parts[2], parts[4])
    manager = RequestManager()
    if not views.registry_ready(manager):
        return views.not_initialized()
    if path == "/search":
        # search_projects loads the registry itself.
        return views.search_page(manager, (query.get("q") or [""])[0], (query.get("state") or ["all"])[0])
    manager.load()
    if len(parts) < 3 or parts[1] != "project":
        return views.not_found()
    project = views.find_project(manager, parts[2])
    if project is None:
        return views.not_found("No project has this UUID.")
    section = parts[3] if len(parts) > 3 else None
    if section is None:
        return views.project_page(manager, project)
    if section == "" and len(parts) == 4:
        return views.Page(project["name"], "", status=301, location=views.project_url(project["uuid"]))
    if section == "files":
        if len(parts) == 4:
            return views.Page("Files", "", status=301, location=views.project_url(project["uuid"], "/files/"))
        return views.files_page(manager, project, parts[4])
    if len(parts) > 4:
        return views.not_found()
    if section == "board":
        return views.board_page(manager, project)
    if section == "reviews":
        return views.reviews_page(manager, project)
    if section == "prs":
        return views.pull_requests_page(project, fragment=(query.get("fragment") or [""])[0] == "1")
    return views.not_found()


class Handler(BaseHTTPRequestHandler):
    server_version = "baton-web"
    sys_version = ""
    csp = CSP

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def end_headers(self) -> None:
        self.send_header("Content-Security-Policy", self.csp)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        super().end_headers()

    def __getattr__(self, name: str) -> Callable[[], None]:
        # Every method other than GET and HEAD, including unknown ones, is refused with 405.
        if name.startswith("do_"):
            return self.method_not_allowed
        raise AttributeError(name)

    def method_not_allowed(self) -> None:
        self.send(405, b"Method not allowed.\n", "text/plain; charset=utf-8", [("Allow", "GET, HEAD")])

    def do_GET(self) -> None:
        self.respond(head=False)

    def do_HEAD(self) -> None:
        self.respond(head=True)

    def send(self, status: int, body: bytes, content_type: str, headers: list[tuple[str, str]] | None = None,
             *, head: bool = False, csp: str = CSP) -> None:
        self.csp = csp
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for name, value in headers or []:
            self.send_header(name, value)
        self.end_headers()
        if not head:
            self.wfile.write(body)

    def send_page(self, page: views.Page, head: bool) -> None:
        headers = [("Cache-Control", "no-store")]
        if page.location is not None:
            headers.append(("Location", page.location))
        body = page.body if page.fragment else layout(page)
        self.send(page.status, body.encode(), "text/html; charset=utf-8", headers, head=head,
                  csp=MERMAID_CSP if page.mermaid else CSP)

    def respond(self, head: bool) -> None:
        # Loopback binding alone does not stop DNS rebinding: a foreign name resolving to 127.0.0.1.
        if self.headers.get("Host") != f"{HOST}:{self.server.server_port}":
            self.send(403, b"Forbidden host.\n", "text/plain; charset=utf-8", head=head)
            return
        # same-site would admit pages served from other loopback ports.
        if self.headers.get("Sec-Fetch-Site", "none") not in ("same-origin", "none"):
            self.send(403, b"Requests from other origins are refused.\n", "text/plain; charset=utf-8", head=head)
            return
        raw, _, query = self.path.partition("?")
        try:
            if not raw.startswith("/"):
                raise ValueError("not an origin-form path")
            path = unquote(raw, errors="strict")
            if "\0" in path:
                raise ValueError("NUL in path")
        except (UnicodeError, ValueError):
            self.send_page(views.error_page(400, "Bad request", "The request path is malformed."), head)
            return
        try:
            if path == "/favicon.ico" or path.startswith("/static/"):
                name = "favicon.png" if path == "/favicon.ico" else path.removeprefix("/static/")
                found = static_file(name)
                if found is None:
                    self.send_page(views.not_found(), head)
                    return
                data, etag = found
                if self.headers.get("If-None-Match") == etag:
                    self.send(304, b"", STATIC_TYPES[name], [("ETag", etag)], head=True)
                    return
                self.send(200, data, STATIC_TYPES[name], [("ETag", etag), ("Cache-Control", "no-cache")], head=head)
                return
            try:
                if path == "/attention":
                    page = self.server.dashboard.show(head=head)  # type: ignore[attr-defined]
                else:
                    page = route(path, parse_qs(query))
            except ProjectError as error:
                page = views.error_page(500, "Error", str(error))
            self.send_page(page, head)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            traceback.print_exc()
            try:
                self.send_page(views.error_page(500, "Error", "The page could not be rendered; see the server output."), head)
            except OSError:
                pass


class WebServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], handler: type[Handler], *, notify: bool = False) -> None:
        super().__init__(address, handler)
        self.dashboard = Dashboard(notify=notify)

    def server_close(self) -> None:
        try:
            if hasattr(self, "dashboard"):
                self.dashboard.close()
        finally:
            super().server_close()


def _interrupt(signum: int, frame: FrameType | None) -> None:
    raise KeyboardInterrupt


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="baton web", description="Serve a local, read-only web UI over project status "
                                     "and saved artifacts until interrupted with Ctrl-C.")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT,
                        help=f"Loopback port (default: {DEFAULT_PORT}; 0 picks a free port)")
    parser.add_argument("--open", action="store_true", help="Open the UI in the default browser")
    parser.add_argument("--notify", action="store_true", help="Send native notifications for observed PR changes")
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535")
    try:
        server = WebServer((HOST, args.port), Handler, notify=args.notify)
    except OSError as error:
        print(f"baton: cannot listen on {HOST}:{args.port}: {error.strerror or error}", file=sys.stderr)
        return 1
    url = f"http://{HOST}:{server.server_port}/"
    # A launcher may start this process with SIGINT ignored; Ctrl-C and SIGTERM must still stop it cleanly.
    signal.signal(signal.SIGINT, signal.default_int_handler)
    signal.signal(signal.SIGTERM, _interrupt)
    try:
        print(f"Baton web UI (read-only): {url}\nPress Ctrl-C to stop.", flush=True)
        if args.open:
            webbrowser.open(url)
        server.serve_forever()
    except KeyboardInterrupt:
        print("Stopped.", file=sys.stderr)
    finally:
        prs.terminate_all()
        server.server_close()
    return 0
