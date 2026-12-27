"""CLI entry point for Petit Planet Assistant."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
import threading

from .calibrate.tool import RECOMMENDED_TEMPLATES, run_interactive_cli_calibrator
from .companion.db import CompanionDB
from .config import IS_FROZEN, PROJECT_ROOT, SEED_DATA_PATH, ConfigManager, seed_builtin_templates
from .core.desktop_app import APP_PROFILE_DIRNAME, DesktopAppLauncher, focus_existing_app_window
from .core.feedback import HudOverlay
from .core.tray_icon import SystemTrayIcon
from .core.window_win import IS_WINDOWS, WindowManager, enable_dpi_awareness, is_user_admin, relaunch_as_admin
from .tasks.runner import TaskOrchestrator
from .web.server import AssistantWebApp


def cmd_doctor(cfg_mgr: ConfigManager) -> int:
    print("=== Petit Planet Assistant — Kiểm tra môi trường (Doctor) ===")
    print(f"Python       : {sys.version.split()[0]}")
    print(f"OS Platform  : {sys.platform} ({'Windows PC' if IS_WINDOWS else 'Non-Windows / Preview Mode'})")

    for pkg_name, import_name in [
        ("OpenCV", "cv2"),
        ("NumPy", "numpy"),
        ("MSS Capture", "mss"),
        ("Pillow", "PIL"),
        ("RapidOCR (Optional)", "rapidocr_onnxruntime"),
    ]:
        try:
            __import__(import_name)
            status = "OK"
        except ImportError:
            status = "CHƯA CÀI"
        print(f"{pkg_name:<21}: {status}")

    templates_dir = cfg_mgr.resolve_path("templates_dir")
    installed = sorted(p.name for p in templates_dir.glob("*.png")) if templates_dir.exists() else []
    rec_names = [t["file"] for t in RECOMMENDED_TEMPLATES]
    print(f"Templates    : {len(installed)}/{len(rec_names)} ({templates_dir})")
    missing = [n for n in rec_names if n not in installed]
    if missing:
        print("  Chưa cắt   :", ", ".join(missing))

    if IS_WINDOWS:
        win_cfg = cfg_mgr.data.get("window", {})
        wm = WindowManager(
            win_cfg.get("title_keywords", ["Petit Planet", "PetitPlanet", "星布谷地"]),
            exclude_keywords=win_cfg.get("exclude_title_keywords"),
        )
        win = wm.find_game_window()
        if win:
            print(f"Cửa sổ game  : TÌM THẤY '{win.title}' ({win.client_rect.width}x{win.client_rect.height})")
        else:
            print("Cửa sổ game  : Chưa thấy (hãy mở Petit Planet trên Windows).")
    else:
        print("Cửa sổ game  : Đang chạy ngoài Windows — tự động dùng Mock/Preview mode.")
    return 0


def _configure_hidden_streams(cfg_mgr: ConfigManager) -> None:
    """Redirect stdout/stderr to logs/assistant.log when launched via pythonw.exe (no console)."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    logs_dir = cfg_mgr.resolve_path("logs_dir")
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_file = (logs_dir / "assistant.log").open("a", encoding="utf-8", buffering=1)
    if sys.stdout is None:
        sys.stdout = log_file
    if sys.stderr is None:
        sys.stderr = log_file


