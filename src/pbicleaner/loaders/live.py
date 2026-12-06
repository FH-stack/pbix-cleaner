"""Bridge to a .pbix opened in Power BI Desktop (same idea as Measure Killer / DAX Studio).

Power BI Desktop runs a local Analysis Services engine (msmdsrv.exe) on a random
port. We
  1. discover the running instances (PowerShell CIM query, with a fallback that
     scans the AnalysisServicesWorkspaces folders for ``msmdsrv.port.txt``);
  2. read the full model with the Tabular Object Model (TOM) DLLs shipped with
     Power BI Desktop, loaded from Windows PowerShell -> TMSL JSON (= model.bim)
     plus column sizes from the storage DMVs;
  3. optionally write the supported external-tool changes back (delete
     measures, hide objects). The user then saves in Power BI Desktop, or closes
     without saving to undo.

No executable is shipped: only Microsoft-signed powershell.exe and DLLs are used,
which matters on PCs protected by Device Guard / WDAC. When PowerShell runs in
"ConstrainedLanguage" mode (common with WDAC) the DLLs cannot be loaded; the
caller then gets a clear French explanation and alternatives (.vpax, .pbit, PBIP).
"""
from __future__ import annotations

import base64
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Optional


class LiveError(RuntimeError):
    """Raised with a user-facing French message."""


IS_WINDOWS = sys.platform == "win32"

CLM_HELP = (
    "PowerShell fonctionne en mode restreint (ConstrainedLanguage) sur ce PC, en général à cause de "
    "Device Guard / WDAC : il ne peut pas charger les composants Microsoft qui lisent le modèle ouvert. "
    "Solutions : (1) dans Power BI Desktop, Fichier > Enregistrer sous > type « Projet Power BI (.pbip) » "
    "puis analyser le .pbip (analyse ET optimisation complètes) ; (2) Fichier > Exporter > Modèle Power BI "
    "(.pbit) puis analyser le .pbit ; (3) exporter un .vpax avec DAX Studio ou Bravo et l'ouvrir ici."
)
NO_TOM_HELP = (
    "Les composants Microsoft « Tabular Object Model » sont introuvables (normalement fournis avec "
    "Power BI Desktop). " + CLM_HELP.split("Solutions : ", 1)[1].capitalize()
)

# ---------------------------------------------------------------------------
# PowerShell helpers
# ---------------------------------------------------------------------------
_PS_LOAD_TOM = r"""
function Import-Tom([string[]]$dirs) {
  $names = 'Microsoft.AnalysisServices.Core.dll','Microsoft.AnalysisServices.dll','Microsoft.AnalysisServices.Tabular.Json.dll','Microsoft.AnalysisServices.Tabular.dll','Microsoft.AnalysisServices.AdomdClient.dll'
  foreach ($d in $dirs) {
    if ($d -and (Test-Path -LiteralPath (Join-Path $d 'Microsoft.AnalysisServices.Tabular.dll'))) {
      foreach ($n in $names) { $f = Join-Path $d $n; if (Test-Path -LiteralPath $f) { try { Add-Type -Path $f -ErrorAction Stop } catch { } } }
      if ('Microsoft.AnalysisServices.Tabular.Server' -as [type]) { return $d }
    }
  }
  foreach ($n in 'Microsoft.AnalysisServices.Tabular','Microsoft.AnalysisServices.AdomdClient') { try { [void][Reflection.Assembly]::LoadWithPartialName($n) } catch { } }
  if ('Microsoft.AnalysisServices.Tabular.Server' -as [type]) { return 'GAC' }
  return $null
}
$mode = "$($ExecutionContext.SessionState.LanguageMode)"
if ($mode -ne 'FullLanguage') { Write-Output "PBIC_CLM:$mode"; exit 3 }
$tomDir = Import-Tom $dirs
if (-not $tomDir) { Write-Output 'PBIC_NOTOM'; exit 4 }
"""

