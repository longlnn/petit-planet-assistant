"""ROI & Template calibration helper for Petit Planet Windows client.

Allows cropping normalized bounding boxes from the live game window frame into `templates/*.png`
and updating `config/user_config.json` ROIs.
"""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any

from ..config import ConfigManager
from ..core.models import Frame

try:
    import cv2  # type: ignore
except ImportError:
    cv2 = None


RECOMMENDED_TEMPLATES = [
    {"file": "fishing_reel_icon.png", "roi": "fishing_reel_area", "desc": "Biểu tượng quay cần / giữ kéo khi đang câu cá"},
    {"file": "fishing_tap_icon.png", "roi": "fishing_reel_area", "desc": "Biểu tượng NHẤP CHUỘT LIÊN TỤC (cho loài cá cần click liên tục)"},
    {"file": "fishing_bite.png", "roi": "fishing_bite_icon", "desc": "Icon móc câu vàng / dấu (!) khi cá cắn câu (quét đa tỷ lệ 8 mức zoom)"},
    {"file": "fishing_tool_tab.png", "roi": "fishing_tool_tab_area", "desc": "Nút [Tab] dụng cụ góc dưới phải (tự biết phao đã quăng & cá lên bờ tức thì!)"},
    {"file": "fishing_tension_high.png", "roi": "fishing_tension_bar", "desc": "Cảnh báo căng dây câu (tùy chọn — giúp nhả dây ngay)"},
    {"file": "fishing_fish_tired.png", "roi": "fishing_reel_area", "desc": "Biểu tượng/trạng thái lúc cá mệt an toàn kéo (tùy chọn)"},
    {"file": "fishing_fail.png", "roi": "center_modal", "desc": "Thông báo câu hụt/tuột cá (tùy chọn — giúp quăng lại ngay)"},
    {"file": "fishing_catch_ok.png", "roi": "center_modal", "desc": "Nút xác nhận sau khi câu được cá"},
    {"file": "interact_prompt.png", "roi": "interact_prompt", "desc": "Nút tương tác [F] / biểu tượng nhặt đồ (Bãi biển & Thám hiểm)"},
    {"file": "pickup_label.png", "roi": "interact_prompt", "desc": "Chữ 'Nhặt' hiện lên khi lại gần đồ (tùy chọn — Thám hiểm đã tự nhận diện chữ Nhặt bằng OCR)"},
    {"file": "harvest_label.png", "roi": "interact_prompt", "desc": "Chữ 'Hái' hiện lên khi lại gần hoa/trái cây (tùy chọn — Thám hiểm đã tự nhận diện chữ Hái bằng OCR)"},
    {"file": "farm_harvest.png", "roi": "farming_prompt", "desc": "Icon/chữ Thu hoạch cây trồng"},
    {"file": "farm_water.png", "roi": "farming_prompt", "desc": "Icon/chữ Tưới nước"},
    {"file": "farm_plant.png", "roi": "farming_prompt", "desc": "Icon/chữ Gieo hạt"},
    {"file": "dialogue_next.png", "roi": "dialogue_area", "desc": "Biểu tượng qua thoại Neighbors"},
    {"file": "claim_reward.png", "roi": "claim_button_area", "desc": "Nút Nhận thưởng nhiệm vụ hằng ngày"},
    {"file": "cook_first_recipe.png", "roi": "cooking_recipe_area", "desc": "Ô MÓN ĐẦU TIÊN trong giao diện bếp (tùy chọn — giúp tự chọn món không cần di chuột)"},
    {"file": "cook_button.png", "roi": "cooking_area", "desc": "Nút Nấu (Cook) trong giao diện bếp (tùy chọn)"},
    {"file": "cook_esc_prompt.png", "roi": "cooking_esc_area", "desc": "Dòng nhắc nhấn [Esc] khi nấu xong (tùy chọn — giúp bấm Esc sớm ngay khi xong)"},
    {"file": "cook_confirm.png", "roi": "center_modal", "desc": "Nút Xác nhận / Đóng bảng tổng kết những món đã nấu"},
    {"file": "map_beacon.png", "roi": "beacon_scan_area", "desc": "Biểu tượng Pin / Tín hiệu mục tiêu bản đồ 3D (cho Tự chạy theo Pin)"},
    {"file": "hunger_zero.png", "roi": "hunger_zero_area", "desc": "Số 0 màu cam khi đói góc dưới phải (tùy chọn — đã có sẵn bộ nhận diện tự động)"},
    {"file": "food_empty.png", "roi": "food_slot_area", "desc": "Ô thức ăn trống cạnh nút [Z] khi hết đồ ăn (tùy chọn)"},
    {"file": "captcha_alert.png", "roi": "center_modal", "desc": "Khung xác minh/CAPTCHA (tự dừng ngay khi thấy)"},
]


