"""手机端「随身看」：内置 HTTP 服务，手机浏览器打开即可看实时持仓/决策。

不依赖任何第三方库（标准库 http.server），只读不写、必须带 token。
默认只监听局域网；想外网访问请用 Tailscale / 内网穿透，不要把端口直接映射到公网。
"""
from __future__ import annotations

import hmac
import json
import socket
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from ..util import BUS, now_cn

HTML_PATH = Path(__file__).with_name("mobile.html")
MANIFEST = {
    "name": "QUANT 随身看",
    "short_name": "QUANT",
    "start_url": "/",
    "display": "standalone",
    "background_color": "#0A0E15",
    "theme_color": "#0A0E15",
}


def lan_ip() -> str:
    """取本机在局域网里的地址（不会真的发包）。"""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        try:
            return socket.gethostbyname(socket.gethostname())
        except Exception:
            return "127.0.0.1"


class _Handler(BaseHTTPRequestHandler):
    server_version = "QuantMobile/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # noqa: A003
        pass

    # ---------------------------------------------------------- helpers
    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj: Any) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _authorized(self, qs: dict) -> bool:
        # 服务绑定 0.0.0.0，令牌为空时绝不能用 ""=="" 放行（等于局域网裸奔）
        expected = str(getattr(self.server, "token", "") or "")
        if not expected:
            return False
        token = (qs.get("t") or [""])[0] or self.headers.get("X-Token", "")
        return hmac.compare_digest(str(token), expected)

    # ---------------------------------------------------------- routes
    def do_GET(self):  # noqa: N802
        u = urlparse(self.path)
        qs = parse_qs(u.query)
        srv = self.server  # type: ignore[assignment]
        try:
            if u.path == "/api/health":
                return self._json(200, {"ok": True, "ts": now_cn().strftime("%H:%M:%S")})
            if not self._authorized(qs):
                if u.path.startswith("/api/"):
                    return self._json(401, {"ok": False, "message": "token 不正确"})
                return self._send(401, "401 需要 token，请使用程序里显示的手机链接".encode("utf-8"),
                                  "text/plain; charset=utf-8")
            if u.path in ("/", "/index.html"):
                html = srv.html  # type: ignore[attr-defined]
                return self._send(200, html, "text/html; charset=utf-8")
            if u.path == "/manifest.json":
                return self._json(200, MANIFEST)
            if u.path == "/api/summary":
                profile = (qs.get("p") or ["steady"])[0]
                if profile not in srv.engine.profiles():  # type: ignore[attr-defined]
                    profile = srv.engine.profiles()[0]  # type: ignore[attr-defined]
                payload = srv.engine.mobile_payload(profile)  # type: ignore[attr-defined]
                return self._json(200, payload)
            if u.path == "/favicon.ico":
                return self._send(204, b"", "image/x-icon")
            return self._json(404, {"ok": False, "message": "not found"})
        except Exception as exc:  # noqa: BLE001
            return self._json(500, {"ok": False, "message": str(exc)})


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, engine, token: str, html: bytes):
        super().__init__(addr, _Handler)
        self.engine = engine
        self.token = token
        self.html = html


class MobileServer:
    def __init__(self, engine, token: str = "", port: int = 8765, bind: str = "0.0.0.0") -> None:
        self.engine = engine
        # 没有配置令牌就现场生成一个，别让空令牌把整个看板敞开
        self.token = (token or "").strip() or secrets.token_urlsafe(16)
        self.port = int(port)
        self.bind = bind
        self._srv: _Server | None = None
        self._thread: threading.Thread | None = None
        self.last_error = ""
        self.html = HTML_PATH.read_bytes() if HTML_PATH.exists() else b"<h1>mobile.html missing</h1>"

    # ---------------------------------------------------------- lifecycle
    @property
    def running(self) -> bool:
        return self._srv is not None and self._thread is not None and self._thread.is_alive()

    def start(self) -> tuple[bool, str]:
        if self.running:
            return True, self.url
        last_exc = None
        for port in range(self.port, self.port + 6):
            try:
                self._srv = _Server((self.bind, port), self.engine, self.token, self.html)
                self.port = port
                break
            except OSError as exc:
                last_exc = exc
                self._srv = None
        if self._srv is None:
            self.last_error = f"端口被占用（{self.port}）：{last_exc}"
            BUS.warn(f"手机端启动失败：{self.last_error}")
            return False, self.last_error
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True,
                                        name="mobile-web")
        self._thread.start()
        self.last_error = ""
        BUS.info(f"手机端已启动 http://{lan_ip() if self.bind in ('0.0.0.0', '') else self.bind}:"
                 f"{self.port}/  （令牌见设置页）",
                 token_hint=self.token[:4] + "…")
        return True, self.url

    def stop(self) -> None:
        if self._srv:
            try:
                self._srv.shutdown()
                self._srv.server_close()
            except Exception:
                pass
        self._srv = None
        self._thread = None

    # ---------------------------------------------------------- info
    @property
    def url(self) -> str:
        host = lan_ip() if self.bind in ("0.0.0.0", "") else self.bind
        return f"http://{host}:{self.port}/?t={self.token}"

    @property
    def local_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/?t={self.token}"

    def status(self) -> dict:
        return {"running": self.running, "port": self.port, "bind": self.bind,
                "url": self.url if self.running else "", "error": self.last_error}