_PS_DISCOVER = r"""
$ErrorActionPreference = 'SilentlyContinue'
$out = @()
foreach ($p in @(Get-CimInstance Win32_Process -Filter "Name='msmdsrv.exe'")) {
  $par = Get-CimInstance Win32_Process -Filter "ProcessId=$($p.ParentProcessId)"
  $title = ''
  try { $title = (Get-Process -Id $p.ParentProcessId).MainWindowTitle } catch { }
  $out += [pscustomobject]@{ pid = $p.ProcessId; cmd = "$($p.CommandLine)"; parent_pid = $p.ParentProcessId;
    parent_name = "$($par.Name)"; parent_cmd = "$($par.CommandLine)"; parent_exe = "$($par.ExecutablePath)"; title = "$title" }
}
[pscustomobject]@{ mode = "$($ExecutionContext.SessionState.LanguageMode)"; instances = @($out) } | ConvertTo-Json -Depth 4 -Compress
"""

_PS_EXTRACT = r"""
$ErrorActionPreference = 'Stop'
$srv = New-Object Microsoft.AnalysisServices.Tabular.Server
$srv.Connect("Data Source=localhost:$port")
$db = $srv.Databases[0]
$o = New-Object Microsoft.AnalysisServices.Tabular.SerializeOptions
$o.IgnoreInferredObjects = $true; $o.IgnoreInferredProperties = $true; $o.IgnoreTimestamps = $true
$json = [Microsoft.AnalysisServices.Tabular.JsonSerializer]::SerializeDatabase($db, $o)
$enc = New-Object System.Text.UTF8Encoding $false
[IO.File]::WriteAllText($outModel, $json, $enc)
$srv.Disconnect()
$cols = @(); $segs = @()
try {
  $cn = New-Object Microsoft.AnalysisServices.AdomdClient.AdomdConnection("Data Source=localhost:$port")
  $cn.Open()
  $cmd = $cn.CreateCommand()
  $cmd.CommandText = "SELECT DIMENSION_NAME, ATTRIBUTE_NAME, COLUMN_ID, DICTIONARY_SIZE FROM `$SYSTEM.DISCOVER_STORAGE_TABLE_COLUMNS WHERE COLUMN_TYPE = 'BASIC_DATA'"
  $r = $cmd.ExecuteReader()
  while ($r.Read()) { $cols += ,@("$($r.GetValue(0))", "$($r.GetValue(1))", "$($r.GetValue(2))", [double]$r.GetValue(3)) }
  $r.Close()
  $cmd.CommandText = "SELECT DIMENSION_NAME, TABLE_ID, COLUMN_ID, USED_SIZE FROM `$SYSTEM.DISCOVER_STORAGE_TABLE_COLUMN_SEGMENTS"
  $r = $cmd.ExecuteReader()
  while ($r.Read()) { $segs += ,@("$($r.GetValue(0))", "$($r.GetValue(1))", "$($r.GetValue(2))", [double]$r.GetValue(3)) }
  $r.Close(); $cn.Close()
} catch { }
[IO.File]::WriteAllText($outSizes, (ConvertTo-Json -InputObject @{ columns = $cols; segments = $segs } -Depth 4 -Compress), $enc)
Write-Output "PBIC_OK:$tomDir"
"""

_PS_APPLY = r"""
$ErrorActionPreference = 'Stop'
$ops = Get-Content -Raw -LiteralPath $opsFile -Encoding UTF8 | ConvertFrom-Json
$srv = New-Object Microsoft.AnalysisServices.Tabular.Server
$srv.Connect("Data Source=localhost:$port")
$db = $srv.Databases[0]
$done = 0
foreach ($op in $ops) {
  $t = $db.Model.Tables.Find($op.table)
  if (-not $t) { continue }
  if ($op.action -eq 'delete' -and $op.kind -eq 'measure') {
    $m = $t.Measures.Find($op.name); if ($m) { [void]$t.Measures.Remove($m); $done++ }
  } elseif ($op.action -eq 'hide') {
    if ($op.kind -eq 'table') { $t.IsHidden = $true; $done++ }
    elseif ($op.kind -eq 'column') { $c = $t.Columns.Find($op.name); if ($c) { $c.IsHidden = $true; $done++ } }
    elseif ($op.kind -eq 'measure') { $m = $t.Measures.Find($op.name); if ($m) { $m.IsHidden = $true; $done++ } }
  } elseif ($op.action -eq 'folder' -and $op.kind -eq 'measure') {
    $m = $t.Measures.Find($op.name); if ($m) { $m.DisplayFolder = [string]$op.folder; $done++ }
  }
}
[void]$db.Model.SaveChanges()
$srv.Disconnect()
Write-Output "PBIC_OK:$done"
"""


