# 🪐 Petit Planet Assistant (Windows PC)

Trợ lý **thị giác máy tính (OpenCV/OCR)** kết hợp **Sổ tay đồng hành (Companion Tracker)** dành cho game **Petit Planet** trên PC Windows.

> **⚠️ Lưu ý quan trọng về an toàn & Điều khoản sử dụng (ToS)**
> - Công cụ này chỉ chụp màn hình (`mss` + `OpenCV`) và gửi thao tác phím/chuột chuẩn hệ điều hành (`Win32 SendInput`). **Tuyệt đối không** đọc/ghi bộ nhớ game, không chỉnh sửa file game, và không can thiệp anti-cheat.
> - Nếu xuất hiện cửa sổ xác minh người thật / CAPTCHA, trợ lý sẽ **tự động dừng ngay lập tức** và báo cho bạn tự xử lý thủ công.
> - Việc dùng công cụ tự động hóa thao tác với game online của HoYoverse có thể vi phạm Điều khoản Dịch vụ (ToS) và mang rủi ro cho tài khoản. Hãy luôn bật **Dry-Run** khi kiểm tra và sử dụng phần **Sổ tay đồng hành (Companion)** nếu bạn muốn 100% an toàn.

---

## ✨ Tính năng chính

1. **🎣 Câu cá tự động (`fishing`)**
   - Quăng cần → chờ cá cắn câu qua template `fishing_bite.png` **hoặc** phát hiện chuyển động phao câu → giật cần → giữ kéo có tự động nhả khi thanh lực căng (vùng màu đỏ/cam) tăng cao → xác nhận nhận cá.
2. **🐚 Nhặt đồ bãi biển (`beachcombing`)**
   - Quét nút tương tác `interact_prompt.png` hoặc các điểm sáng lấp lánh dọc bờ biển để nhặt vật phẩm; hỗ trợ tùy chọn bước tuần tra nhẹ theo lộ trình phím.
3. **🌾 Trồng trọt, tưới nước & thu hoạch (`farming`)**
   - Nhận diện ưu tiên: **Thu hoạch** (`farm_harvest.png`) → **Tưới nước** (`farm_water.png`) → **Gieo hạt** (`farm_plant.png`).
   - Tự động ghi nhận **bộ đếm giờ thu hoạch** mới vào cơ sở dữ liệu Companion mỗi khi gieo hạt.
4. **💌 Nhiệm vụ hằng ngày & Neighbors (`daily_neighbors`)**
   - Tự nhận thưởng hằng ngày (`claim_reward.png`), hỗ trợ chuyển thoại (`dialogue_next.png`) và đọc tên Neighbor (khi có OCR) để hiển thị **gợi ý quà tặng yêu thích** ngay trên Dashboard.
5. **🪐 Sổ tay hành tinh (Companion Web Dashboard)**
   - **Checklist hằng ngày**: tự động reset mỗi ngày mới.
   - **Bộ đếm giờ cây trồng**: đếm ngược trực tiếp từng giây, báo nổi bật khi cây sẵn sàng thu hoạch.
   - **Hồ sơ Fuzzy Neighbors**: quản lý mức thân mật, quà yêu thích/không thích, đánh dấu đã trò chuyện & tặng quà hôm nay.
   - **Công thức nấu ăn & Kho nguyên liệu**: tự động tính món nào đủ nguyên liệu, bấm **Nấu** tự trừ nguyên liệu và cộng món ăn vào kho.
   - **Lịch sự kiện**: theo dõi Galactic Bazaar, chuyến đi Starsea và lịch cá nhân.

---

## 🚀 Hướng dẫn cài đặt trên PC Windows

1. Cài đặt **Python 3.10+** từ [python.org](https://www.python.org/downloads/) (nhớ tick **Add Python to PATH**).
2. Chép thư mục `petit-planet-assistant` sang máy Windows.
3. Nháy đúp **`setup_windows.bat`** để tạo môi trường ảo `.venv` và cài `opencv-python`, `numpy`, `mss`, `Pillow`, `rapidocr-onnxruntime`.
4. Mở game **Petit Planet** ở chế độ **Borderless Windowed** hoặc **Windowed** (khuyến nghị `1920x1080`).
5. Nháy đúp **`run_windows.bat`** — trình duyệt sẽ tự mở Dashboard tại `http://127.0.0.1:8765`.

> **Lưu ý quyền Windows (UAC):** Nếu Petit Planet chạy với quyền Administrator, hãy chạy `run_windows.bat` bằng *Run as administrator* để Windows cho phép `SendInput` gửi phím vào cửa sổ game.

---

## 🎯 Hiệu chỉnh ảnh mẫu (Template Calibration) — Bước bắt buộc trước khi bật Live

Vì giao diện game khác nhau theo độ phân giải và ngôn ngữ hiển thị, bạn cần cắt các ảnh mẫu icon nhỏ đặt vào `templates/`:

- **Cách 1 (Ngay trên Web Dashboard):** Mở tab **🎯 Hiệu chỉnh & Template**, bấm **Chụp màn hình game**, kéo chuột khoanh đúng biểu tượng (ví dụ dấu `!` khi cá cắn câu, nút `[F]` nhặt đồ, icon Thu hoạch/Tưới nước...), chọn tên file tương ứng rồi bấm **Lưu Template đã khoanh**.
- **Cách 2 (Công cụ CLI):** Nháy đúp `run_calibrator.bat` để cắt trực tiếp bằng cửa sổ OpenCV.

Xem danh sách chi tiết tên file tại [templates/README.md](templates/README.md).

---

## 🛡️ Các cơ chế bảo vệ an toàn tích hợp

- **Mặc định bật Dry-Run:** Trợ lý chạy nhận diện và ghi nhật ký thao tác *dự kiến* mà không gửi phím thật cho tới khi bạn tự tắt công tắc **Dry-Run**.
- **Phím dừng khẩn cấp toàn cục `F12`:** Nhấn `F12` bất cứ lúc nào (kể cả khi đang trong game) hoặc bấm nút đỏ trên Dashboard để dừng ngay và nhả toàn bộ phím/chuột đang giữ.
- **Khóa cửa sổ game (`require_foreground`):** Tự tạm dừng nếu bạn Alt-Tab sang cửa sổ khác.
- **Tự dừng khi gặp CAPTCHA/Xác minh:** Kiểm tra mẫu hình ảnh và OCR định kỳ; lập tức dừng khi phát hiện từ khóa hoặc khung xác minh.
- **Giới hạn thời gian phiên:** Tự dừng sau thời lượng cấu hình (mặc định 60 phút).

---

## 🧪 Chạy thử chế độ Preview / Kiểm thử trên macOS hoặc Linux

Bạn có thể mở Dashboard ở chế độ Preview (Mock) và dùng đầy đủ Sổ tay đồng hành mà không cần Windows:

```bash
PYTHONPATH=src python3 -m petit_assistant.main doctor
PYTHONPATH=src python3 -m petit_assistant.main serve --mock
```

Chạy bộ kiểm thử tự động:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```
