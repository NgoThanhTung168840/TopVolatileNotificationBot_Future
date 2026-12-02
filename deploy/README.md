# systemd installation

Install as root after building the wheel from a reviewed commit:

```sh
useradd --system --home /opt/top-futures-notification-bot --shell /usr/sbin/nologin topfutures
install -d -o topfutures -g topfutures -m 0750 /opt/top-futures-notification-bot/logs
python3 -m venv /opt/top-futures-notification-bot/.venv
/opt/top-futures-notification-bot/.venv/bin/pip install --require-hashes -r requirements-runtime.lock
/opt/top-futures-notification-bot/.venv/bin/pip install --no-deps ./dist/top_futures_notification_bot-0.1.0-py3-none-any.whl
install -o root -g topfutures -m 0640 deploy/top-futures-notification-bot.env.example /etc/top-futures-notification-bot.env
install -o root -g root -m 0644 deploy/top-futures-notification-bot.service /etc/systemd/system/
systemd-analyze verify /etc/systemd/system/top-futures-notification-bot.service
systemctl daemon-reload
systemctl enable --now top-futures-notification-bot
```

Edit `/etc/top-futures-notification-bot.env` out of band. Never place Telegram credentials in the repository, unit file, command line or journal. The service account owns only its log directory; the environment file is readable by its group and not world-readable.
