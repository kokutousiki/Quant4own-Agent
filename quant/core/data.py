"""数据层：多源抓取 + Parquet 增量缓存 + 质量检查。"""
from __future__ import annotations

import math
import os
import threading
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from ..config import CACHE_DIR
from ..util import BUS, now_cn, today_cn
from . import pool, sources
from .pool import index_code

_SPLIT_COLS = ("open", "high", "low", "close")

# A 股 15:00 收盘，日线接口通常还要几分钟才把当日 K 线补全
CLOSE_HHMM = 1505


def drop_partial_bar(df: pd.DataFrame, now=None) -> pd.DataFrame:
    """丢掉「今天还没收盘」的那根 K 线。

    盘中抓到的当日 bar 只有半天的量价，把它当成收盘价会同时污染：
    净值/浮亏/止损（15:05 结算直接用了早上 10:47 的价格）、量比、涨跌幅。
    早先它还会被 save() 落盘，导致后面所有任务都以为「今天已经是最新」。
    """
    if df is None or df.empty:
        return df
    now = now or now_cn()
    if now.hour * 100 + now.minute >= CLOSE_HHMM:
        return df
    if df.index[-1].date() == now.date():
        return df.iloc[:-1]
    return df


def classify_action(prev: float, cur: float) -> dict:
    """把一处跳空归成「份额折算」还是「现金分红/除息」。

    两者都会让价格一夜跳水，但账本处理完全不同：
    - 折算/分拆：股数 ×n、成本 ÷n（券商那边股数也变了）
    - 现金分红：股数不变、成本减掉每份分红、现金增加（券商那边股数不变）
    判据：折算的比例总是接近整数（2、3、5…），跳空里只额外含当天涨跌；
    分红的比例是任意值（510500 的 −12.74% 对应 ratio 1.146，不是整数）。
    """
    factor = cur / prev
    ratio = prev / cur
    if ratio >= 1.8:
        n = int(round(ratio))
        if n >= 2 and abs(ratio / n - 1.0) <= 0.06:
            return {"kind": "split", "ratio": float(n), "per_share": 0.0, "factor": 1.0 / n}
    if ratio <= 0.55:
        inv = int(round(1.0 / ratio))
        if inv >= 2 and abs((1.0 / ratio) / inv - 1.0) <= 0.06:
            return {"kind": "reverse_split", "ratio": 1.0 / inv, "per_share": 0.0,
                    "factor": float(inv)}
    return {"kind": "distribution", "ratio": 1.0,
            "per_share": round(prev - cur, 6), "factor": factor}


def detect_corporate_actions(df: pd.DataFrame, limit_pct: float = 0.10,
                             buffer: float = 0.005) -> list[dict]:
    """识别「折算 / 除权」这类公司行为，而不是把它们当成行情暴跌。

    判据：单日收盘涨跌幅超过该标的的涨跌幅限制（ETF 多为 10%，科创/创业板 20%）。
    正常交易不可能越过涨跌停，越界的一定是份额折算或分红/除息——
    早先固定用 25% 阈值，510500 在 2022-08-29 的 −12.74% 除权就漏过去了，
    被当成「单日跌 12.7%」，持有当日直接触发 −10% 止损并进入冷却期。

    返回 [{"day", "kind", "ratio", "per_share", "factor"}]，见 classify_action。
    """
    if df is None or df.empty or "close" not in df.columns:
        return []
    pct = df["close"].astype(float).pct_change()
    thresh = abs(float(limit_pct)) + abs(float(buffer))
    out: list[dict] = []
    for ts, chg in pct[abs(pct) > thresh].items():
        i = df.index.get_loc(ts)
        if not isinstance(i, int) or i <= 0:
            continue
        try:
            prev = float(df["close"].iloc[i - 1])
            cur = float(df["close"].iloc[i])
        except (TypeError, ValueError):
            continue
        if prev <= 0 or cur <= 0:
            continue
        if not math.isfinite(cur / prev) or abs(cur / prev - 1.0) < 1e-6:
            continue
        out.append({"day": ts.date().isoformat(), **classify_action(prev, cur)})
    return out