def _ps_quote(v: str) -> str:
    return "'" + str(v).replace("'", "''") + "'"


def _run_ps(script: str, timeout: int = 180) -> tuple[int, str, str]:
    if not IS_WINDOWS:
        raise LiveError("La connexion à Power BI Desktop n'est disponible que sous Windows.")
    enc = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    exe = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    cmd = [str(exe) if exe.exists() else "powershell.exe", "-NoProfile", "-NonInteractive",
           "-ExecutionPolicy", "Bypass", "-EncodedCommand", enc]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout, creationflags=flags)
    except FileNotFoundError as exc:
        raise LiveError("PowerShell est introuvable sur ce PC.") from exc
    except subprocess.TimeoutExpired as exc:
        raise LiveError("Power BI Desktop ne répond pas (délai dépassé).") from exc
    dec = lambda b: b.decode("utf-8", "replace") if b else ""  # noqa: E731
    return p.returncode, dec(p.stdout), dec(p.stderr)


def _check(rc: int, out: str, err: str) -> str:
    if "PBIC_CLM:" in out:
        raise LiveError(CLM_HELP)
    if "PBIC_NOTOM" in out:
        raise LiveError(NO_TOM_HELP)
    if rc != 0 or "PBIC_OK" not in out:
        msg = (err or out).strip().splitlines()
        detail = " ".join(msg[:3])[:400] if msg else f"code {rc}"
        raise LiveError(f"Échec de la lecture/écriture dans Power BI Desktop : {detail}")
    return out


def _tom_dirs(extra: Optional[str] = None) -> list[str]:
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    dirs = [extra, rf"{pf}\Microsoft Power BI Desktop\bin", rf"{pf86}\Microsoft Power BI Desktop\bin",
            rf"{pf}\DAX Studio", rf"{pf86}\Tabular Editor", rf"{pf}\Tabular Editor 3"]
    return [d for d in dirs if d]


def _prelude(dirs: list[str], **vars: str) -> str:
    lines = ["$dirs = @(" + ",".join(_ps_quote(d) for d in dirs) + ")"]
    lines += [f"${k} = {_ps_quote(v)}" for k, v in vars.items()]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------
_S_ARG = re.compile(r'-s\s+"([^"]+)"|-s\s+(\S+)', re.I)
_PBIX_ARG = re.compile(r'"([^"]+\.pbi[xt])"|(\S+\.pbi[xt])\b', re.I)


def _port_from_dir(data_dir: Path) -> Optional[int]:
    f = data_dir / "msmdsrv.port.txt"
    try:
        raw = f.read_bytes()
    except OSError:
        return None
    for enc in ("utf-16", "utf-8-sig", "latin-1"):
        try:
            txt = raw.decode(enc).strip("\x00\ufeff \r\n")
            if txt.isdigit():
                return int(txt)
        except UnicodeDecodeError:
            continue
    return None


def _port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.4):
            return True
    except OSError:
        return False


def _workspace_roots() -> list[Path]:
    roots = []
    la = os.environ.get("LOCALAPPDATA")
    up = os.environ.get("USERPROFILE")
    if la:
        roots.append(Path(la) / "Microsoft" / "Power BI Desktop" / "AnalysisServicesWorkspaces")
    if up:
        roots.append(Path(up) / "Microsoft" / "Power BI Desktop Store App" / "AnalysisServicesWorkspaces")
    return roots


def _name_from_title(title: str) -> Optional[str]:
    t = (title or "").strip()
    for suf in (" - Power BI Desktop", " – Power BI Desktop"):
        if t.endswith(suf):
            return t[: -len(suf)].strip() or None
    return t or None


