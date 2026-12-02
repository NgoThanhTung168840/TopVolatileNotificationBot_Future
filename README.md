# TopFuturesNotificationBot

Bot quan sát độc lập cho **Binance USDⓈ-M Futures**, chỉ theo dõi hợp đồng `USDT PERPETUAL` có trạng thái `TRADING` và gửi tối đa 3 cơ hội nổi bật qua Telegram sau mỗi mốc 5 phút.

> Trạng thái hiện tại: **Đợt 0 đã được duyệt toàn bộ ngày 2026-12-03; chưa có mã nguồn**. Dự án đã đủ điều kiện bắt đầu Đợt 1.

## Tài liệu

- [Đặc tả nghiệp vụ](docs/01-business-requirements.md)
- [Kế hoạch triển khai và kiểm thử](docs/02-delivery-plan.md)
- [Các quyết định cần duyệt](docs/03-approval-checklist.md)
- [Danh mục tài nguyên API](docs/04-api-resource-catalog.md)
- [Thiết kế triển khai kỹ thuật](docs/05-technical-implementation-design.md)
- [Hợp đồng dữ liệu và kế hoạch fixture](docs/06-data-contracts-and-fixture-plan.md)
- [Runbook vận hành và phát hành](docs/07-operations-and-release-runbook.md)
- [Kế hoạch thực thi theo đợt](docs/08-implementation-wave-plan.md)

## Ranh giới dự án

- Repository, cấu hình, tiến trình chạy và Telegram bot độc lập với bot Spot.
- Không phát tín hiệu LONG/SHORT, không đặt lệnh và không dùng Binance API key.
- Không lưu lịch sử thị trường hoặc log nghiệp vụ dài hạn.
- Thiết kế REST-first, dùng nến 1 phút đã đóng và chạy sau mỗi mốc 5 phút.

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
