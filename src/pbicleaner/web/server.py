"""Local web application (standard library only: works on locked-down Windows machines).

    python -m pbicleaner ui            -> opens http://127.0.0.1:8765 in the browser

The server only listens on 127.0.0.1. Native file dialogs use tkinter (bundled
with the python.org installer); if it is missing the UI falls back to a path field.
"""
from __future__ import annotations

import json
import re
import subprocess
import urllib.request
import tempfile
import threading
import traceback
import webbrowser
from datetime import datetime
from urllib.parse import quote
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .. import __version__
from ..analysis.analyzer import AnalysisOptions, analyze
from ..cleanup.data import DataError, clear_project_data, pbit_from_pbix, data_status, is_data_backup
from ..cleanup.runner import execute, preview, restore_backup
from ..export import default_name, export_html, export_xlsx
from ..export.doc import export_doc_html, export_doc_md
from ..loaders import live
from ..loaders.project import is_live_path
from ..organize.apply import SUPPORTED as FOLDER_FORMATS
from ..organize.apply import run as organize_run
from ..organize.folders import FolderOptions
from ..organize.folders import suggest as suggest_folders
from .payload import build_payload

STATIC = Path(__file__).parent / "static"
STATE_DIR = Path.home() / ".pbicleaner"
_dialog_lock = threading.Lock()
_last: dict[str, Any] = {}  # last analysis (reused by exports)


