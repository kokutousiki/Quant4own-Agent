"""通用工具：时间、哈希、日志总线。"""
from __future__ import annotations

import hashlib
import json
import logging
import sys
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from . import config as cfgmod

CN_TZ = timezone(timedelta(hours=8), "Asia/Shanghai")


def now_cn() -> datetime:
    return datetime.now(CN_TZ)


def today_cn() -> date:
    return now_cn().date()


def iso(d: date | datetime | str) -> str:
    if isinstance(d, str):
        return d
    return d.strftime("%Y-%m-%d")


def parse_date(s: str) -> date:
    return datetime.strptime(s[:10], "%Y-%m-%d").date()


def to_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str)


def sha256_short(obj: Any, n: int = 16) -> str:
    h = hashlib.sha256(to_json(obj).encode("utf-8")).hexdigest()
    return h[:n]


def add_trade_days(d: date, n: int) -> date:
    """按工作日近似推进（仅用于展示与冷却期兜底计算）。"""
    cur, step = d, 0
    while step < n:
        cur += timedelta(days=1)
        if cur.weekday() < 5:
            step += 1
    return cur


# ---------------------------------------------------------------- logging

_LEVELS = {
    "DEBUG": logging.DEBUG, "INFO": logging.INFO,
    "WARN": logging.WARNING, "WARNING": logging.WARNING,
    "ERROR": logging.ERROR, "CRIT": logging.CRITICAL,
}


class EventBus:
    """进程内日志总线：写文件 + 通知 UI 订阅者。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subs: list[Callable[[dict], None]] = []
        self.records: list[dict] = []
        cfgmod.ensure_dirs()
        self._path = cfgmod.LOG_DIR / f"quant-{today_cn():%Y%m%d}.log"
        self._file_lock = threading.Lock()
        self._load_recent()

    def _load_recent(self, limit: int = 300) -> None:
        """把当天日志文件的历史读回内存，界面重启后仍能看到之前的记录。"""
        try:
            if not self._path.exists():
                return
            with open(self._path, "r", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()[-limit:]
            for ln in lines:
                ln = ln.rstrip("\n")
                if len(ln) < 22:
                    continue
                ts = ln[:19]
                rest = ln[20:].strip()
                level = "INFO"
                if rest.startswith("["):
                    end = rest.find("]")
                    if end > 0:
                        level = rest[1:end].strip()
                        rest = rest[end + 1:].strip()
                rest = rest.split("  {")[0]
                self.records.append({"ts": ts, "level": level, "message": rest})
        except Exception:
            pass

    def subscribe(self, fn: Callable[[dict], None]) -> None:
        with self._lock:
            self._subs.append(fn)

    def unsubscribe(self, fn: Callable[[dict], None]) -> None:
        with self._lock:
            if fn in self._subs:
                self._subs.remove(fn)

    def emit(self, level: str, message: str, **extra: Any) -> dict:
        level = level.upper()
        ts = now_cn()
        rec = {
            "ts": ts.strftime("%Y-%m-%d %H:%M:%S"),
            "level": level,
            "message": message,
            **extra,
        }
        with self._lock:
            self.records.append(rec)
            if len(self.records) > 4000:
                del self.records[:1000]
            subs = list(self._subs)
        with self._file_lock:
            try:
                line = f"{rec['ts']} [{level:<5}] {message}"
                if extra:
                    line += "  " + json.dumps(extra, ensure_ascii=False, default=str)
                with open(self._path, "a", encoding="utf-8") as f:
                    f.write(line + "\n")
            except Exception:
                pass
        for fn in subs:
            try:
                fn(rec)
            except Exception:
                pass
        return rec

    def info(self, msg: str, **kw: Any) -> None:
        self.emit("INFO", msg, **kw)

    def warn(self, msg: str, **kw: Any) -> None:
        self.emit("WARN", msg, **kw)

    def error(self, msg: str, **kw: Any) -> None:
        self.emit("ERROR", msg, **kw)

    def tail(self, n: int = 400) -> list[dict]:
        with self._lock:
            return self.records[-n:]


BUS = EventBus()


def get_logger(name: str) -> logging.Logger:
    cfgmod.ensure_dirs()
    logger = logging.getLogger(name)
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    fh = logging.FileHandler(cfgmod.LOG_DIR / f"engine-{today_cn():%Y%m}.log", encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logger.addHandler(fh)
    logger.propagate = False
    return logger


def ensure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass
