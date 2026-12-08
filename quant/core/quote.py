"""盘中实时报价（东方财富公开行情），带短缓存与失败降级。

只用于手机端看板展示"当前价"，不参与决策——决策仍然只用日线收盘数据。
"""
from __future__ import annotations

import json
import threading
import time
import urllib.request

from ..util import BUS

UA = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"),
    "Referer": "https://quote.eastmoney.com/",
}
SH_INDEX = {"000300", "000016", "000905", "000852", "000985", "000688", "000001"}


def secid(code: str) -> str:
    market = "1" if (code in SH_INDEX or code[0] in "569") else "0"
    return f"{market}.{code}"


class QuoteHub:
    def __init__(self, ttl: float = 5.0, timeout: float = 4.0) -> None:
        self.ttl = ttl
        self.timeout = timeout
        self._cache: dict[str, tuple[float, dict]] = {}
        self._lock = threading.Lock()
        self._fails = 0
        self._down_until = 0.0

    def _fetch_sina(self, codes: list[str]) -> dict[str, dict]:
        """新浪 hq.sinajs.cn：稳定、免鉴权，字段顺序固定。"""
        symbols = ",".join(("sh" if c in SH_INDEX or c[0] in "569" else "sz") + c for c in codes)
        url = f"https://hq.sinajs.cn/list={symbols}"
        req = urllib.request.Request(url, headers={**UA, "Referer": "https://finance.sina.com.cn/"})
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            text = resp.read().decode("gbk", "replace")
        out: dict[str, dict] = {}
        for line in text.splitlines():
            if '="' not in line or '=""' in line:
                continue
            head, body = line.split('="', 1)
            f = body.rstrip('";').split(",")
            if len(f) < 10:
                continue
            code = head.strip().split("_")[-1][2:]
            try:
                prev = float(f[2])
                last = float(f[3]) or prev
            except (ValueError, IndexError):
                continue
            if last <= 0:
                continue
            out[code] = {
                "code": code, "name": f[0],
                "last": round(last, 3),
                "prev_close": round(prev, 3),
                "pct": round(last / prev - 1.0, 6) if prev else 0.0,
                "high": round(float(f[4] or 0), 3),
                "low": round(float(f[5] or 0), 3),
                "open": round(float(f[1] or 0), 3),
                "ts": time.time(),
            }
        return out

    def _fetch_em(self, codes: list[str]) -> dict[str, dict]:
        url = ("https://push2.eastmoney.com/api/qt/ulist.np/get?secids="
               + ",".join(secid(c) for c in codes)
               + "&fields=f1,f2,f3,f4,f12,f14,f15,f16,f17,f18")
        req = urllib.request.Request(url, headers=UA)
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8", "replace"))
        data = (payload.get("data") or {}).get("diff") or []
        out: dict[str, dict] = {}
        for row in data:
            code = str(row.get("f12") or "")
            if not code:
                continue
            decimals = int(row.get("f1") or 3)
            scale = 10 ** decimals
            last = row.get("f2")
            prev = row.get("f18")
            if last in (None, "-", ""):
                continue
            out[code] = {
                "code": code,
                "name": row.get("f14") or code,
                "last": round(float(last) / scale, decimals),
                "prev_close": round(float(prev) / scale, decimals) if prev not in (None, "-") else 0.0,
                # 东财 f3 是「百分比 ×100」，这里统一成小数：-28 → -0.0028
                "pct": round(float(row.get("f3") or 0) / 10000.0, 6),
                "high": round(float(row.get("f15") or 0) / scale, decimals),
                "low": round(float(row.get("f16") or 0) / scale, decimals),
                "open": round(float(row.get("f17") or 0) / scale, decimals),
                "ts": time.time(),
            }
        return out

    def _fetch(self, codes: list[str]) -> dict[str, dict]:
        if time.time() < self._down_until:
            return {}
        for fetch in (self._fetch_sina, self._fetch_em):
            try:
                got = fetch(codes)
                if got:
                    self._fails = 0
                    return got
            except Exception as exc:  # noqa: BLE001
                self._fails += 1
                if self._fails >= 3:
                    self._down_until = time.time() + 60
                    BUS.warn(f"实时报价连续失败，暂停 60 秒：{exc}")
        return {}

    def quotes(self, codes: list[str], force: bool = False,
               max_age: float | None = None) -> dict[str, dict]:
        """取报价。超过 max_age 的旧价**不再返回**——早先刷新失败时会把几小时前的
        价格当成"实时价"给持仓页和手机端用（还标着 live=True）。"""
        codes = [c for c in dict.fromkeys(codes) if c]
        if not codes:
            return {}
        now = time.time()
        max_age = self.ttl * 5 if max_age is None else float(max_age)
        with self._lock:
            missing = [c for c in codes
                       if force or c not in self._cache or now - self._cache[c][0] > self.ttl]
        if missing:
            fresh = self._fetch(missing)
            with self._lock:
                for c, q in fresh.items():
                    self._cache[c] = (now, q)
        with self._lock:
            return {c: self._cache[c][1] for c in codes
                    if c in self._cache and now - self._cache[c][0] <= max_age}

    def last(self, code: str) -> float | None:
        q = self.quotes([code]).get(code)
        return q["last"] if q else None
