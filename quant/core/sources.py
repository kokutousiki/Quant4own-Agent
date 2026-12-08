"""行情数据源。

优先级：新浪（稳定、免鉴权、历史足够）→ 东方财富（同 AkShare `fund_etf_hist_em` 的底层接口）
→ 合成数据（离线兜底，仅在明确允许时启用，UI 会打「离线模拟」标记）。

统一返回 DataFrame：index=datetime64 的 DatetimeIndex，列 open/high/low/close/volume/amount。
"""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from datetime import date, timedelta

import numpy as np
import pandas as pd

from ..util import BUS

UA = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"),
    "Accept": "*/*",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Connection": "close",
}

_lock = threading.Lock()
_last_call = 0.0
_recent_errors: list[dict] = []


class FetchError(RuntimeError):
    pass


def throttle(interval: float = 0.35) -> None:
    """全局限频：尊重数据源，避免被限流。"""
    global _last_call
    with _lock:
        wait = interval - (time.time() - _last_call)
        if wait > 0:
            time.sleep(wait)
        _last_call = time.time()


def http_get(url: str, timeout: float = 20, retries: int = 3, referer: str | None = None) -> str:
    headers = dict(UA)
    if referer:
        headers["Referer"] = referer
    last: Exception | None = None
    for i in range(max(1, retries)):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", "replace")
        except Exception as exc:  # noqa: BLE001
            last = exc
            time.sleep(0.8 + i * 1.2)
    raise FetchError(f"GET failed: {url[:120]} ... {last}")


SH_INDEX = {"000300", "000016", "000905", "000852", "000985", "000688", "000001"}


def is_sh(code: str) -> bool:
    if code in SH_INDEX:
        return True
    return code[0] in "569"


def sina_symbol(code: str) -> str:
    return ("sh" if is_sh(code) else "sz") + code


def em_secid(code: str) -> str:
    return ("1." if is_sh(code) else "0.") + code


def _normalize(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df.index = pd.to_datetime(df.index)
    df.index.name = "date"
    df = df[~df.index.duplicated(keep="last")].sort_index()
    for c in ("open", "high", "low", "close", "volume", "amount"):
        if c not in df.columns:
            df[c] = np.nan
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df = df.dropna(subset=["close"])
    df = df[df["close"] > 0]
    df["volume"] = df["volume"].fillna(0.0)
    # 新浪不返回成交额：用 收盘价 × 成交量 估算（仅用于流动性过滤）
    approx = df["close"] * df["volume"]
    df["amount"] = pd.to_numeric(df["amount"], errors="coerce").replace(0.0, np.nan)
    df["amount"] = df["amount"].fillna(approx)
    return df[["open", "high", "low", "close", "volume", "amount"]]


class SinaSource:
    name = "sina"
    label = "新浪财经"

    def daily(self, code: str, limit: int = 2500, timeout: float = 20) -> pd.DataFrame:
        url = ("https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
               f"CN_MarketData.getKLineData?symbol={sina_symbol(code)}&scale=240&ma=no&datalen={limit}")
        raw = http_get(url, timeout=timeout, retries=2,
                       referer="https://finance.sina.com.cn/").strip()
        if not raw or raw in ("null", "[]"):
            raise FetchError(f"sina empty for {code}")
        rows = json.loads(raw)
        if not isinstance(rows, list) or not rows:
            raise FetchError(f"sina bad payload for {code}")
        data = [{
            "date": r["day"],
            "open": float(r["open"]),
            "high": float(r["high"]),
            "low": float(r["low"]),
            "close": float(r["close"]),
            "volume": float(r.get("volume") or 0.0),
            "amount": float(r.get("amount") or 0.0),
        } for r in rows]
        df = pd.DataFrame(data).set_index("date")
        return _normalize(df)


class EastmoneySource:
    name = "eastmoney"
    label = "东方财富"

    def daily(self, code: str, limit: int = 2500, timeout: float = 20,
              start: str = "2018-01-01") -> pd.DataFrame:
        # fqt=0 → 不复权，与新浪口径一致；份额折算由 DataHub.load 统一复权修正。
        # 之前这里写 fqt=1（前复权），一旦主源新浪失败切到东财，缓存里就会
        # 混进另一套价格口径，接缝处出现假跳空。
        url = ("https://push2his.eastmoney.com/api/qt/stock/kline/get"
               f"?secid={em_secid(code)}"
               "&fields1=f1,f2,f3,f4,f5,f6"
               "&fields2=f51,f52,f53,f54,f55,f56,f57"
               f"&klt=101&fqt=0&beg={start.replace('-', '')}&end=20991231")
        raw = http_get(url, timeout=timeout, retries=2, referer="https://quote.eastmoney.com/")
        payload = json.loads(raw)
        data = payload.get("data") or {}
        lines = data.get("klines") or []
        if not lines:
            raise FetchError(f"eastmoney empty for {code}")
        rows = []
        for ln in lines:
            p = ln.split(",")
            if len(p) < 7:
                continue
            rows.append({
                "date": p[0], "open": float(p[1]), "close": float(p[2]),
                "high": float(p[3]), "low": float(p[4]),
                "volume": float(p[5]), "amount": float(p[6]),
            })
        df = pd.DataFrame(rows).set_index("date")
        df = _normalize(df)
        if limit and len(df) > int(limit):
            df = df.tail(int(limit))
        return df


class SyntheticSource:
    """离线兜底：确定性随机游走，仅供 UI/流程演示，绝不混入真实账户口径。"""

    name = "synthetic"
    label = "离线合成"

    def daily(self, code: str, limit: int = 2400, timeout: float = 0) -> pd.DataFrame:
        seed = int(code) if code.isdigit() else abs(hash(code)) % 99991
        rng = np.random.RandomState(seed)
        days = pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=limit)
        base = 1.0 + (seed % 300) / 100.0
        vol = 0.008 + (seed % 7) * 0.0035
        drift = ((seed % 11) - 4) * 0.00007
        n = len(days)
        shocks = rng.normal(drift, vol, n)
        # 插入若干趋势段，让均线/回撤看起来像真行情
        for _ in range(6):
            i = rng.randint(0, max(1, n - 120))
            length = rng.randint(40, 140)
            shocks[i:i + length] += rng.choice([-1, 1]) * 0.0012
        close = base * np.exp(np.cumsum(shocks))
        open_ = close * (1 + rng.normal(0, 0.002, n))
        high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.004, n)))
        low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.004, n)))
        volume = rng.lognormal(15, 0.5, n)
        df = pd.DataFrame({
            "open": open_, "high": high, "low": low, "close": close,
            "volume": volume, "amount": close * volume,
        }, index=days)
        return _normalize(df)


