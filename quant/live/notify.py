"""告警通知：写入事件库，可选推送到 webhook（钉钉 / Server酱 / Telegram）。"""
from __future__ import annotations

import json
import urllib.parse
import urllib.request

from ..util import BUS


class Notifier:
    def __init__(self, cfg: dict, store) -> None:
        self.cfg = cfg
        self.store = store
        self.ncfg = cfg.get("notify", {}) or {}

    def send(self, level: str, title: str, body: str = "") -> None:
        msg = f"{title} {body}".strip()
        self.store.log_event(level, "notify", msg)
        if level in ("ERROR", "CRIT"):
            BUS.error(msg)
        elif level == "WARN":
            BUS.warn(msg)
        else:
            BUS.info(msg)
        webhook = (self.ncfg.get("webhook") or "").strip()
        if not webhook or not self.ncfg.get("enabled"):
            return
        try:
            payload = {"text": f"[{level}] {msg}"}
            if "dingtalk" in webhook:
                payload = {"msgtype": "text", "text": {"content": f"[{level}] {msg}"}}
            req = urllib.request.Request(
                webhook, data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"}, method="POST")
            urllib.request.urlopen(req, timeout=8).read()
        except Exception as exc:  # noqa: BLE001
            BUS.warn(f"webhook 推送失败: {exc}")
