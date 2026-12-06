"""CLI entry point for Petit Planet Assistant."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
import threading
import time
import webbrowser

from .calibrate.tool import RECOMMENDED_TEMPLATES, run_interactive_cli_calibrator
from .companion.db import CompanionDB
from .config import IS_FROZEN, PROJECT_ROOT, SEED_DATA_PATH, ConfigManager, seed_builtin_templates
from .core.feedback import HudOverlay
from .core.window_win import IS_WINDOWS, WindowManager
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


def cmd_serve(cfg_mgr: ConfigManager, host: str, port: int, open_browser: bool, force_mock: bool) -> int:
    _configure_hidden_streams(cfg_mgr)
    # Ensure writable runtime folders exist next to the EXE / project root and seed pre-bundled templates
    for rel_key in ("templates_dir", "logs_dir"):
        cfg_mgr.resolve_path(rel_key).mkdir(parents=True, exist_ok=True)
    seed_builtin_templates(cfg_mgr.resolve_path("templates_dir"), overwrite=False)
    db_path = cfg_mgr.resolve_path("db_path")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    seed_path = SEED_DATA_PATH
    db = CompanionDB(db_path=db_path, seed_path=seed_path)
    orchestrator = TaskOrchestrator(cfg_mgr, companion_db=db, use_mock=True if force_mock else None)

    fb_cfg = cfg_mgr.data.get("feedback", {})
    hud = HudOverlay(
        state_provider=orchestrator.get_hud_state,
        enabled=bool(fb_cfg.get("hud_enabled", True)),
        corner=str(fb_cfg.get("hud_corner", "top-left")),
    )

    url = f"http://{host}:{port}"
    server_holder: dict[str, object] = {}
    shutdown_requested = threading.Event()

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
            orchestrator.stop_task()
        except Exception:
            pass
        try:
            hud.stop()
            HudOverlay._close_stale_huds()
        except Exception:
            pass
        try:
            orchestrator.capture.close()
        except Exception:
            pass
        try:
            pid_file = cfg_mgr.resolve_path("logs_dir") / "assistant.pid"
            if pid_file.exists():
                pid_file.unlink()
        except Exception:
            pass

    def _request_shutdown() -> None:
        shutdown_requested.set()
        # Hard watchdog guarantees process + HUD exit within 1.0s even if any thread/driver stalls
        threading.Timer(1.0, lambda: os._exit(0)).start()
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

    web_app = AssistantWebApp(cfg_mgr, db, orchestrator, on_shutdown=_request_shutdown, hud=hud)
    try:
        server = web_app.build_server(host=host, port=port)
    except OSError:
        # Already running on this port — just open the Dashboard in browser
        print(f"Petit Planet Assistant đã chạy sẵn tại {url}. Đang mở trình duyệt...")
        if open_browser:
            webbrowser.open(url)
        return 0
    server_holder["server"] = server

    try:
        logs_dir = cfg_mgr.resolve_path("logs_dir")
        logs_dir.mkdir(parents=True, exist_ok=True)
        (logs_dir / "assistant.pid").write_text(str(os.getpid()), encoding="utf-8")
    except Exception:
        pass

    print("============================================================")
    print(f"  Petit Planet Assistant đang chạy tại: {url}")
    print(f"  Chế độ Dry-Run : {'BẬT (an toàn)' if orchestrator.input_ctrl.dry_run else 'TẮT (Live)'}")
    print(f"  Chế độ Backend : {'Mock / Preview' if orchestrator.is_mock_mode else 'Windows Live'}")
    print("  Nhấn F12 (hoặc nút Đỏ trên Dashboard) để dừng khẩn cấp.")
    print("  Bấm nút 'Tắt trợ lý' trên Dashboard (hoặc Ctrl+C) để thoát.")
    print("============================================================")

    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()

    orchestrator.start_hotkey_listener()
    hud.start()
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
    parser = argparse.ArgumentParser(description="Petit Planet Assistant (CV Automation & Cozy Companion)")
    sub = parser.add_subparsers(dest="command")

    p_serve = sub.add_parser("serve", help="Khởi chạy Dashboard Web & động cơ tự động hóa")
    p_serve.add_argument("--host", default=None, help="Host lắng nghe (mặc định 127.0.0.1)")
    p_serve.add_argument("--port", type=int, default=None, help="Cổng lắng nghe (mặc định 8765)")
    p_serve.add_argument("--open", action="store_true", help="Tự mở trình duyệt sau khi khởi chạy")
    p_serve.add_argument("--mock", action="store_true", help="Ép chạy chế độ Mock/Preview không cần cửa sổ game")

    sub.add_parser("calibrate", help="Mở công cụ chụp & cắt template ROI từ cửa sổ game Windows")
    sub.add_parser("doctor", help="Kiểm tra thư viện, cửa sổ game và bộ ảnh template")

    args = parser.parse_args(argv)
    cfg_mgr = ConfigManager()

    cmd = args.command or "serve"
    if cmd == "doctor":
        return cmd_doctor(cfg_mgr)
    if cmd == "calibrate":
        run_interactive_cli_calibrator(cfg_mgr)
        return 0

    host = getattr(args, "host", None) or cfg_mgr.data["app"].get("host", "127.0.0.1")
    port = getattr(args, "port", None) or int(cfg_mgr.data["app"].get("port", 8765))
    # Auto-open browser when double-clicking the frozen Windows .exe with no CLI flags
    default_open = IS_FROZEN and args.command is None
    open_browser = bool(getattr(args, "open", False)) or default_open
    force_mock = bool(getattr(args, "mock", False))
    return cmd_serve(cfg_mgr, host=host, port=port, open_browser=open_browser, force_mock=force_mock)


if __name__ == "__main__":
    raise SystemExit(main())