def sanitize_template_filename(name: str) -> str:
    base = Path(name).name.strip()
    if not base.lower().endswith(".png"):
        base += ".png"
    if not re.match(r"^[A-Za-z0-9._-]+\.png$", base):
        raise ValueError("Tên file template chỉ được chứa chữ cái, số, dấu gạch dưới/gạch ngang và kết thúc bằng .png")
    return base


def save_template_crop(
    frame: Frame,
    templates_dir: Path,
    template_name: str,
    norm_box: list[float],
) -> Path:
    """Crop normalized [x, y, w, h] from a captured Frame and save as PNG template."""
    if cv2 is None or frame.image is None:
        raise RuntimeError(
            "Cần cài đặt OpenCV (opencv-python) và chụp được khung hình thật từ Windows để lưu template PNG."
        )
    if len(norm_box) != 4:
        raise ValueError("norm_box phải gồm 4 giá trị [x, y, w, h] trong khoảng 0..1")
    nx, ny, nw, nh = [float(v) for v in norm_box]
    if nw <= 0 or nh <= 0 or nx < 0 or ny < 0 or nx + nw > 1.001 or ny + nh > 1.001:
        raise ValueError("Tọa độ chuẩn hóa [x, y, w, h] nằm ngoài khung hình [0..1].")

    h, w = frame.image.shape[:2]
    x1 = max(0, min(w - 1, int(round(nx * w))))
    y1 = max(0, min(h - 1, int(round(ny * h))))
    x2 = max(x1 + 2, min(w, int(round((nx + nw) * w))))
    y2 = max(y1 + 2, min(h, int(round((ny + nh) * h))))

    crop = frame.image[y1:y2, x1:x2]
    safe_name = sanitize_template_filename(template_name)
    out_dir = Path(templates_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / safe_name
    ok = cv2.imwrite(str(out_path), crop)
    if not ok:
        raise RuntimeError(f"Không thể ghi file template: {out_path}")
    return out_path


def run_interactive_cli_calibrator(config_manager: ConfigManager) -> None:
    """Interactive OpenCV window calibrator on Windows (`cv2.selectROI`)."""
    from ..core.capture import MssScreenCapture
    from ..core.window_win import WindowManager

    if cv2 is None:
        print("Lỗi: Chưa cài đặt opencv-python. Hãy chạy setup_windows.bat trước.")
        return

    win_cfg = config_manager.data.get("window", {})
    wm = WindowManager(
        win_cfg.get("title_keywords", ["Petit Planet", "PetitPlanet", "星布谷地"]),
        exclude_keywords=win_cfg.get("exclude_title_keywords"),
    )
    win = wm.find_game_window()
    if win is None:
        print("Không tìm thấy cửa sổ Petit Planet. Hãy mở game rồi chạy lại.")
        return

    import time

    prev_fg = wm.get_foreground_hwnd()
    if not win.is_foreground:
        print(f"Đang chuyển sang cửa sổ '{win.title}' để chụp...")
        wm.focus_window(win.hwnd)
        time.sleep(0.5)
        win = wm.find_game_window() or win

    cap = MssScreenCapture()
    try:
        frame = cap.grab(win.client_rect)
    finally:
        cap.close()
        if prev_fg and prev_fg != win.hwnd:
            wm.focus_window(prev_fg)

    print(f"Đã chụp cửa sổ '{win.title}' ({frame.width}x{frame.height}).")
    print("Danh sách template gợi ý:")
    for idx, item in enumerate(RECOMMENDED_TEMPLATES, start=1):
        print(f"  {idx}. {item['file']} — {item['desc']}")
    choice = input("Nhập số thứ tự hoặc tên file .png tùy chọn (Enter để thoát): ").strip()
    if not choice:
        return
    if choice.isdigit() and 1 <= int(choice) <= len(RECOMMENDED_TEMPLATES):
        target_name = RECOMMENDED_TEMPLATES[int(choice) - 1]["file"]
    else:
        target_name = sanitize_template_filename(choice)

    print("Kéo chuột chọn vùng icon rồi nhấn ENTER/SPACE (nhấn C để hủy)...")
    box = cv2.selectROI("Petit Planet Calibrator", frame.image, fromCenter=False, showCrosshair=True)
    cv2.destroyAllWindows()
    x, y, bw, bh = [int(v) for v in box]
    if bw <= 0 or bh <= 0:
        print("Đã hủy cắt template.")
        return
    norm = [x / frame.width, y / frame.height, bw / frame.width, bh / frame.height]
    out = save_template_crop(frame, config_manager.resolve_path("templates_dir"), target_name, norm)
    config_manager.save_user_overrides(
        {"window": {"reference_width": frame.width, "reference_height": frame.height}}
    )
    print(
        f"Đã lưu template thành công tại: {out} "
        f"(đã đồng bộ độ phân giải chuẩn {frame.width}x{frame.height})"
    )
