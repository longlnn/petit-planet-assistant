# Thư mục ảnh mẫu (Templates) cho Thị giác máy tính (OpenCV)

Để các module tự động nhận diện chính xác UI trên màn hình Petit Planet của bạn (theo đúng độ phân giải và ngôn ngữ game bạn dùng), hãy đặt các ảnh cắt nhỏ (.png) vào thư mục này.

Bạn có thể chụp & cắt trực tiếp từ giao diện Web Dashboard (tab **Hiệu chỉnh / Calibration**) hoặc chạy `run_calibrator.bat` trên Windows.

## Danh sách tên file template chuẩn

### 1. Câu cá (`fishing`)
- `fishing_bite.png`: Biểu tượng dấu chấm than (`!`) hoặc icon cá cắn câu hiện lên khi cần giật cần.
- `fishing_reel_prompt.png`: Biểu tượng hoặc thanh kéo cá (tùy chọn, dùng để nhận biết đã vào pha kéo cá).
- `fishing_catch_ok.png`: Nút xác nhận / đóng bảng kết quả sau khi câu được cá (tùy chọn).

### 2. Nhặt đồ bãi biển (`beachcombing`)
- `interact_prompt.png`: Biểu tượng phím tương tác (ví dụ nút `[F]` / icon bàn tay nhặt đồ).

### 3. Trồng trọt (`farming`)
- `farm_harvest.png`: Biểu tượng / chữ "Thu hoạch" (Harvest).
- `farm_water.png`: Biểu tượng / chữ "Tưới nước" (Water).
- `farm_plant.png`: Biểu tượng / chữ "Gieo hạt" (Plant).

### 4. Nhiệm vụ hằng ngày & Neighbors (`daily_neighbors`)
- `dialogue_next.png`: Mũi tên tiếp tục hội thoại / biểu tượng nhấn Space để qua thoại.
- `claim_reward.png`: Nút "Nhận" / "Claim" phần thưởng nhiệm vụ hằng ngày.

### 5. Bảo vệ an toàn (`safety` — BẮT BUỘC DỪNG KHI GẶP)
- `captcha_alert.png` hoặc `verify_popup.png`: Ảnh mẫu khung xác minh / CAPTCHA (nếu game xuất hiện). Khi nhận diện thấy, trợ lý sẽ **dừng ngay lập tức** và báo cho bạn tự xử lý thủ công.
