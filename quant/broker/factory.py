"""通道工厂：按配置与实际环境选择最合适的执行通道。"""
from __future__ import annotations

from .base import Broker, BrokerUnavailable
from .http_api import HttpBroker
from .manual import ManualBroker
from .paper import PaperBroker
from .qmt import QmtBroker
from ..util import BUS

ADAPTERS = {"paper": "模拟盘", "manual": "人工执行", "qmt": "miniQMT 实盘",
            "http": "HTTP 桥接"}


def xtquant_available() -> bool:
    try:
        import xtquant  # noqa: F401
        return True
    except Exception:
        return False


def create_broker(cfg: dict, store, hub=None, force: str | None = None) -> Broker:
    adapter = (force or cfg.get("broker", {}).get("adapter") or "auto").lower()
    if adapter == "auto":
        if (cfg.get("broker", {}).get("http_base_url") or "").strip():
            adapter = "http"
        else:
            adapter = "qmt" if xtquant_available() else "manual"
    if adapter == "qmt":
        try:
            return QmtBroker(cfg, store, hub)
        except BrokerUnavailable as exc:
            if (force or cfg.get("broker", {}).get("adapter")) == "qmt":
                raise
            # 静默降级会让用户以为在跑 QMT 实盘，必须留痕
            BUS.warn(f"miniQMT 不可用（{exc}），已回退到人工执行通道")
            return ManualBroker(cfg, store, hub)
    if adapter == "http":
        return HttpBroker(cfg, store, hub)
    if adapter == "paper":
        return PaperBroker(cfg, store, hub)
    return ManualBroker(cfg, store, hub)