# ---------------------------------------------------------------------------
def _load_recent() -> list[dict]:
    try:
        data = json.loads((STATE_DIR / "recent.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    out = []
    for item in data:
        if isinstance(item, str):  # v0.2 format
            item = {"path": item}
        if isinstance(item, dict) and item.get("path") and Path(item["path"]).exists():
            out.append(item)
    return out[:10]


def _recent() -> list[dict]:
    return _load_recent()


def _remember(path: str, payload: dict | None = None) -> None:
    entry = {"path": path}
    if payload:
        s = payload["summary"]
        entry.update({
            "name": s.get("model") or Path(path).stem, "format": s.get("model_format"),
            "score": s["health"]["score"], "grade": s["health"]["grade"],
            "unused": sum(v["unused"] for v in s["objects"].values()),
            "errors": s["findings"]["error"], "date": datetime.now().strftime("%d/%m/%Y %H:%M"),
        })
    items = [entry] + [p for p in _load_recent() if p["path"] != path]
    try:
        STATE_DIR.mkdir(exist_ok=True)
        (STATE_DIR / "recent.json").write_text(json.dumps(items[:10], ensure_ascii=False), encoding="utf-8")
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
                    filetypes=[("Power BI", "*.pbip *.pbix *.pbit *.vpax *.bim"), ("Tous les fichiers", "*.*")],
                )
        finally:
            root.destroy()
    return str(Path(p)) if p else None


def _key(body: dict) -> str:
    return json.dumps([body["path"], body.get("reports") or [], body.get("vpax") or None,
                       body.get("heavy_page") or None])


def _cached(body: dict):
    path, reports = body["path"], body.get("reports") or []
    return _last["result"] if _last.get("key") == _key(body) else analyze(path, reports, _options(body))


def _options(body: dict) -> AnalysisOptions:
    opts = AnalysisOptions(include_rls=body.get("include_rls", True), keep=body.get("keep", []),
                           vpax=(body.get("vpax") or "").strip().strip('"') or None)
    try:
        if body.get("heavy_page"):
            opts.heavy_page_threshold = max(1, int(body["heavy_page"]))
    except (TypeError, ValueError):
        pass
    return opts


def _backups_for(path: str, pbix: str | None = None) -> list[dict]:
    if is_live_path(path):
        if not pbix:
            return []
        path = pbix
    p = Path(path)
    roots = {p.parent if p.is_file() else p, (p.parent if p.is_file() else p).parent}
    out = []
    for r in roots:
        bdir = r / "_pbicleaner_backups"
        if bdir.is_dir():
            for b in sorted(bdir.iterdir(), reverse=True):
                if b.is_dir():
                    out.append({"path": str(b), "name": b.name, "kind": "data" if is_data_backup(b) else "folder"})
                elif b.suffix.lower() == ".pbix":
                    out.append({"path": str(b), "name": b.name, "kind": "pbix"})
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
            self._json({"version": __version__, "recent": _recent(), "dialogs": _tk_available(),
                        "windows": live.IS_WINDOWS})
        elif self.path == "/api/desktop":
            self._json(live.discover())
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
                if not is_live_path(path) and not Path(path).exists():
                    self._json({"error": f"Chemin introuvable : {path}"}, 400)
                    return
                live.invalidate()  # always re-read an open Power BI Desktop model
                reports = body.get("reports") or []
                res = analyze(path, reports, _options(body))
                payload = build_payload(res, path)
                info = res.project.live
                payload["live"] = {k: v for k, v in info.items() if k != "bim"} if info else None
                payload["reports_extra"] = reports
                payload["backups"] = _backups_for(path, info.get("pbix") if info else None)
                payload["data"] = data_status(path, payload["live"])
                payload["heavy_page"] = body.get("heavy_page") or None
                _last.update({"key": _key(dict(body, path=path)), "result": res})
                remembered = info.get("pbix") if info and info.get("pbix") else path
                if not is_live_path(remembered):
                    _remember(remembered, payload)
                self._json(payload)
            elif route == "/api/export":
                path = body["path"]
                res = _cached(body)
                fmt = body.get("format", "html")
                suffix = {"xlsx": "xlsx", "doc-md": "md"}.get(fmt, "html")
                writer = {"xlsx": export_xlsx, "doc-html": export_doc_html, "doc-md": export_doc_md}.get(fmt, export_html)
                with tempfile.TemporaryDirectory() as tmp:
                    out = Path(tmp) / f"export.{suffix}"
                    writer(res, out, path)
                    data = out.read_bytes()
                name = default_name(res, suffix, doc=fmt.startswith("doc"))
                ctype = {"xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                         "md": "text/markdown; charset=utf-8"}.get(suffix, "text/html; charset=utf-8")
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(name)}")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            elif route == "/api/preview":
                self._json(preview(body["path"], body.get("delete", []), body.get("hide", []),
                                   body.get("reports") or [], _options(body), body.get("remove_pq", True),
                                   body.get("fix", [])))
            elif route == "/api/execute":
                self._json(execute(body["path"], body.get("delete", []), body.get("hide", []),
                                   body.get("reports") or [], _options(body), body.get("remove_pq", True),
                                   body.get("fix", [])))
            elif route == "/api/clear-data":
                path = body["path"]
                info = body.get("live")
                try:
                    if (info and info.get("port")) or path.strip().strip('"').lower().endswith(".pbix"):
                        pbix = path.strip().strip('"') if path.strip().strip('"').lower().endswith(".pbix") else None
                        res = pbit_from_pbix(pbix, info)
                    else:
                        res = clear_project_data(path, backup=body.get("backup", True))
                except (DataError, live.LiveError) as exc:
                    self._json({"error": str(exc)}, 400)
                    return
                if res.get("pbit"):
                    res["status"] = dict(data_status(path, info), pbit=res["pbit"])
                else:
                    res["status"] = data_status(path)
                res["backups"] = _backups_for(path, info.get("pbix") if info else None)
                self._json(res)
            elif route == "/api/folders/suggest":
                res = _cached(body)
                prop = suggest_folders(res, FolderOptions.from_dict(body.get("options")))
                out = prop.to_dict()
                out["supported"] = res.project.model is not None and res.project.model.source_format in FOLDER_FORMATS
                self._json(out)
            elif route in ("/api/folders/preview", "/api/folders/apply"):
                self._json(organize_run(body["path"], body.get("folders"), FolderOptions.from_dict(body.get("options")),
                                        body.get("reports") or [], _options(body),
                                        dry_run=route.endswith("preview")))
            elif route == "/api/shutdown":
                # lets a newer pbicleaner replace this one (POST only, same-origin check above)
                self._json({"ok": True, "version": __version__})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
            elif route == "/api/restore":
                b = Path(body["backup"])
                if b.parent.name != "_pbicleaner_backups" or not b.is_dir():
                    if b.parent.name == "_pbicleaner_backups" and b.suffix.lower() == ".pbix":
                        self._json({"error": "pour revenir à cette copie .pbix : ferme Power BI Desktop sans "
                                             f"enregistrer, ou ouvre directement {b}"}, 400)
                        return
                    self._json({"error": "sauvegarde invalide"}, 400)
                    return
                self._json({"restored": restore_backup(b, b.parent.parent)})
            else:
                self._json({"error": "route inconnue"}, 404)
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self._json({"error": f"{type(exc).__name__} : {exc}"}, 500)


def _probe(port: int) -> str | None:
    """Version of a pbicleaner server already listening on this port, else None."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=1.5) as r:
            if not (r.headers.get("Server") or "").startswith("pbicleaner/"):
                return None
            return str(json.load(r).get("version") or "?")
    except Exception:
        return None


def _windows_pid_listening(port: int) -> int | None:
    try:
        out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return None
    for line in out.splitlines():
        m = re.match(rf"\s*TCP\s+127\.0\.0\.1:{port}\s+\S+\s+LISTENING\s+(\d+)", line)
        if m:
            return int(m.group(1))
    return None


def _stop_old_servers(first: int, last: int) -> None:
    """Close pbicleaner windows left running (an old version would keep port 8765
    and the browser would keep showing it)."""
    import time

    for p in range(first, last):
        old = _probe(p)
        if old is None:
            continue
        print(f"Une autre fenêtre pbicleaner (version {old}) tourne sur le port {p} : fermeture…")
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{p}/api/shutdown", data=b"{}", method="POST",
                                         headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=3).read()
        except Exception:
            pid = _windows_pid_listening(p) if live.IS_WINDOWS else None
            if pid:  # versions before 0.4.0 have no /api/shutdown
                subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, timeout=10)
        for _ in range(20):
            if _probe(p) is None:
                break
            time.sleep(0.25)
        else:
            print(f"  ! impossible de la fermer : ferme la fenêtre noire pbicleaner restée ouverte (port {p}).")


def serve(port: int = 8765, open_browser: bool = True) -> None:
    _stop_old_servers(port, port + 20)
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