class AkshareSource:
    """可选：安装了 akshare 时优先使用（与文档 §10 一致）。

    `fund_etf_hist_em` 拉 ETF，`index_zh_a_hist` 拉指数；东财接口偶发限流，
    失败会自动回落到同源直连实现。
    """

    name = "akshare"
    label = "AkShare"

    def daily(self, code: str, limit: int = 2500, timeout: float = 20) -> pd.DataFrame:
        try:
            import akshare as ak  # type: ignore
        except Exception as exc:  # noqa: BLE001
            raise FetchError("未安装 akshare") from exc
        start = "20180101"
        end = time.strftime("%Y%m%d")
        if code in SH_INDEX:
            raw = ak.index_zh_a_hist(symbol=code, period="daily", start_date=start, end_date=end)
        else:
            # adjust="" → 不复权，保持与新浪/东财一致的口径
            raw = ak.fund_etf_hist_em(symbol=code, period="daily", start_date=start,
                                      end_date=end, adjust="")
        if raw is None or raw.empty:
            raise FetchError(f"akshare empty for {code}")
        cols = {"日期": "date", "开盘": "open", "收盘": "close", "最高": "high",
                "最低": "low", "成交量": "volume", "成交额": "amount"}
        df = raw.rename(columns=cols)
        if "date" not in df.columns:
            raise FetchError("akshare 返回字段不兼容")
        df = df.set_index("date")
        return _normalize(df)


ALL_SOURCES = {"akshare": AkshareSource, "sina": SinaSource,
               "eastmoney": EastmoneySource, "synthetic": SyntheticSource}


def akshare_available() -> bool:
    try:
        import akshare  # noqa: F401
        return True
    except Exception:
        return False


def build_sources(cfg: dict, allow_synthetic: bool = True) -> list:
    dcfg = cfg.get("data", {})
    order = [dcfg.get("primary", "sina"), dcfg.get("backup", "eastmoney")]
    if dcfg.get("use_akshare", True) and akshare_available():
        order = ["akshare"] + order
    out = []
    seen = set()
    for nm in order:
        if nm and nm in ALL_SOURCES and nm not in seen:
            seen.add(nm)
            out.append(ALL_SOURCES[nm]())
    if allow_synthetic and dcfg.get("allow_synthetic", True) and "synthetic" not in seen:
        out.append(SyntheticSource())
    return out


def note_error(source: str, code: str, exc: Exception) -> None:
    _recent_errors.append({"source": source, "code": code, "error": str(exc)[:200], "ts": time.time()})
    del _recent_errors[:-50]


def recent_errors() -> list[dict]:
    return list(_recent_errors)
