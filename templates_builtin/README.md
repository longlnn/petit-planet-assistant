# Thư mục ảnh mẫu tích hợp sẵn (`templates_builtin`)

Đặt các file ảnh `.png` đã hiệu chỉnh chuẩn (từ thư mục `templates/` trên Windows, khuyên dùng độ phân giải `1280×720`) vào thư mục này.

### Cách hoạt động tự động
- Mọi file `.png` đặt trong `templates_builtin/` sẽ được **đóng gói sẵn vào `PetitPlanetAssistant.exe` và file Release `.zip`**.
- Khi người dùng mới tải về và chạy app lần đầu, toàn bộ ảnh mẫu ở đây sẽ tự động được chép sang thư mục `templates/` để **dùng ngay không cần chụp lại**.
- Nếu người dùng tự cắt ảnh riêng trong tab **Hiệu chỉnh**, ảnh tự cắt của người dùng luôn được giữ ưu tiên (không bị ghi đè).

### Các ảnh khuyên nên đưa vào sẵn
- **Câu cá**: `fishing_bite.png`
- **Nhặt / Hái dùng chung (Bãi biển & Thám hiểm)**: `pickup_label.png` (chữ Nhặt), `harvest_label.png` (chữ Hái), `dialogue_next.png`
- **Nấu ăn**: `cook_button.png`, `cook_esc_prompt.png`, `cook_confirm.png`, và các ảnh món ăn `dish_*.png`
- **Trồng trọt / Hằng ngày / Tự ăn**: `farm_water.png`, `farm_plant.png`, `claim_reward.png`, `hunger_zero.png`, `food_empty.png`