class DataHub:
    def __init__(self, cfg: dict) -> None:
        self.cfg = cfg
        self.dcfg = cfg.get("data", {})
        self.cache_dir = Path(self.dcfg.get("cache_dir") or CACHE_DIR)
        if not self.cache_dir.is_absolute():
            self.cache_dir = Path(__file__).resolve().parent.parent.parent / self.cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._mem: dict[str, pd.DataFrame] = {}
        self._src: dict[str, str] = {}
        self._lock = threading.RLock()
        self._degraded: set[str] = set()
        self._splits: dict[str, list[tuple[str, float]]] = {}
        self._last_update: datetime | None = None
        self._issues: list[dict] = []
        self._cal_key: tuple | None = None
        self._cal_dates: list[date] = []
        self._cal_set: set[date] = set()
        self._sources = sources.build_sources(cfg, self.dcfg.get("allow_synthetic", True))

    # ------------------------------------------------------------ cache io
    def _path(self, code: str) -> Path:
        return self.cache_dir / f"{code}.parquet"

    def _repair(self, df: pd.DataFrame) -> pd.DataFrame:
        """旧缓存里用新浪源时 amount 为 0，加载时按 收盘价×成交量 逐行补齐。"""
        if df.empty or "amount" not in df.columns:
            return df
        amt = pd.to_numeric(df["amount"], errors="coerce")
        bad = amt.isna() | (amt <= 0)
        if bad.any():
            df = df.copy()
            approx = df["close"].astype(float) * df["volume"].astype(float)
            df.loc[bad, "amount"] = approx[bad]
        return df

    def _adjust_splits(self, code: str, df: pd.DataFrame) -> pd.DataFrame:
        """把「份额折算/基金拆分」造成的价格断层修正成连续序列。

        新浪与东财的日线都是**不复权**口径，ETF 发生份额折算时价格会出现
        50%~80% 的断崖（例如 513100 在 2022-01-14 是 5:1 折算）。直接用这种
        序列算 ret20 / ret60 / vol20 / MA 会全错，所以按「断崖当天的收盘比」
        整体回缩断崖之前的价格，等价于前复权。

        **只改内存，不回写缓存**：原始数据保持原样，随时可以重新计算。
        """
        if df.empty or not self.dcfg.get("repair_splits", True):
            return df
        if not set(_SPLIT_COLS).issubset(df.columns):
            return df
        # 阈值按该标的的涨跌幅限制走（科创50 ETF 是 20%），不再用一刀切 25%
        limit_pct = pool.limit_pct(code)
        events = detect_corporate_actions(df, limit_pct)
        if not events:
            self._splits[code] = []
            return df
        out = df.copy()
        factors: list[tuple[str, float]] = []
        for ev in events:
            ts = pd.Timestamp(ev["day"])
            i = out.index.get_loc(ts)
            if not isinstance(i, int) or i <= 0:
                continue
            # 前复权：把折算之前的价格乘上 factor，让序列接上。
            # 例：5.192 → 1.015 的 5:1 折算，历史价 × 0.1955 后与折算日连续。
            factor = ev["factor"]
            for col in _SPLIT_COLS:
                idx = out.columns.get_loc(col)
                out.iloc[:i, idx] = out[col].iloc[:i].astype(float) * factor
            factors.append({"day": ev["day"], "ratio": round(ev["ratio"], 6),
                            "kind": ev["kind"], "per_share": ev["per_share"]})
        self._splits[code] = factors
        if factors:
            BUS.info(f"复权修正 {code} 折算/除权 {len(factors)} 处", detail=factors)
        return out

    def load(self, code: str) -> pd.DataFrame | None:
        """读缓存并复权（对外的读入口：特征、回测、估值都用这个）。"""
        df = self._load_raw(code)
        if df is None or df.empty:
            return df
        return self._adjust_splits(code, df)

    def _load_raw(self, code: str) -> pd.DataFrame | None:
        """读未复权的原始缓存（只给合并/落盘用，不要拿去算指标）。"""
        p = self._path(code)
        if not p.exists():
            return None
        try:
            df = pd.read_parquet(p)
        except Exception:
            try:
                df = pd.read_csv(p.with_suffix(".csv"), parse_dates=["date"], index_col="date")
            except Exception:
                return None
        if df.empty:
            return None
        df.index = pd.to_datetime(df.index)
        return self._repair(df.sort_index())

    def save(self, code: str, df: pd.DataFrame) -> None:
        """先写临时文件再原子替换：写一半崩掉不会留下损坏的 parquet。"""
        p = self._path(code)
        tmp = p.with_suffix(".parquet.tmp")
        try:
            df.to_parquet(tmp)
            os.replace(tmp, p)
        except Exception:
            try:
                tmp.unlink(missing_ok=True)
            except Exception:  # noqa: BLE001
                pass
            csv_tmp = p.with_suffix(".csv.tmp")
            df.to_csv(csv_tmp, encoding="utf-8")
            os.replace(csv_tmp, p.with_suffix(".csv"))

    # ------------------------------------------------------------ fetch
    def _fetch(self, code: str, limit: int) -> tuple[pd.DataFrame, str]:
        interval = float(self.dcfg.get("request_interval_sec", 0.35))
        timeout = float(self.dcfg.get("timeout_sec", 20))
        errors = []
        for src in self._sources:
            try:
                sources.throttle(interval)
                df = src.daily(code, limit=limit, timeout=timeout)
                if df is None or df.empty:
                    raise sources.FetchError("empty frame")
                return df, src.name
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{src.name}:{exc}")
                sources.note_error(src.name, code, exc)
        raise sources.FetchError(f"all sources failed for {code}: {' | '.join(errors)}")

    def refresh(self, code: str, limit: int | None = None) -> pd.DataFrame:
        limit = int(limit or self.dcfg.get("history_days", 2500))
        df, src = self._fetch(code, limit)
        old = self._load_raw(code)
        if src == "synthetic":
            # 合成数据是随机游走，**永远不入库**：一旦落到 parquet，重启后就再也
            # 分不清哪些历史是真的。有真实缓存时只更新内存（保留真数据），
            # 没有真实缓存时也只放内存，并标记 degraded——决策层据此禁止开新仓。
            with self._lock:
                self._degraded.add(code)
                self._src[code] = "synthetic"
            if old is not None and not old.empty:
                BUS.warn(f"{code} 行情源全部失败，保留已有真实缓存（{len(old)} 行），本次不入库")
                adj = self._adjust_splits(code, old)
                with self._lock:
                    self._mem[code] = adj
                return adj
            BUS.warn(f"{code} 行情源全部失败，本次为离线合成数据：不入库、不允许开新仓")
            adj = self._adjust_splits(code, df)
            with self._lock:
                self._mem[code] = adj
            return adj
        if old is not None and not old.empty:
            merged = pd.concat([old, df])
            merged = merged[~merged.index.duplicated(keep="last")].sort_index()
            # 只保留缓存内已有区间 + 新数据，避免历史被短窗口覆盖而缩水
            df = merged
        df = drop_partial_bar(df)                # 盘中半根 K 线不落盘、不进内存
        if df.empty:
            raise sources.FetchError(f"{code} 无已收盘数据")
        self.save(code, df)                      # 落盘保持原始（不复权）口径
        adj = self._adjust_splits(code, df)      # 内存里给出复权后的连续序列
        with self._lock:
            self._mem[code] = adj
            self._src[code] = src
        BUS.info(f"行情更新 {code} ({src})", rows=len(df), source=src)
        return adj

    # ------------------------------------------------------------ access
    def bars(self, code: str) -> pd.DataFrame:
        with self._lock:
            if code in self._mem:
                return self._mem[code]
        df = self.load(code)
        if df is None or df.empty:
            df = self.refresh(code)
        with self._lock:
            self._mem[code] = df
            if code not in self._src:
                self._src[code] = "cache"
        return df

    def index_code(self, profile: str = "steady") -> str:
        return index_code(self.cfg, profile)

    def index_bars(self, profile: str = "steady") -> pd.DataFrame:
        return self.bars(self.index_code(profile))

    def has(self, code: str) -> bool:
        return self._path(code).exists()

    # ------------------------------------------------------------ update
    def update(self, codes: list[str], force: bool = False, progress=None,
               refresh_today: bool = False) -> dict:
        """增量更新：先更新指数确定最新交易日，再逐只补齐。

        ``refresh_today=True`` 时，缓存里已有「今天」那根 K 线的标的会重新抓一次：
        收盘价在 15:00 之后还可能被数据源修正，15:05 落盘的那根不一定是最终值。
        """
        result = {"updated": [], "skipped": [], "failed": [], "degraded": []}
        idx = self.index_code("steady")
        codes = [c for c in dict.fromkeys([idx] + list(codes))]
        latest: date | None = None
        total = len(codes)
        today = today_cn()
        for i, code in enumerate(codes, 1):
            if progress:
                progress(i, total, f"{code} {self._name(code)}")
            cached = self._load_raw(code)
            try:
                stale_today = bool(refresh_today and cached is not None and not cached.empty
                                   and cached.index[-1].date() >= today)
                if cached is not None and not cached.empty and not force and not stale_today:
                    last = cached.index[-1].date()
                    if code == idx:
                        # 指数必须尽量新：若缓存落后 1 天以上就重取
                        if (today - last).days <= 0:
                            result["skipped"].append(code)
                            latest = last
                            with self._lock:
                                self._mem[code] = self._adjust_splits(code, cached)
                            continue
                    elif latest is not None and last >= latest:
                        result["skipped"].append(code)
                        continue
                df = self.refresh(code)
                last = df.index[-1].date()
                if code == idx:
                    latest = last
                result["updated"].append(code)
                if self._src.get(code) == "synthetic":
                    result["degraded"].append(code)
            except Exception as exc:  # noqa: BLE001
                result["failed"].append({"code": code, "error": str(exc)})
                BUS.error(f"行情更新失败 {code}: {exc}")
                cached = self._load_raw(code)
                if cached is not None and not cached.empty:
                    with self._lock:
                        self._mem[code] = self._adjust_splits(code, cached)
        self._last_update = now_cn()
        if result["degraded"] and not result["failed"]:
            BUS.warn("部分标的使用离线合成数据", codes=result["degraded"])
        return result

    def _name(self, code: str) -> str:
        from .pool import name
        return name(code)

    # ------------------------------------------------------------ calendar
    def _calendar(self) -> tuple[list[date], set[date]]:
        """交易日历缓存：调度每 20 秒问一次 is_trade_day，不能每次都重建 2600 个 date。"""
        df = self.index_bars()
        key = (len(df), df.index[-1].value)
        with self._lock:
            if self._cal_key != key:
                dates = [d.date() for d in df.index.to_pydatetime()]
                self._cal_dates, self._cal_set = dates, set(dates)
                self._cal_key = key
            return self._cal_dates, self._cal_set

    def trade_dates(self) -> list[date]:
        return list(self._calendar()[0])

    def latest_date(self) -> date:
        df = self.index_bars()
        return df.index[-1].date()

    def is_trade_day(self, d: date) -> bool:
        # 未来日期（还没行情）只能按星期判断，历史日期查缓存的交易日集合
        if d > self.latest_date():
            return d.weekday() < 5
        return d in self._calendar()[1]

    def next_trade_day(self, d: date | None = None) -> date:
        cur = d or today_cn()
        for _ in range(30):
            cur += timedelta(days=1)
            if self.is_trade_day(cur):
                return cur
        return cur

    def last_n_dates(self, n: int) -> list[date]:
        return self._calendar()[0][-n:]

    # ------------------------------------------------------------ quality
    def quality(self, code: str) -> list[dict]:
        df = self.bars(code)
        issues: list[dict] = []
        if df.empty:
            return [{"code": code, "type": "empty", "detail": "无数据"}]
        if df.index[-1].date() < self.latest_date() - timedelta(days=3):
            issues.append({"code": code, "type": "stale",
                           "detail": f"最新数据 {df.index[-1].date()} 落后基准 {self.latest_date()}"})
        chg = df["close"].pct_change().abs()
        limit = float(self.dcfg.get("quality_max_abs_change", 0.12))
        big = chg[chg > limit]
        if len(big) > 0:
            issues.append({"code": code, "type": "jump",
                           "detail": f"{len(big)} 个交易日涨跌幅超过 {limit:.0%}"})
        ev = self._splits.get(code) or []
        if ev:
            issues.append({"code": code, "type": "split_repaired",
                           "detail": "已复权修正 %d 处折算/除权：%s"
                                     % (len(ev), "、".join(f"{e['day']}×{e['ratio']:g}" for e in ev))})
        zero = df["volume"].tail(20) <= 0
        if zero.any():
            issues.append({"code": code, "type": "halt",
                           "detail": f"近 20 日有 {int(zero.sum())} 天零成交（可能停牌）"})
        if df["close"].tail(20).isna().any() or df["close"].tail(20).le(0).any():
            issues.append({"code": code, "type": "missing", "detail": "近 20 日存在缺失/非法收盘价"})
        vol = df["volume"].tail(20)
        if len(vol) > 4 and vol.std(ddof=0) > 0 and vol.mean() > 0:
            if vol.iloc[-1] > vol.mean() * 8 or vol.iloc[-1] < vol.mean() * 0.05:
                issues.append({"code": code, "type": "volume",
                               "detail": "最近成交量偏离 20 日均量 8 倍以上"})
        self._issues = [i for i in self._issues if i["code"] != code] + issues
        return issues

    def quality_all(self, codes: list[str]) -> list[dict]:
        out: list[dict] = []
        for c in codes:
            try:
                out.extend(self.quality(c))
            except Exception:
                out.append({"code": c, "type": "error", "detail": "质量检查失败"})
        return out

    # ------------------------------------------------------------ status
    @property
    def degraded_codes(self) -> list[str]:
        return sorted(self._degraded)

    def status(self) -> dict:
        try:
            latest = self.latest_date()
            stale_days = (today_cn() - latest).days
        except Exception:
            latest, stale_days = None, None
        return {
            "latest_date": latest.isoformat() if latest else None,
            "stale_days": stale_days,
            "sources": dict(self._src),
            "degraded": self.degraded_codes,
            "last_update": self._last_update.isoformat() if self._last_update else None,
            "cache_dir": str(self.cache_dir),
            "issues": list(self._issues)[:50],
            "recent_errors": sources.recent_errors()[-5:],
        }

    def has_bar(self, code: str, as_of: date | str | None) -> bool:
        """该标的在 as_of 当天是否有真实 K 线。

        注意：as_of 一般取自指数的最新交易日，个股/ETF 可能因为停牌、
        数据源延迟而落后一天。price() 会静默用「≤as_of 的最后一根」，
        所以调用方必须先用这个函数判断，别把旧价当收盘价。
        """
        if as_of is None:
            return True
        try:
            df = self.bars(code)
        except Exception:  # noqa: BLE001
            return False
        if df.empty:
            return False
        i = int(df.index.searchsorted(pd.Timestamp(as_of), side="right")) - 1
        if i < 0:
            return False
        return df.index[i].date() == pd.Timestamp(as_of).date()

    def splits(self, code: str) -> list[dict]:
        """该标的识别到的折算/除权事件 [{"day","ratio","kind"}]。"""
        try:
            self.bars(code)
        except Exception:  # noqa: BLE001
            return []
        return list(self._splits.get(code) or [])

    # 语义更准的别名：不只是「拆分」，还包括反向折算/大额除权
    corporate_actions = splits

    def price(self, code: str, as_of: date | None = None) -> float:
        """某日收盘价。as_of 允许 date / datetime / 'YYYY-MM-DD' 字符串。

        注意：引擎传的一直是字符串，早先直接拿 str 和 ``df.index.date`` 比较
        会抛 TypeError，被上层 except 吞掉后回退到持仓里冻结的成交价，导致
        净值、浮亏、止损和回撤熔断全部失真。
        """
        df = self.bars(code)
        if df.empty:
            raise LookupError(f"{code} 没有行情")
        if as_of is None:
            return float(df["close"].iloc[-1])
        # 二分定位「≤ as_of 的最后一根」：原来用布尔掩码，每次估值都要扫全表
        i = int(df.index.searchsorted(pd.Timestamp(as_of), side="right")) - 1
        if i < 0:
            # as_of 早于全部历史：不能拿序列最早一根当价格（那是另一端的价格）
            raise LookupError(f"{code} 在 {as_of} 之前没有行情")
        return float(df["close"].iloc[i])

    def open_price(self, code: str, as_of: date | None = None) -> float:
        """某日开盘价；该日没有 K 线时返回 0，由调用方决定回退口径。"""
        df = self.bars(code)
        if df.empty or "open" not in df.columns:
            return 0.0
        if as_of is None:
            return float(df["open"].iloc[-1])
        i = int(df.index.searchsorted(pd.Timestamp(as_of), side="right")) - 1
        if i < 0 or df.index[i].date() != pd.Timestamp(as_of).date():
            return 0.0
        return float(df["open"].iloc[i])