def cmd_serve(
    cfg_mgr: ConfigManager,
    host: str,
    port: int,
    open_browser: bool,
    force_mock: bool,
    prefer_browser_tab: bool = False,
) -> int:
    _configure_hidden_streams(cfg_mgr)
    # Ensure writable runtime folders exist next to the EXE / project root and seed pre-bundled templates
    for rel_key in ("templates_dir", "logs_dir"):
        cfg_mgr.resolve_path(rel_key).mkdir(parents=True, exist_ok=True)
    seed_builtin_templates(cfg_mgr.resolve_path("templates_dir"), overwrite=False)
    db_path = cfg_mgr.resolve_path("db_path")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    logs_dir = cfg_mgr.resolve_path("logs_dir")
    app_profile_dir = db_path.parent / APP_PROFILE_DIRNAME
    seed_path = SEED_DATA_PATH
    db = CompanionDB(db_path=db_path, seed_path=seed_path)
    orchestrator = TaskOrchestrator(cfg_mgr, companion_db=db, use_mock=True if force_mock else None)

    fb_cfg = cfg_mgr.data.get("feedback", {})
    hud = HudOverlay(
        state_provider=orchestrator.get_hud_state,
        enabled=bool(fb_cfg.get("hud_enabled", False)),
        corner=str(fb_cfg.get("hud_corner", "top-center")),
    )

    url = f"http://{host}:{port}"
    server_holder: dict[str, object] = {}
    shutdown_requested = threading.Event()
    shutdown_lock = threading.Lock()
    desktop_app_holder: dict[str, DesktopAppLauncher] = {}
    tray_holder: dict[str, SystemTrayIcon] = {}
    tray_balloon_shown = threading.Event()

    def _hide_to_tray(*, show_tip: bool = True) -> None:
        launcher = desktop_app_holder.get("launcher")
        if launcher is not None:
            launcher.hide_to_tray()
        tray_obj = tray_holder.get("tray")
        if show_tip and tray_obj is not None and tray_obj.is_active and not tray_balloon_shown.is_set():
            tray_balloon_shown.set()
            tray_obj.show_balloon(
                "Petit Planet Assistant",
                "Đã ẩn xuống khay hệ thống. Nhấp chuột phải biểu tượng -> Open để mở lại bảng hệ thống.",
            )

    def _open_from_tray() -> None:
        launcher = desktop_app_holder.get("launcher")
        if launcher is not None:
            launcher.show_from_tray()

    def _cleanup_all() -> None:
        try:
            if orchestrator.route_recorder.is_recording:
                orchestrator.route_recorder.stop()
        except Exception:
            pass
        try:
            orchestrator.stop_hotkey_listener()
        except Exception:
            pass
        try:
            orchestrator.stop_task(emergency=True)
        except Exception:
            pass
        try:
            orchestrator.input_ctrl.release_all()
        except Exception:
            pass
        try:
            hud.stop()
            HudOverlay._close_stale_huds()
        except Exception:
            pass
        try:
            tray_obj = tray_holder.get("tray")
            if tray_obj is not None:
                tray_obj.stop()
        except Exception:
            pass
        try:
            orchestrator.capture.close()
        except Exception:
            pass
        try:
            launcher = desktop_app_holder.get("launcher")
            if launcher is not None:
                launcher.close_all()
        except Exception:
            pass
        try:
            pid_file = logs_dir / "assistant.pid"
            if pid_file.exists():
                pid_file.unlink()
        except Exception:
            pass

    def _request_shutdown() -> None:
        with shutdown_lock:
            if shutdown_requested.is_set():
                return
            shutdown_requested.set()
        # Hard watchdog guarantees process + HUD + desktop window exit even if any thread/driver stalls
        watchdog = threading.Timer(3.0, lambda: os._exit(0))
        watchdog.daemon = True
        watchdog.start()
        _cleanup_all()
        srv = server_holder.get("server")
        if srv is not None:
            try:
                srv.shutdown()  # type: ignore[attr-defined]
                srv.server_close()  # type: ignore[attr-defined]
            except Exception:
                pass
        try:
            if sys.stdout:
                sys.stdout.flush()
            if sys.stderr:
                sys.stderr.flush()
        except Exception:
            pass
        os._exit(0)

    def _on_app_window_closed() -> None:
        tray_obj = tray_holder.get("tray")
        hide_on_close = bool(cfg_mgr.data.get("feedback", {}).get("hide_to_tray_on_close", True))
        if hide_on_close and tray_obj is not None and tray_obj.is_active:
            _hide_to_tray(show_tip=True)
            return
        _request_shutdown()

    tray = SystemTrayIcon(
        on_open=_open_from_tray,
        on_hide=lambda: _hide_to_tray(show_tip=False),
        on_stop_bot=lambda: orchestrator.stop_task(emergency=True),
        on_exit=_request_shutdown,
    )
    tray_holder["tray"] = tray

    desktop_app = DesktopAppLauncher(
        url=url,
        profile_dir=app_profile_dir,
        logs_dir=logs_dir,
        on_window_closed=_on_app_window_closed,
        prefer_browser_tab=prefer_browser_tab,
    )
    desktop_app_holder["launcher"] = desktop_app

    web_app = AssistantWebApp(
        cfg_mgr,
        db,
        orchestrator,
        on_shutdown=_request_shutdown,
        on_hide_to_tray=lambda: _hide_to_tray(show_tip=True),
        hud=hud,
    )
    try:
        server = web_app.build_server(host=host, port=port)
    except OSError:
        # Already running on this port — bring the existing desktop app window to front (or open one)
        print(f"Petit Planet Assistant đã chạy sẵn tại {url}. Đang mở cửa sổ ứng dụng...")
        if open_browser:
            if not focus_existing_app_window():
                DesktopAppLauncher(
                    url=url,
                    profile_dir=app_profile_dir,
                    logs_dir=logs_dir,
                    on_window_closed=None,
                    prefer_browser_tab=prefer_browser_tab,
                ).launch()
        return 0
    server_holder["server"] = server

    try:
        logs_dir.mkdir(parents=True, exist_ok=True)
        (logs_dir / "assistant.pid").write_text(str(os.getpid()), encoding="utf-8")
    except Exception:
        pass

    print("============================================================")
    print(f"  Petit Planet Assistant đang chạy tại: {url}")
    print(f"  Chế độ Dry-Run : {'BẬT (an toàn)' if orchestrator.input_ctrl.dry_run else 'TẮT (Live)'}")
    print(f"  Chế độ Backend : {'Mock / Preview' if orchestrator.is_mock_mode else 'Windows Live'}")
    print("  Nhấn F12 (hoặc nút Đỏ trên ứng dụng) để dừng khẩn cấp.")
    print("  Đóng cửa sổ app (X) hoặc bấm '⏻ Tắt hẳn' để End Task toàn bộ.")
    print("============================================================")

    if open_browser:
        threading.Timer(0.4, desktop_app.launch).start()

    orchestrator.start_hotkey_listener()
    hud.start()
    tray.start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nĐang dừng trợ lý an toàn...")
    finally:
        if not shutdown_requested.is_set():
            _cleanup_all()
            try:
                server.server_close()
            except Exception:
                pass
    return 0


