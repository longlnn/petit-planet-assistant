# Thư mục ảnh mẫu tích hợp sẵn (`templates_builtin`)

Đặt các file ảnh `.png` đã hiệu chỉnh chuẩn (từ thư mục `templates/` trên Windows, khuyên dùng độ phân giải `1280×720`) vào thư mục này.

### Cách hoạt động tự động
- Mọi file `.png` đặt trong `templates_builtin/` sẽ được **đóng gói sẵn vào `PetitPlanetAssistant.exe` và file Release `.zip`**.
- Khi người dùng mới tải về và chạy app lần đầu, toàn bộ ảnh mẫu ở đây sẽ tự động được chép sang thư mục `templates/` để **dùng ngay không cần chụp lại**.
- Nếu người dùng tự cắt ảnh riêng trong tab **Hiệu chỉnh**, ảnh tự cắt của người dùng luôn được giữ ưu tiên (không bị ghi đè).

### Các ảnh khuyên nên đưa vào sẵn
- **Câu cá**: `fishing_bite.png`, `fishing_tool_tab.png`, `fishing_catch_ok.png`, `fishing_fail.png`, `fishing_reel_icon.png`
- **Thám hiểm & Bãi biển**: `interact_prompt.png`, `pickup_label.png`, `harvest_label.png`, `dialogue_next.png`
- **Nấu ăn**: `cook_button.png`, `cook_esc_prompt.png`, `cook_confirm.png`, `cook_first_recipe.png`, và các món ăn `dish_*.png`
