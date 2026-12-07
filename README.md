# TopFuturesNotificationBot

Bot quan sát độc lập cho **Binance USDⓈ-M Futures**, chỉ theo dõi hợp đồng `USDT PERPETUAL` có trạng thái `TRADING` và gửi tối đa 3 cơ hội nổi bật qua Telegram sau mỗi mốc 5 phút.

> Trạng thái: implementation Đợt 1–8 đã đóng gói ở phiên bản `0.1.0`. Production vẫn
> **NO-GO** cho đến khi hoàn tất live reconciliation, pilot 3–7 ngày, Telegram canary và duyệt rõ.

## Tài liệu

- [Đặc tả nghiệp vụ](docs/01-business-requirements.md)
- [Kế hoạch triển khai và kiểm thử](docs/02-delivery-plan.md)
- [Các quyết định cần duyệt](docs/03-approval-checklist.md)
- [Danh mục tài nguyên API](docs/04-api-resource-catalog.md)
- [Thiết kế triển khai kỹ thuật](docs/05-technical-implementation-design.md)
- [Hợp đồng dữ liệu và kế hoạch fixture](docs/06-data-contracts-and-fixture-plan.md)
- [Runbook vận hành và phát hành](docs/07-operations-and-release-runbook.md)
- [Kế hoạch thực thi theo đợt](docs/08-implementation-wave-plan.md)
- [Release acceptance và config matrix](docs/09-release-acceptance.md)
- [Rapid Move — thiết kế kỹ thuật](docs/10-rapid-move-technical-design.md)
- [Rapid Move — API contract và fixture plan](docs/11-rapid-move-api-and-fixture-plan.md)
- [Rapid Move — kế hoạch triển khai R1–R4](docs/12-rapid-move-implementation-plan.md)
- [Short-Term Trend — đặc tả nghiệp vụ hiện hành](docs/14-short-term-trend-business-requirements.md)
- [Short-Term Trend — đề xuất triển khai T0–T5](docs/15-short-term-trend-implementation-proposal.md)
- [Short-Term Trend T0 — data/feature contract](docs/16-short-term-trend-t0-data-contract.md)
- [Short-Term Trend T0 — dataset/calibration protocol](docs/17-short-term-trend-t0-dataset-calibration.md)
- [Short-Term Trend T0 — requirement/test matrix](docs/18-short-term-trend-t0-test-matrix.md)

## Chạy an toàn

Ứng dụng tự đọc file `.env` trong thư mục đang chạy; biến môi trường của Windows (nếu có)
được ưu tiên hơn giá trị trong file. Tạo cấu hình một lần bằng PowerShell:

```powershell
Copy-Item .env.example .env
notepad .env
```

Điền `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, đặt `TELEGRAM_ENABLED=true` và
`TOP_FUTURES_RUN_SERVICE=true`. Sau đó mỗi lần khởi động chỉ cần:

```powershell
python -m top_futures_notification_bot
```

`.env` đã được Git bỏ qua và không được đưa token vào `.env.example`. Có thể dùng file ở vị trí
khác bằng biến `TOP_FUTURES_ENV_FILE`. Mặc định entrypoint chỉ validate cấu hình và không gọi
mạng. Giữ `DRY_RUN=true` cho đến khi canary được duyệt. Binance chỉ dùng public REST; không cấu
hình API key.

Fixture smoke: `python scripts/release_smoke.py`. Live public smoke:
`python scripts/release_smoke.py --live`. Deployment mẫu nằm trong `Dockerfile` và
`deploy/top-futures-notification-bot.service`.

## Ranh giới dự án

- Repository, cấu hình, tiến trình chạy và Telegram bot độc lập với bot Spot.
- Không phát tín hiệu LONG/SHORT, không đặt lệnh và không dùng Binance API key.
- Không lưu lịch sử thị trường hoặc log nghiệp vụ dài hạn.
- Periodic report vẫn REST-first, dùng nến 1 phút đã đóng và chạy sau mỗi mốc 5 phút.
- Rapid Move legacy đã được triển khai nhưng phải giữ disabled và không còn là nghiệp vụ hiện hành.
- Short-Term Persistent Trend đã chốt nghiệp vụ; technical/API/fixture/calibration plan mới phải được duyệt trước khi sửa code.

## Trend Alert

Trend Alert dùng nến 1 phút đã đóng, warm-up 75 nến và quét REST-first sau mỗi mốc phút. Policy
được khóa tại `config/trend-production-policy-v2.json`; runtime chỉ khởi động khi SHA-256 trong
cấu hình khớp tuyệt đối. Baseline đầu được chủ dự án duyệt từ owner-reference v2; đây là chế độ
vận hành có giám sát, không phải cam kết precision/recall thống kê trên toàn thị trường.

Policy v2 là **strong-move-only**: Return tuyệt đối tối thiểu lần lượt là 2%/3.5%/5% trên
5m/10m/15m, cả ba cửa sổ phải cùng chiều, pullback tối đa 45% biên độ ròng và một nến đơn không
được đóng góp quá 75%. Vì vậy các nhịp nhẹ hoặc chỉ tăng/giảm đều sẽ không tạo Trend Alert.

Để bật cùng Telegram, giữ hai dòng artifact trong `.env.example`, sau đó đặt:

```dotenv
TREND_ALERT_ENABLED=true
TREND_SHADOW_ENABLED=false
```

`DRY_RUN=true` hoặc Telegram chưa bật sẽ tự ép Trend runtime sang shadow và tuyệt đối không gửi.
Chỉ khi `DRY_RUN=false`, Telegram hợp lệ và `TREND_ALERT_ENABLED=true` thì cảnh báo mới được gửi.

Mọi cảnh báo sai/bỏ sót thực tế phải được bổ sung thành regression fixture trước khi đổi policy.
Live smoke chỉ đọc, không Telegram và không đặt lệnh:

```powershell
python scripts/trend_live_smoke.py --symbol SOLUSDT
```

Trên Windows Server, có thể cập nhật, kiểm thử và khởi động bot bằng một lệnh:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\update_and_run_winserver.ps1
```

Script dùng trực tiếp Python trong `.venv`, vì vậy không cần chạy `Activate.ps1`.

Trong group Telegram đã cấu hình, gửi `/BTCUSDT` để tra cứu hợp đồng USDT
Perpetual theo khung 5 phút vừa đóng. Nếu Telegram giới hạn lệnh trong group,
dùng `/BTCUSDT@TenBot` với username thật của bot. Tra cứu dùng long polling,
nên mỗi token cần một tiến trình nhận update và không dùng webhook cùng lúc.

Khi Trend Alert production hoạt động, bot cũng đánh giá xu hướng dài vào các mốc
10 phút bằng nến 1m đã đóng. Cửa sổ dài từ 60 phút đến 6 giờ, bước 5 phút.
Cảnh báo cần hai mốc liên tiếp đạt ngưỡng; trạng thái chống lặp nằm trong RAM.
Cửa sổ dài hơn 75 phút tích lũy dần sau khi bot khởi động.

## Quality gates

```powershell
python -m pip install --require-hashes -r requirements-dev.lock
python -m pip install --no-deps -e .
python -I -c "import top_futures_notification_bot; print(top_futures_notification_bot.__file__)"
ruff format --check .
ruff check .
python -m mypy
python -m pytest --cov --cov-report=term-missing
python scripts/security_scan.py
python -m build --no-isolation --sdist --wheel
```

The isolated import is run from outside the checkout in CI. This prevents a working-directory
or `PYTHONPATH` import from hiding invalid package metadata or a failed editable installation.