def main(argv: list[str] | None = None) -> int:
    if IS_WINDOWS:
        enable_dpi_awareness()
    parser = argparse.ArgumentParser(description="Petit Planet Assistant (CV Automation & Cozy Companion)")
    sub = parser.add_subparsers(dest="command")

    p_serve = sub.add_parser("serve", help="Khởi chạy ứng dụng & động cơ tự động hóa")
    p_serve.add_argument("--host", default=None, help="Host lắng nghe (mặc định 127.0.0.1)")
    p_serve.add_argument("--port", type=int, default=None, help="Cổng lắng nghe (mặc định 8765)")
    p_serve.add_argument("--open", action="store_true", help="Tự mở cửa sổ Desktop App sau khi khởi chạy")
    p_serve.add_argument("--browser", action="store_true", help="Mở bằng tab trình duyệt thay vì cửa sổ Desktop App riêng")
    p_serve.add_argument("--mock", action="store_true", help="Ép chạy chế độ Mock/Preview không cần cửa sổ game")
    p_serve.add_argument("--no-elevate", action="store_true", help="Không tự xin quyền Administrator khi khởi động")

    sub.add_parser("calibrate", help="Mở công cụ chụp & cắt template ROI từ cửa sổ game Windows")
    sub.add_parser("doctor", help="Kiểm tra thư viện, cửa sổ game và bộ ảnh template")

    args = parser.parse_args(argv)
    cmd = args.command or "serve"
    force_mock = bool(getattr(args, "mock", False))
    no_elevate = bool(getattr(args, "no_elevate", False))
    # Auto-elevate to Run as Administrator on Windows so SendInput is never blocked by UAC/UIPI
    if (
        IS_WINDOWS
        and cmd == "serve"
        and not force_mock
        and not no_elevate
        and not is_user_admin()
        and "unittest" not in sys.modules
    ):
        if relaunch_as_admin(argv):
            return 0

    cfg_mgr = ConfigManager()

    if cmd == "doctor":
        return cmd_doctor(cfg_mgr)
    if cmd == "calibrate":
        run_interactive_cli_calibrator(cfg_mgr)
        return 0

    host = getattr(args, "host", None) or cfg_mgr.data["app"].get("host", "127.0.0.1")
    port = getattr(args, "port", None) or int(cfg_mgr.data["app"].get("port", 8765))
    # Auto-open standalone Desktop App window when double-clicking the frozen Windows .exe with no CLI flags
    default_open = IS_FROZEN and args.command is None
    open_browser = bool(getattr(args, "open", False)) or default_open
    prefer_browser_tab = bool(getattr(args, "browser", False))
    return cmd_serve(
        cfg_mgr,
        host=host,
        port=port,
        open_browser=open_browser,
        force_mock=force_mock,
        prefer_browser_tab=prefer_browser_tab,
    )


if __name__ == "__main__":
    raise SystemExit(main())