def discover() -> dict:
    """List Power BI Desktop instances: [{port, name, pbix, title, workspace, exe_dir}]."""
    if not IS_WINDOWS:
        return {"available": False, "instances": [], "message": "Disponible uniquement sous Windows."}
    found: dict[int, dict] = {}
    mode = None
    try:
        rc, out, _ = _run_ps(_PS_DISCOVER, timeout=40)
        data = json.loads(out.strip().splitlines()[-1]) if out.strip() else {}
        mode = data.get("mode")
        inst = data.get("instances") or []
        if isinstance(inst, dict):
            inst = [inst]
        for i in inst:
            m = _S_ARG.search(i.get("cmd") or "")
            if not m:
                continue
            ddir = Path(m.group(1) or m.group(2))
            port = _port_from_dir(ddir)
            if not port:
                continue
            pbix = None
            pm = _PBIX_ARG.search(i.get("parent_cmd") or "")
            if pm:
                cand = Path(pm.group(1) or pm.group(2))
                pbix = str(cand) if cand.exists() else None
            exe = i.get("parent_exe") or ""
            found[port] = {
                "port": port, "title": i.get("title") or "", "pbix": pbix,
                "name": (Path(pbix).stem if pbix else _name_from_title(i.get("title"))) or f"Power BI Desktop ({port})",
                "workspace": str(ddir.parent), "exe_dir": str(Path(exe).parent) if exe else None,
                "desktop": "pbidesktop" in (i.get("parent_name") or "").lower(),
            }
    except (LiveError, ValueError, OSError):
        pass
    # fallback / complement: scan the workspace folders
    for root in _workspace_roots():
        if not root.is_dir():
            continue
        for ws in root.iterdir():
            port = _port_from_dir(ws / "Data")
            if port and port not in found and _port_open(port):
                found[port] = {"port": port, "title": "", "pbix": None, "name": f"Power BI Desktop ({port})",
                               "workspace": str(ws), "exe_dir": None, "desktop": True}
    insts = sorted(found.values(), key=lambda x: x["name"].lower())
    return {"available": True, "instances": insts, "language_mode": mode,
            "restricted": bool(mode and mode != "FullLanguage")}


def find_instance_for(pbix: Path | str) -> Optional[dict]:
    pbix = Path(pbix)
    insts = discover().get("instances", [])
    for i in insts:
        if i.get("pbix") and Path(i["pbix"]).resolve() == pbix.resolve():
            return i
    stem = pbix.stem.lower()
    by_name = [i for i in insts if (i.get("name") or "").lower() == stem
               or stem == (_name_from_title(i.get("title") or "") or "").lower()]
    if len(by_name) == 1:
        return by_name[0]
    # PowerShell unusable: only the workspace scan found the engine, without any file name.
    unnamed = [i for i in insts if not i.get("pbix") and not i.get("title")]
    if len(insts) == 1 and len(unnamed) == 1:
        return unnamed[0]
    return None


# ---------------------------------------------------------------------------
# Model extraction (cached: preview / execute re-analyse several times)
# ---------------------------------------------------------------------------
_CACHE: dict[int, tuple[float, dict, dict]] = {}


def invalidate(port: Optional[int] = None) -> None:
    if port is None:
        _CACHE.clear()
    else:
        _CACHE.pop(int(port), None)


# Why TOM could not be used, per port (absent = TOM works). When TOM is unusable we
# read the workspace files instead (``sqlitedb.py``): full analysis, read-only.
_TOM_ERROR: dict[int, str] = {}
_TOM_BLOCKED: Optional[str] = None  # ConstrainedLanguage / no TOM: same for every port, don't retry


def workspace_for_port(port: int) -> Optional[Path]:
    """The AnalysisServicesWorkspace folder whose engine listens on ``port``."""
    for root in _workspace_roots():
        try:
            wss = list(root.iterdir()) if root.is_dir() else []
        except OSError:
            continue
        for ws in wss:
            if _port_from_dir(ws / "Data") == int(port):
                return ws
    return None


def tom_error(port: int) -> Optional[str]:
    """French reason why the model on ``port`` was read from files (read-only), else None."""
    return _TOM_ERROR.get(int(port))


def fetch_model(port: int, exe_dir: Optional[str] = None, use_cache: bool = True,
                workspace: Optional[str] = None) -> tuple[dict, dict]:
    """Return (TMSL database dict, {node_id: size_in_bytes}).

    Tries the TOM DLLs through Windows PowerShell first (exact sizes, writable).
    When that is impossible (PowerShell in ConstrainedLanguage, Microsoft Store
    version, DLLs missing or refused...) reads the engine's ``metadata.sqlitedb``
    in the Desktop workspace folder instead (complete model, read-only).
    """
    global _TOM_BLOCKED
    port = int(port)
    if use_cache and port in _CACHE:
        return _CACHE[port][1], _CACHE[port][2]
    err: Optional[str] = _TOM_BLOCKED
    if err is None:
        try:
            bim, sizes = _fetch_tom(port, exe_dir)
            _TOM_ERROR.pop(port, None)
            _CACHE[port] = (time.time(), bim, sizes)
            return bim, sizes
        except LiveError as exc:
            err = str(exc)
            if err in (CLM_HELP, NO_TOM_HELP):
                _TOM_BLOCKED = err
    bim, sizes = _fetch_files(port, workspace, err)
    _TOM_ERROR[port] = err
    _CACHE[port] = (time.time(), bim, sizes)
    return bim, sizes


