# QFUTURE Bot — tín hiệu BUY/SELL về Telegram

Bot chạy tự động trên GitHub (miễn phí), theo dõi **BTC, ETH, PAXG (vàng)** ở khung **15 phút và 1 giờ**,
dùng đúng logic chỉ báo QFUTURE Suite (Pullback + HA Flow). Bot gửi Telegram khi có:

- 🟢/🔴 tín hiệu BUY / SELL (kèm Entry, SL, TP1, TP2)
- 🎯 chạm TP1 (SL được dời về hòa vốn / trailing)
- ✅/⚪/❌ kết quả cuối của lệnh (TP2, trailing, hòa vốn, SL) và tổng R

## Cài đặt (làm 1 lần, khoảng 15 phút)

### Bước 1 — Tạo bot Telegram
1. Mở Telegram, tìm **@BotFather**, gõ `/newbot`, đặt tên. BotFather sẽ trả về một **token** dạng `123456:ABC...`. Giữ kín token này.
2. Mở chat với bot vừa tạo và bấm **Start** (gửi 1 tin bất kỳ).
3. Lấy **chat id**: mở trình duyệt, vào `https://api.telegram.org/bot<TOKEN>/getUpdates` (thay `<TOKEN>` bằng token của bạn). Tìm đoạn `"chat":{"id":123456789,...}` — số đó là chat id.
   (Muốn gửi vào nhóm: thêm bot vào nhóm, gửi 1 tin trong nhóm rồi làm lại; id của nhóm thường bắt đầu bằng dấu `-`.)

### Bước 2 — Tạo kho GitHub và tải file lên
1. Đăng ký/đăng nhập github.com → bấm **New repository** → đặt tên (ví dụ `qfuture-bot`).
   - Chọn **Public** (khuyên dùng): chạy GitHub Actions không giới hạn phút. Token Telegram vẫn an toàn vì nằm trong Secrets, không nằm trong code.
   - Chọn **Private** thì gói miễn phí chỉ có 2.000 phút/tháng; chạy mỗi 15 phút sẽ dùng khoảng 2.900 phút nên **có thể bị hết**.
2. Bấm **uploading an existing file** và kéo thả `main.py`, `requirements.txt`, `state.json`, `README.md`.
3. File workflow phải nằm đúng đường dẫn `.github/workflows/signals.yml`. Cách dễ nhất: bấm **Add file → Create new file**, gõ tên là `.github/workflows/signals.yml` (gõ dấu `/` để tạo thư mục), dán nội dung file `signals.yml` vào, rồi **Commit**.

### Bước 3 — Cất token vào Secrets
Trong kho: **Settings → Secrets and variables → Actions → New repository secret**. Tạo 2 secret:
- `TELEGRAM_BOT_TOKEN` = token từ BotFather
- `TELEGRAM_CHAT_ID` = chat id ở bước 1

### Bước 4 — Cho phép bot lưu trạng thái
**Settings → Actions → General → Workflow permissions** → chọn **Read and write permissions** → Save.

### Bước 5 — Chạy thử
Vào tab **Actions** → chọn **QFUTURE Signals** → **Run workflow**. Chạy xong (~1 phút) Telegram sẽ nhận tin
"🚀 QFUTURE bot đã khởi động". Từ đó bot tự chạy mỗi 15 phút, 24/7.

> Lần đầu bot chỉ đánh dấu mốc và **không báo lại tín hiệu cũ**, nên có thể phải chờ vài giờ mới có tín hiệu đầu tiên.

## Lưu ý quan trọng

- **Độ trễ**: GitHub chạy theo lịch kiểu "cố gắng hết sức", thường trễ 1–15 phút, đôi khi hơn. Tin nhắn ghi rõ giờ nến đóng và số phút trễ; nếu trễ quá 1 nến sẽ có cảnh báo ⚠️. **Entry trong tin là giá đóng nến**, giá thực tế lúc bạn vào lệnh có thể khác.
- **Giá có thể khác TradingView một chút**: bot lấy giá spot BTCUSDT/ETHUSDT/PAXGUSDT từ Binance (dự phòng OKX). Nếu chart TradingView của bạn dùng sàn/hợp đồng khác, tín hiệu đôi khi lệch vài nến.
- **Khung 1 giờ**: bộ lọc khung lớn cho HA Flow dùng khung 4 giờ (bản Pine gốc dùng 1 giờ, tức là chính nó nên không có tác dụng lọc).
- **Kho không có hoạt động 60 ngày**: GitHub có thể tự tắt lịch chạy. Bot có commit state khi có lệnh mới nên thường không sao; nếu bị tắt, vào tab Actions bấm bật lại.
- Bot **chỉ báo tín hiệu, không tự đặt lệnh**. Chưa có backtest dài hạn nào cho bộ tham số này, hãy theo dõi vài tuần với khối lượng nhỏ trước khi tin tưởng.

## Chỉnh sửa
- Đổi tài sản/khung thời gian/tham số: mở `main.py`, phần **CẤU HÌNH** ở đầu file.
- Thử Telegram riêng: chạy `python main.py --test` (cần đặt biến môi trường token và chat id).
- Muốn bot "báo lại từ đầu": xóa nội dung `state.json` về `{}`.
