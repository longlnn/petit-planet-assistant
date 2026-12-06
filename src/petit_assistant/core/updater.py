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
DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200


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
    """Read stamped `VERSION.txt` next to the EXE (if present), falling back to package `__version__`."""
    root = Path(app_root) if app_root is not None else PROJECT_ROOT
    ver_file = root / "VERSION.txt"
    if ver_file.is_file():
        try:
            raw = ver_file.read_text(encoding="utf-8").strip()
            if raw and any(ch.isdigit() for ch in raw):
                return raw if raw.startswith("v") else f"v{raw}"
        except OSError:
            pass
    v = str(PKG_VERSION or "1.0.0").strip()
    return v if v.startswith("v") else f"v{v}"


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
    return extract_dir


def build_windows_updater_ps1(
    stage_payload_dir: Path,
    target_app_dir: Path,
    stage_root_dir: Path,
    old_pid: int,
    relaunch_exe: Path,
) -> str:
    """Generate a Unicode-safe PowerShell script that waits for exit, overwrites app files, and relaunches."""

    def _ps_quote(p: Path) -> str:
        return str(p).replace("'", "''")

    return (
        "$ErrorActionPreference = 'Continue'\n"
        f"$oldPid = {int(old_pid)}\n"
        f"$src = '{_ps_quote(stage_payload_dir)}'\n"
        f"$dst = '{_ps_quote(target_app_dir)}'\n"
        f"$stageRoot = '{_ps_quote(stage_root_dir)}'\n"
        f"$exe = '{_ps_quote(relaunch_exe)}'\n"
        "\n"
        "# 1. Wait cleanly for old assistant process to exit (force-kill after 2s so DLL locks clear)\n"
        "Start-Sleep -Milliseconds 900\n"
        "for ($i = 0; $i -lt 12; $i++) {\n"
        "  $p = Get-Process -Id $oldPid -ErrorAction SilentlyContinue\n"
        "  if (-not $p) { break }\n"
        "  if ($i -ge 3) { Stop-Process -Id $oldPid -Force -ErrorAction SilentlyContinue }\n"
        "  Start-Sleep -Milliseconds 400\n"
        "}\n"
        "Get-Process -Name 'PetitPlanetAssistant' -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue\n"
        "Start-Sleep -Milliseconds 500\n"
        "\n"
        "# 2. Overwrite application binaries & _internal safely while preserving user data/config/custom templates\n"
        "function Copy-WithRetry([string]$fromFile, [string]$toFile) {\n"
        "  $parent = Split-Path -Parent $toFile\n"
        "  if ($parent -and -not (Test-Path -LiteralPath $parent)) {\n"
        "    New-Item -ItemType Directory -Force -Path $parent | Out-Null\n"
        "  }\n"
        "  for ($r = 0; $r -lt 6; $r++) {\n"
        "    try {\n"
        "      Copy-Item -LiteralPath $fromFile -Destination $toFile -Force -ErrorAction Stop\n"
        "      return\n"
        "    } catch {\n"
        "      Start-Sleep -Milliseconds 450\n"
        "    }\n"
        "  }\n"
        "}\n"
        "\n"
        "$srcNorm = $src.TrimEnd('\\', '/')\n"
        "Get-ChildItem -LiteralPath $src -Recurse -File | ForEach-Object {\n"
        "  $rel = $_.FullName.Substring($srcNorm.Length).TrimStart('\\', '/')\n"
        "  $relLow = $rel.ToLowerInvariant().Replace('/', '\\')\n"
        "  if ($relLow.StartsWith('data\\') -or $relLow.StartsWith('logs\\')) { return }\n"
        "  if ($relLow -eq 'config\\user_config.json' -or $relLow -eq 'config\\beach_route.json' -or $relLow.StartsWith('config\\routes\\')) { return }\n"
        "  $destPath = Join-Path $dst $rel\n"
        "  # Preserve user-cropped templates while still seeding any brand-new builtin templates\n"
        "  if ($relLow.StartsWith('templates\\') -and (Test-Path -LiteralPath $destPath)) { return }\n"
        "  Copy-WithRetry $_.FullName $destPath\n"
        "}\n"
        "\n"
        "# 3. Clean staging folder and relaunch the newly updated application!\n"
        "if (Test-Path -LiteralPath $stageRoot) {\n"
        "  Remove-Item -LiteralPath $stageRoot -Recurse -Force -ErrorAction SilentlyContinue\n"
        "}\n"
        "if (Test-Path -LiteralPath $exe) {\n"
        "  Start-Process -FilePath $exe -WorkingDirectory $dst\n"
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
        stage_root = self.app_root / "data" / "_update_stage"
        zip_path = stage_root / "update.zip"
        extract_dir = stage_root / "extracted"
        try:
            if stage_root.exists():
                shutil.rmtree(stage_root, ignore_errors=True)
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
            if not ver_txt.exists() and latest_ver:
                ver_txt.write_text(latest_ver, encoding="utf-8")

            # 3. Apply overwrite via detached PowerShell script on Windows Frozen EXE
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
                )
                # Write UTF-8 with BOM so Windows PowerShell 5.1 reads Vietnamese paths flawlessly!
                ps1_path.write_text(script, encoding="utf-8-sig")

                subprocess.Popen(
                    [
                        "powershell",
                        "-NoProfile",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-WindowStyle",
                        "Hidden",
                        "-File",
                        str(ps1_path),
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=CREATE_NO_WINDOW | DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP,
                )
                time.sleep(0.35)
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
