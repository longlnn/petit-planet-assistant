"""In-app GitHub Release Auto-Updater (check, download with progress, overwrite & auto-relaunch).

Pure Python stdlib (urllib + zipfile + subprocess) with Unicode-safe PowerShell atomic
overwrite on Windows so running `.exe` / `_internal` DLLs are replaced cleanly while
preserving user `data/`, `logs/`, `config/user_config.json`, and custom `templates/*.png`.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Callable
from urllib.error import URLError
from urllib.request import Request, urlopen
import zipfile

from .. import __version__ as PKG_VERSION
from ..config import IS_FROZEN, PROJECT_ROOT

DEFAULT_GITHUB_REPO = "longlnn/petit-planet-assistant"
IS_WINDOWS = sys.platform == "win32"
CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200


def _resolve_powershell_exe() -> str:
    """Resolve the full path to Windows PowerShell 5.1 so PATH quirks never block updates."""
    if IS_WINDOWS:
        sys_root = os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows"
        ps = Path(sys_root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        if ps.is_file():
            return str(ps)
    return shutil.which("powershell") or "powershell"


def parse_version(tag: str) -> tuple[int, ...]:
    """Parse version tags like 'v1.0.11' or '1.2.3-beta' into comparable integer tuples."""
    cleaned = str(tag or "").strip().lstrip("vV")
    nums = re.findall(r"\d+", cleaned)
    if not nums:
        return (0,)
    return tuple(int(n) for n in nums[:4])


def is_newer_version(latest_tag: str, current_tag: str) -> bool:
    """Return True strictly when `latest_tag` is newer than `current_tag`."""
    a = parse_version(latest_tag)
    b = parse_version(current_tag)
    max_len = max(len(a), len(b))
    a_pad = a + (0,) * (max_len - len(a))
    b_pad = b + (0,) * (max_len - len(b))
    return a_pad > b_pad


def get_current_version(app_root: Path | None = None) -> str:
    """Return current app version.

    - When running the frozen Windows EXE against its own install root (`app_root is None` or
      `app_root == PROJECT_ROOT`), ALWAYS trust the compiled-in `PKG_VERSION` (`__version__`)
      as ground truth and auto-sync `VERSION.txt` so stale files never show an old version.
    - When an explicit custom `app_root` (e.g. a temp test directory) is provided, reads
      `VERSION.txt` (UTF-8 BOM-safe) if present.
    """
    pkg_v = str(PKG_VERSION or "1.0.0").strip()
    pkg_tag = pkg_v if pkg_v.startswith("v") else f"v{pkg_v}"
    is_own_root = app_root is None
    if not is_own_root:
        try:
            is_own_root = Path(app_root).resolve() == PROJECT_ROOT.resolve()
        except Exception:
            is_own_root = False
    if IS_FROZEN and is_own_root:
        try:
            ver_file = PROJECT_ROOT / "VERSION.txt"
            if not ver_file.is_file() or ver_file.read_text(encoding="utf-8-sig").strip() != pkg_tag:
                ver_file.write_text(pkg_tag, encoding="utf-8")
        except OSError:
            pass
        return pkg_tag

    root = Path(app_root) if app_root is not None else PROJECT_ROOT
    ver_file = root / "VERSION.txt"
    if ver_file.is_file():
        try:
            raw = ver_file.read_text(encoding="utf-8-sig").strip().lstrip("\ufeff")
            if raw and any(ch.isdigit() for ch in raw):
                return raw if raw.startswith("v") else f"v{raw}"
        except OSError:
            pass
    return pkg_tag


def fetch_latest_github_release(repo: str = DEFAULT_GITHUB_REPO, timeout: float = 10.0) -> dict[str, Any]:
    """Query GitHub Releases `/latest` API and pick the Windows portable `.zip` asset."""
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    req = Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "PetitPlanetAssistant-Updater/1.0",
        },
    )
    with urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8"))

    tag_name = str(payload.get("tag_name", "")).strip()
    assets = payload.get("assets") or []
    zip_asset: dict[str, Any] | None = None
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        aname = str(asset.get("name", ""))
        if aname.lower().endswith(".zip"):
            zip_asset = asset
            break

    return {
        "tag_name": tag_name,
        "name": str(payload.get("name", tag_name)),
        "body": str(payload.get("body", "")),
        "html_url": str(payload.get("html_url", f"https://github.com/{repo}/releases")),
        "published_at": str(payload.get("published_at", "")),
        "asset_name": str(zip_asset.get("name", "")) if zip_asset else "",
        "download_url": str(zip_asset.get("browser_download_url", "")) if zip_asset else "",
        "asset_size": int(zip_asset.get("size", 0)) if zip_asset else 0,
    }


def _find_extracted_payload_root(extract_dir: Path) -> Path:
    """Locate the directory inside an extracted ZIP containing `PetitPlanetAssistant.exe` (or top content)."""
    if (extract_dir / "PetitPlanetAssistant.exe").is_file():
        return extract_dir
    children = [p for p in extract_dir.iterdir() if p.name != "__MACOSX"]
    if len(children) == 1 and children[0].is_dir():
        nested = children[0]
        if (nested / "PetitPlanetAssistant.exe").is_file():
            return nested
        return nested
    for candidate in extract_dir.rglob("PetitPlanetAssistant.exe"):
        if candidate.is_file():
            return candidate.parent
    return extract_dir


def build_windows_updater_ps1(
    stage_payload_dir: Path,
    target_app_dir: Path,
    stage_root_dir: Path,
    old_pid: int,
    relaunch_exe: Path,
    *,
    target_version: str = "",
    skip_relaunch: bool = False,
) -> str:
    """Generate a Unicode-safe, atomic PowerShell 5.1 updater script with rollback & logging.

    Uses O(1) atomic directory/file rename on the same NTFS volume for `_internal` & the main EXE
    (completing in ~0.05s instead of copying 3,000+ DLLs one by one for 30s+), verifies exclusive
    unlock + new EXE byte size, preserves user `data/`, `logs/`, `config/user_config.json`, routes,
    and custom `templates/*.png`, writes full diagnostics to `logs/updater.log`, and relaunches!
    """

    def _ps_quote(p: Path | str) -> str:
        return str(p).replace("'", "''")

    skip_flag = "$true" if skip_relaunch else "$false"
    return (
        "$ErrorActionPreference = 'Continue'\n"
        f"$oldPid = {int(old_pid)}\n"
        f"$src = '{_ps_quote(stage_payload_dir)}'\n"
        f"$dst = '{_ps_quote(target_app_dir)}'\n"
        f"$stageRoot = '{_ps_quote(stage_root_dir)}'\n"
        f"$exe = '{_ps_quote(relaunch_exe)}'\n"
        f"$targetVer = '{_ps_quote(target_version)}'\n"
        f"$skipRelaunch = {skip_flag}\n"
        "\n"
        "$logDir = Join-Path $dst 'logs'\n"
        "if (-not (Test-Path -LiteralPath $logDir)) { New-Item -ItemType Directory -Force -Path $logDir | Out-Null }\n"
        "$logFile = Join-Path $logDir 'updater.log'\n"
        "function Write-UpdLog([string]$msg) {\n"
        "  try {\n"
        "    $ts = Get-Date -Format 'yyyy-MM-dd HH:mm:ss.fff'\n"
        "    Add-Content -LiteralPath $logFile -Value \"[$ts] $msg\" -Encoding UTF8\n"
        "  } catch {}\n"
        "}\n"
        "\n"
        "Write-UpdLog \"=== START UPDATE -> $targetVer (oldPid=$oldPid) ===\"\n"
        "Write-UpdLog \"src=$src | dst=$dst | exe=$exe\"\n"
        "\n"
        "# 1. Wait cleanly for old assistant process (and any process running from $dst) to exit\n"
        "Start-Sleep -Milliseconds 600\n"
        "if ($oldPid -gt 0) {\n"
        "  for ($i = 0; $i -lt 20; $i++) {\n"
        "    $p = Get-Process -Id $oldPid -ErrorAction SilentlyContinue\n"
        "    if (-not $p) { break }\n"
        "    if ($i -ge 3) { Stop-Process -Id $oldPid -Force -ErrorAction SilentlyContinue }\n"
        "    Start-Sleep -Milliseconds 350\n"
        "  }\n"
        "}\n"
        "$dstPrefix = $dst.TrimEnd('\\', '/').ToLowerInvariant() + '\\'\n"
        "try {\n"
        "  Get-Process -ErrorAction SilentlyContinue | Where-Object {\n"
        "    $_.Id -ne $PID -and ($_.ProcessName -eq 'PetitPlanetAssistant' -or ($_.Path -and $_.Path.ToLowerInvariant().StartsWith($dstPrefix)))\n"
        "  } | ForEach-Object {\n"
        "    Write-UpdLog \"Stopping lingering process: $($_.ProcessName) (PID=$($_.Id))\"\n"
        "    Stop-Process -Id $_.Id -Force -ErrorAction SilentlyContinue\n"
        "  }\n"
        "} catch {}\n"
        "Start-Sleep -Milliseconds 400\n"
        "\n"
        "function Copy-WithRetry([string]$fromFile, [string]$toFile) {\n"
        "  $parent = Split-Path -Parent $toFile\n"
        "  if ($parent -and -not (Test-Path -LiteralPath $parent)) {\n"
        "    New-Item -ItemType Directory -Force -Path $parent | Out-Null\n"
        "  }\n"
        "  for ($r = 0; $r -lt 12; $r++) {\n"
        "    try {\n"
        "      if (Test-Path -LiteralPath $toFile) {\n"
        "        try { (Get-Item -LiteralPath $toFile -Force).Attributes = 'Normal' } catch {}\n"
        "      }\n"
        "      Copy-Item -LiteralPath $fromFile -Destination $toFile -Force -ErrorAction Stop\n"
        "      return $true\n"
        "    } catch {\n"
        "      Start-Sleep -Milliseconds 450\n"
        "    }\n"
        "  }\n"
        "  Write-UpdLog \"ERROR: Copy-WithRetry failed: $fromFile -> $toFile\"\n"
        "  return $false\n"
        "}\n"
        "\n"
        "function Move-WithRetry([string]$fromPath, [string]$toPath) {\n"
        "  for ($r = 0; $r -lt 18; $r++) {\n"
        "    try {\n"
        "      Move-Item -LiteralPath $fromPath -Destination $toPath -Force -ErrorAction Stop\n"
        "      return $true\n"
        "    } catch {\n"
        "      Start-Sleep -Milliseconds 500\n"
        "    }\n"
        "  }\n"
        "  return $false\n"
        "}\n"
        "\n"
        "$updateOk = $true\n"
        "$srcExe = Join-Path $src 'PetitPlanetAssistant.exe'\n"
        "$expectedExeSize = if (Test-Path -LiteralPath $srcExe) { (Get-Item -LiteralPath $srcExe).Length } else { 0 }\n"
        "\n"
        "# 2. Atomic O(1) swap of `_internal` directory (fast ~10ms on same volume, zero stale DLLs!)\n"
        "$srcInternal = Join-Path $src '_internal'\n"
        "$dstInternal = Join-Path $dst '_internal'\n"
        "$oldInternal = Join-Path $dst \"_internal._old_$PID\"\n"
        "if (Test-Path -LiteralPath $srcInternal) {\n"
        "  $backedUpInternal = $false\n"
        "  if (Test-Path -LiteralPath $dstInternal) {\n"
        "    $backedUpInternal = Move-WithRetry $dstInternal $oldInternal\n"
        "    Write-UpdLog \"Backup _internal -> $oldInternal : $backedUpInternal\"\n"
        "  }\n"
        "  if ($backedUpInternal -or -not (Test-Path -LiteralPath $dstInternal)) {\n"
        "    $movedInternal = Move-WithRetry $srcInternal $dstInternal\n"
        "    if (-not $movedInternal) {\n"
        "      Write-UpdLog 'Move-Item _internal failed (cross-volume?), falling back to robocopy /MIR'\n"
        "      & robocopy $srcInternal $dstInternal /MIR /R:6 /W:1 /NFL /NDL /NJH /NJS /NP | Out-Null\n"
        "      $movedInternal = ($LASTEXITCODE -lt 8) -and (Test-Path -LiteralPath $dstInternal)\n"
        "    }\n"
        "    Write-UpdLog \"Install new _internal: $movedInternal\"\n"
        "    if ($movedInternal) {\n"
        "      if (Test-Path -LiteralPath $oldInternal) {\n"
        "        Remove-Item -LiteralPath $oldInternal -Recurse -Force -ErrorAction SilentlyContinue\n"
        "      }\n"
        "    } else {\n"
        "      $updateOk = $false\n"
        "      if ($backedUpInternal -and (Test-Path -LiteralPath $oldInternal)) {\n"
        "        Move-WithRetry $oldInternal $dstInternal | Out-Null\n"
        "        Write-UpdLog 'Rolled back _internal._old -> _internal'\n"
        "      }\n"
        "    }\n"
        "  } else {\n"
        "    Write-UpdLog 'Fallback robocopy _internal in-place'\n"
        "    & robocopy $srcInternal $dstInternal /E /R:6 /W:1 /NFL /NDL /NJH /NJS /NP | Out-Null\n"
        "    if ($LASTEXITCODE -ge 8) { $updateOk = $false }\n"
        "  }\n"
        "}\n"
        "\n"
        "# 3. Atomic swap of main executable `PetitPlanetAssistant.exe` with size verification\n"
        "if ($updateOk -and (Test-Path -LiteralPath $srcExe)) {\n"
        "  $oldExe = \"${exe}._old_${PID}\"\n"
        "  $backedUpExe = $false\n"
        "  if (Test-Path -LiteralPath $exe) {\n"
        "    $backedUpExe = Move-WithRetry $exe $oldExe\n"
        "    Write-UpdLog \"Backup exe -> $oldExe : $backedUpExe\"\n"
        "  }\n"
        "  $movedExe = Move-WithRetry $srcExe $exe\n"
        "  if (-not $movedExe) {\n"
        "    $movedExe = Copy-WithRetry $srcExe $exe\n"
        "  }\n"
        "  $actualSize = if (Test-Path -LiteralPath $exe) { (Get-Item -LiteralPath $exe).Length } else { -1 }\n"
        "  Write-UpdLog \"Install new exe: moved=$movedExe expectedSize=$expectedExeSize actualSize=$actualSize\"\n"
        "  if ($movedExe -and $actualSize -eq $expectedExeSize) {\n"
        "    if (Test-Path -LiteralPath $oldExe) { Remove-Item -LiteralPath $oldExe -Force -ErrorAction SilentlyContinue }\n"
        "  } else {\n"
        "    $updateOk = $false\n"
        "    if ($backedUpExe -and (Test-Path -LiteralPath $oldExe)) {\n"
        "      Move-WithRetry $oldExe $exe | Out-Null\n"
        "      Write-UpdLog 'Rolled back exe._old -> exe'\n"
        "    }\n"
        "  }\n"
        "}\n"
        "\n"
        "# 4. Copy remaining top-level files & new builtin templates while preserving user data/config/custom templates\n"
        "# Uses .NET [System.IO.Directory]::GetFiles (avoids Windows PowerShell 5.1 Get-ChildItem -LiteralPath -Recurse bug!)\n"
        "if ($updateOk -and (Test-Path -LiteralPath $src)) {\n"
        "  $srcNorm = [System.IO.Path]::GetFullPath($src).TrimEnd('\\', '/')\n"
        "  $allFiles = [System.IO.Directory]::GetFiles($srcNorm, '*', [System.IO.SearchOption]::AllDirectories)\n"
        "  foreach ($fullFile in $allFiles) {\n"
        "    $rel = $fullFile.Substring($srcNorm.Length).TrimStart('\\', '/')\n"
        "    $relLow = $rel.ToLowerInvariant().Replace('/', '\\')\n"
        "    if ($relLow.StartsWith('_internal\\') -or $relLow -eq 'petitplanetassistant.exe') { continue }\n"
        "    if ($relLow.StartsWith('data\\') -or $relLow.StartsWith('logs\\')) { continue }\n"
        "    if ($relLow -eq 'config\\user_config.json' -or $relLow -eq 'config\\beach_route.json' -or $relLow.StartsWith('config\\routes\\')) { continue }\n"
        "    $destPath = Join-Path $dst $rel\n"
        "    # Preserve user-cropped templates while still seeding any brand-new builtin templates\n"
        "    if ($relLow.StartsWith('templates\\') -and (Test-Path -LiteralPath $destPath)) { continue }\n"
        "    if (-not (Copy-WithRetry $fullFile $destPath)) { $updateOk = $false }\n"
        "  }\n"
        "}\n"
        "\n"
        "# 5. Force-stamp VERSION.txt (UTF-8 without BOM) once update succeeds\n"
        "if ($updateOk -and $targetVer) {\n"
        "  try {\n"
        "    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)\n"
        "    [System.IO.File]::WriteAllText((Join-Path $dst 'VERSION.txt'), $targetVer, $utf8NoBom)\n"
        "    Write-UpdLog \"Stamped VERSION.txt = $targetVer\"\n"
        "  } catch {\n"
        "    Write-UpdLog \"WARN: Failed to stamp VERSION.txt: $_\"\n"
        "  }\n"
        "}\n"
        "\n"
        "# 6. Clean staging folder, stale backup artifacts, and relaunch the newly updated application!\n"
        "if (Test-Path -LiteralPath $stageRoot) {\n"
        "  Remove-Item -LiteralPath $stageRoot -Recurse -Force -ErrorAction SilentlyContinue\n"
        "}\n"
        "Get-ChildItem -LiteralPath $dst -Filter '_internal._old*' -Directory -ErrorAction SilentlyContinue | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue\n"
        "Get-ChildItem -LiteralPath $dst -Filter 'PetitPlanetAssistant.exe._old*' -File -ErrorAction SilentlyContinue | Remove-Item -Force -ErrorAction SilentlyContinue\n"
        "if ($updateOk) {\n"
        "  Write-UpdLog 'UPDATE_SUCCESS'\n"
        "} else {\n"
        "  Write-UpdLog 'UPDATE_FAILED'\n"
        "}\n"
        "if (-not $skipRelaunch -and (Test-Path -LiteralPath $exe)) {\n"
        "  Start-Process -FilePath $exe -WorkingDirectory $dst\n"
        "  Write-UpdLog \"Relaunched $exe\"\n"
        "}\n"
        "Remove-Item -LiteralPath $MyInvocation.MyCommand.Path -Force -ErrorAction SilentlyContinue\n"
    )


class AppUpdater:
    """Coordinates checking, downloading, extracting, and applying GitHub Release updates."""

    def __init__(
        self,
        *,
        repo: str = DEFAULT_GITHUB_REPO,
        app_root: Path | None = None,
        on_request_shutdown: Callable[[], None] | None = None,
        is_frozen: bool | None = None,
    ) -> None:
        self.repo = repo
        self.app_root = Path(app_root) if app_root is not None else PROJECT_ROOT
        self._on_request_shutdown = on_request_shutdown
        self._is_frozen = IS_FROZEN if is_frozen is None else bool(is_frozen)
        self._lock = threading.Lock()
        self._worker: threading.Thread | None = None
        self._status: dict[str, Any] = {
            "state": "idle",  # idle|checking|available|up_to_date|downloading|extracting|applying|error
            "current_version": get_current_version(self.app_root),
            "latest_version": "",
            "update_available": False,
            "progress_pct": 0,
            "downloaded_mb": 0.0,
            "total_mb": 0.0,
            "asset_name": "",
            "download_url": "",
            "release_url": f"https://github.com/{self.repo}/releases",
            "release_notes": "",
            "message": "Sẵn sàng kiểm tra phiên bản mới từ GitHub.",
            "can_auto_overwrite": bool(IS_WINDOWS and self._is_frozen),
            "checked_at": 0.0,
        }

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._status)

    def check(self, *, force: bool = False) -> dict[str, Any]:
        """Check GitHub `/releases/latest` synchronously (fast HTTP JSON lookup)."""
        with self._lock:
            if self._status["state"] in ("downloading", "extracting", "applying"):
                return dict(self._status)
            if not force and self._status["checked_at"] and (time.time() - self._status["checked_at"]) < 45.0:
                return dict(self._status)
            self._status["state"] = "checking"
            self._status["current_version"] = get_current_version(self.app_root)
            self._status["message"] = "Đang kiểm tra phiên bản mới trên GitHub..."

        try:
            rel = fetch_latest_github_release(self.repo)
            cur = get_current_version(self.app_root)
            latest = rel["tag_name"] or cur
            has_update = bool(rel["download_url"]) and is_newer_version(latest, cur)
            with self._lock:
                self._status.update(
                    {
                        "state": "available" if has_update else "up_to_date",
                        "current_version": cur,
                        "latest_version": latest,
                        "update_available": has_update,
                        "asset_name": rel["asset_name"],
                        "download_url": rel["download_url"],
                        "total_mb": round(rel["asset_size"] / (1024 * 1024), 1) if rel["asset_size"] else 0.0,
                        "release_url": rel["html_url"],
                        "release_notes": rel["body"][:600],
                        "checked_at": time.time(),
                        "message": (
                            f"Đã có phiên bản mới {latest} (hiện tại {cur})!"
                            if has_update
                            else f"Bạn đang dùng phiên bản mới nhất ({cur})."
                        ),
                    }
                )
                return dict(self._status)
        except (URLError, TimeoutError, OSError, ValueError) as exc:
            with self._lock:
                self._status["state"] = "error"
                self._status["message"] = f"Không thể kết nối GitHub để kiểm tra cập nhật: {exc}"
                return dict(self._status)

    def start_update(self, *, force_reinstall: bool = False) -> dict[str, Any]:
        """Start background download + extract + overwrite + relaunch."""
        st = self.get_status()
        if st["state"] in ("downloading", "extracting", "applying"):
            return st
        if not st.get("download_url"):
            st = self.check(force=True)
        if not st.get("download_url"):
            with self._lock:
                self._status["state"] = "error"
                self._status["message"] = "Không tìm thấy file ZIP cài đặt trong bản Release mới nhất trên GitHub."
                return dict(self._status)
        if not force_reinstall and not st.get("update_available"):
            return st

        with self._lock:
            self._status["state"] = "downloading"
            self._status["progress_pct"] = 0
            self._status["downloaded_mb"] = 0.0
            self._status["message"] = f"Đang tải {self._status['asset_name']} ({self._status['latest_version']})..."
            download_url = str(self._status["download_url"])
            latest_ver = str(self._status["latest_version"])

        self._worker = threading.Thread(
            target=self._run_download_and_apply,
            args=(download_url, latest_ver),
            name="pp-auto-updater",
            daemon=True,
        )
        self._worker.start()
        return self.get_status()

    def _run_download_and_apply(self, download_url: str, latest_ver: str) -> None:
        # Use a short staging directory on the SAME drive (`_upd`) so O(1) atomic Move-Item swaps
        # `_internal` (3,000+ files) in ~10ms AND avoids Windows MAX_PATH (260-char) truncation!
        stage_root = self.app_root / "_upd"
        legacy_stage = self.app_root / "data" / "_update_stage"
        zip_path = stage_root / "update.zip"
        extract_dir = stage_root / "x"
        try:
            # Verify write permissions to app_root upfront (catches Program Files non-Admin installs early!)
            probe_file = self.app_root / f".pp_upd_write_test_{os.getpid()}"
            try:
                probe_file.write_text("ok", encoding="utf-8")
                probe_file.unlink(missing_ok=True)
            except OSError as perm_exc:
                raise PermissionError(
                    f"Không có quyền ghi vào thư mục ứng dụng ({self.app_root}). "
                    "Hãy chạy PetitPlanetAssistant.exe bằng quyền Administrator (Run as administrator) để tự cập nhật."
                ) from perm_exc

            for old_dir in (stage_root, legacy_stage):
                if old_dir.exists():
                    shutil.rmtree(old_dir, ignore_errors=True)
            stage_root.mkdir(parents=True, exist_ok=True)

            # 1. Stream download with live percentage updates
            req = Request(download_url, headers={"User-Agent": "PetitPlanetAssistant-Updater/1.0"})
            with urlopen(req, timeout=45.0) as resp, zip_path.open("wb") as out:
                total = int(resp.headers.get("Content-Length") or 0)
                downloaded = 0
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    out.write(chunk)
                    downloaded += len(chunk)
                    pct = int(min(99, round((downloaded / total) * 100))) if total > 0 else 0
                    with self._lock:
                        self._status["progress_pct"] = pct
                        self._status["downloaded_mb"] = round(downloaded / (1024 * 1024), 1)
                        if total > 0:
                            self._status["total_mb"] = round(total / (1024 * 1024), 1)
                        self._status["message"] = (
                            f"Đang tải {latest_ver}: {self._status['downloaded_mb']}/{self._status['total_mb']} MB ({pct}%)"
                            if total > 0
                            else f"Đang tải {latest_ver}: {self._status['downloaded_mb']} MB..."
                        )

            # 2. Extract and validate ZIP safely (guard against ZipSlip path traversal)
            with self._lock:
                self._status["state"] = "extracting"
                self._status["progress_pct"] = 100
                self._status["message"] = "Đang giải nén gói cập nhật..."

            extract_dir.mkdir(parents=True, exist_ok=True)
            extract_resolved = extract_dir.resolve()
            with zipfile.ZipFile(zip_path, "r") as zf:
                for member in zf.infolist():
                    dest = (extract_dir / member.filename).resolve()
                    if not str(dest).startswith(str(extract_resolved)):
                        raise ValueError(f"Unsafe ZIP entry detected: {member.filename}")
                zf.extractall(extract_dir)

            payload_root = _find_extracted_payload_root(extract_dir)
            exe_in_pkg = payload_root / "PetitPlanetAssistant.exe"
            if not exe_in_pkg.is_file():
                raise RuntimeError("Gói ZIP tải về không chứa PetitPlanetAssistant.exe hợp lệ.")

            # Stamp VERSION.txt inside extracted payload in case older release ZIP lacked it
            ver_txt = payload_root / "VERSION.txt"
            if latest_ver:
                ver_txt.write_text(latest_ver, encoding="utf-8")

            # 3. Apply atomic overwrite via detached PowerShell script on Windows Frozen EXE
            if IS_WINDOWS and self._is_frozen:
                with self._lock:
                    self._status["state"] = "applying"
                    self._status["message"] = (
                        f"Đang ghi đè phiên bản {latest_ver} và tự khởi động lại ứng dụng (giữ nguyên cài đặt & ảnh mẫu)..."
                    )
                ps1_path = Path(tempfile.gettempdir()) / f"pp_apply_update_{os.getpid()}.ps1"
                script = build_windows_updater_ps1(
                    stage_payload_dir=payload_root,
                    target_app_dir=self.app_root,
                    stage_root_dir=stage_root,
                    old_pid=os.getpid(),
                    relaunch_exe=self.app_root / "PetitPlanetAssistant.exe",
                    target_version=latest_ver,
                )
                # Write UTF-8 with BOM so Windows PowerShell 5.1 reads Vietnamese paths flawlessly!
                ps1_path.write_text(script, encoding="utf-8-sig")

                ps_exe = _resolve_powershell_exe()
                # CRITICAL on Windows: NEVER combine CREATE_NO_WINDOW with DETACHED_PROCESS (WinError 87!),
                # and set cwd=tempdir + close_fds=True so PowerShell holds ZERO handle on `self.app_root`!
                subprocess.Popen(
                    [
                        ps_exe,
                        "-NoProfile",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-WindowStyle",
                        "Hidden",
                        "-File",
                        str(ps1_path),
                    ],
                    cwd=tempfile.gettempdir(),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    close_fds=True,
                    creationflags=CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP,
                )
                time.sleep(0.75)
                if self._on_request_shutdown is not None:
                    self._on_request_shutdown()
            else:
                with self._lock:
                    self._status["state"] = "up_to_date"
                    self._status["message"] = (
                        f"Đã tải & giải nén sẵn {latest_ver} tại {payload_root} (chế độ mã nguồn không tự ghi đè EXE)."
                    )
        except Exception as exc:
            with self._lock:
                self._status["state"] = "error"
                self._status["message"] = f"Cập nhật thất bại: {exc}"
