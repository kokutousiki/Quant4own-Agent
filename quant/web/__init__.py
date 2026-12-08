"""手机端随身看（内置 HTTP 服务，见 server.py）。"""
from .server import MobileServer, lan_ip

__all__ = ["MobileServer", "lan_ip"]