def _fetch_files(port: int, workspace: Optional[str], tom_err: Optional[str]) -> tuple[dict, dict]:
    from . import sqlitedb

    ws = Path(workspace) if workspace else None
    if ws is None or sqlitedb.find_metadata(ws) is None:
        ws = workspace_for_port(port)
    meta = sqlitedb.find_metadata(ws) if ws else None
    if meta is None:
        raise LiveError(tom_err or "Le dossier de travail de Power BI Desktop est introuvable.")
    try:
        return sqlitedb.read_metadata(meta)
    except (OSError, ValueError, KeyError, sqlite3.Error) as exc:
        raise LiveError(f"Lecture des fichiers de travail de Power BI Desktop impossible ({exc}). "
                        f"{tom_err or ''}".strip()) from exc


def _fetch_tom(port: int, exe_dir: Optional[str] = None) -> tuple[dict, dict]:
    with tempfile.TemporaryDirectory(prefix="pbicleaner_live_") as tmp:
        om, osz = Path(tmp) / "model.json", Path(tmp) / "sizes.json"
        script = _prelude(_tom_dirs(exe_dir), port=str(port), outModel=str(om), outSizes=str(osz)) \
            + _PS_LOAD_TOM + _PS_EXTRACT
        _check(*_run_ps(script))
        bim = json.loads(om.read_text(encoding="utf-8-sig"))
        try:
            raw = json.loads(osz.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            raw = {}
    return bim, sizes_from_dmv(raw)


def sizes_from_dmv(raw: dict) -> dict[str, int]:
    """Aggregate DISCOVER_STORAGE_TABLE_COLUMNS(+_SEGMENTS) rows into column/table sizes."""
    from ..model import graph as g

    cols = raw.get("columns") or []
    segs = raw.get("segments") or []
    col_name: dict[tuple[str, str], str] = {}
    out: dict[str, int] = {}
    for row in cols:
        if len(row) < 4:
            continue
        table, col, cid, dic = row[0], row[1], row[2], row[3] or 0
        if col.startswith("RowNumber-"):
            continue
        col_name[(table, cid)] = col
        nid = g.column_id(table, col)
        out[nid] = out.get(nid, 0) + int(dic)
    for row in segs:
        if len(row) < 4:
            continue
        table, tid, cid, used = row[0], row[1], row[2], row[3] or 0
        if tid.startswith(("H$", "R$", "U$")):
            continue
        col = col_name.get((table, cid))
        if col:
            nid = g.column_id(table, col)
            out[nid] = out.get(nid, 0) + int(used)
    tables: dict[str, int] = {}
    for nid, sz in list(out.items()):
        t = nid[len(g.COLUMN) + 1:].rsplit("[", 1)[0]
        tables[t] = tables.get(t, 0) + sz
    for t, sz in tables.items():
        out[g.table_id(t)] = sz
    return out


def apply_changes(port: int, ops: list[dict], exe_dir: Optional[str] = None) -> int:
    """ops: [{action: delete|hide|folder, kind: measure|column|table, table, name[, folder]}] -> number of changes."""
    if _TOM_BLOCKED:
        raise LiveError("Modification impossible depuis pbicleaner : le modèle ouvert a été lu en lecture seule "
                        "(fichiers de travail de Power BI Desktop). " + _TOM_BLOCKED)
    with tempfile.TemporaryDirectory(prefix="pbicleaner_live_") as tmp:
        f = Path(tmp) / "ops.json"
        f.write_text(json.dumps(ops, ensure_ascii=False), encoding="utf-8")
        script = _prelude(_tom_dirs(exe_dir), port=str(int(port)), opsFile=str(f)) + _PS_LOAD_TOM + _PS_APPLY
        out = _check(*_run_ps(script))
    invalidate(port)
    m = re.search(r"PBIC_OK:(\d+)", out)
    return int(m.group(1)) if m else 0
