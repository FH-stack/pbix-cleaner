"""Local web application (standard library only: works on locked-down Windows machines).

    python -m pbicleaner ui            -> opens http://127.0.0.1:8765 in the browser

The server only listens on 127.0.0.1. Native file dialogs use tkinter (bundled
with the python.org installer); if it is missing the UI falls back to a path field.
"""
from __future__ import annotations

import json
import threading
import traceback
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .. import __version__
from ..analysis.analyzer import AnalysisOptions, analyze
from ..cleanup.runner import execute, preview, restore_backup
from .payload import build_payload

STATIC = Path(__file__).parent / "static"
STATE_DIR = Path.home() / ".pbicleaner"
_dialog_lock = threading.Lock()


# ---------------------------------------------------------------------------
def _recent() -> list[str]:
    try:
        data = json.loads((STATE_DIR / "recent.json").read_text(encoding="utf-8"))
        return [p for p in data if Path(p).exists()][:8]
    except (OSError, ValueError):
        return []


def _remember(path: str) -> None:
    items = [path] + [p for p in _recent() if p != path]
    try:
        STATE_DIR.mkdir(exist_ok=True)
        (STATE_DIR / "recent.json").write_text(json.dumps(items[:8], ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def _tk_available() -> bool:
    try:
        import tkinter  # noqa: F401

        return True
    except ImportError:
        return False


def pick_path(mode: str) -> str | None:
    import tkinter as tk
    from tkinter import filedialog

    with _dialog_lock:
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        try:
            if mode == "folder":
                p = filedialog.askdirectory(parent=root, title="Choisir le dossier du projet Power BI")
            else:
                p = filedialog.askopenfilename(
                    parent=root,
                    title="Choisir un projet Power BI",
                    filetypes=[("Projets Power BI", "*.pbip *.pbit *.pbix"), ("Tous les fichiers", "*.*")],
                )
        finally:
            root.destroy()
    return str(Path(p)) if p else None


def _options(body: dict) -> AnalysisOptions:
    return AnalysisOptions(include_rls=body.get("include_rls", True), keep=body.get("keep", []))


def _backups_for(path: str) -> list[dict]:
    p = Path(path)
    roots = {p.parent if p.is_file() else p, (p.parent if p.is_file() else p).parent}
    out = []
    for r in roots:
        bdir = r / "_pbicleaner_backups"
        if bdir.is_dir():
            for b in sorted(bdir.iterdir(), reverse=True):
                if b.is_dir():
                    out.append({"path": str(b), "name": b.name})
    return out


# ---------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = f"pbicleaner/{__version__}"

    def log_message(self, fmt: str, *args: Any) -> None:  # quieter console
        pass

    def _send(self, status: int, body: bytes, ctype: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, data: Any, status: int = 200) -> None:
        self._send(status, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def do_GET(self) -> None:  # noqa: N802
        if self.path in ("/", "/index.html"):
            self._send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
        elif self.path == "/api/state":
            self._json({"version": __version__, "recent": _recent(), "dialogs": _tk_available()})
        else:
            self._send(404, b"not found", "text/plain")

    def do_POST(self) -> None:  # noqa: N802
        # only accept same-origin calls (protection against other web pages)
        origin = self.headers.get("Origin")
        host = self.headers.get("Host", "")
        if origin and origin.split("://", 1)[-1] != host:
            self._json({"error": "origine refusée"}, HTTPStatus.FORBIDDEN)
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            route = self.path
            if route == "/api/pick":
                self._json({"path": pick_path(body.get("mode", "file"))})
            elif route == "/api/analyze":
                path = body["path"].strip().strip('"')
                if not Path(path).exists():
                    self._json({"error": f"Chemin introuvable : {path}"}, 400)
                    return
                res = analyze(path, body.get("reports") or [], _options(body))
                _remember(path)
                payload = build_payload(res, path)
                payload["backups"] = _backups_for(path)
                self._json(payload)
            elif route == "/api/preview":
                self._json(preview(body["path"], body.get("delete", []), body.get("hide", []),
                                   body.get("reports") or [], _options(body), body.get("remove_pq", True)))
            elif route == "/api/execute":
                self._json(execute(body["path"], body.get("delete", []), body.get("hide", []),
                                   body.get("reports") or [], _options(body), body.get("remove_pq", True)))
            elif route == "/api/restore":
                b = Path(body["backup"])
                if b.parent.name != "_pbicleaner_backups" or not b.is_dir():
                    self._json({"error": "sauvegarde invalide"}, 400)
                    return
                self._json({"restored": restore_backup(b, b.parent.parent)})
            else:
                self._json({"error": "route inconnue"}, 404)
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self._json({"error": f"{type(exc).__name__} : {exc}"}, 500)


def serve(port: int = 8765, open_browser: bool = True) -> None:
    httpd = None
    for p in range(port, port + 20):
        try:
            httpd = ThreadingHTTPServer(("127.0.0.1", p), Handler)
            break
        except OSError:
            continue
    if httpd is None:
        raise SystemExit("aucun port libre entre 8765 et 8784")
    url = f"http://127.0.0.1:{httpd.server_address[1]}/"
    print(f"pbicleaner {__version__} – interface disponible sur {url}")
    print("Laisse cette fenêtre ouverte pendant l'utilisation. Ctrl+C pour arrêter.")
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nArrêt.")
    finally:
        httpd.server_close()
