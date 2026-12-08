"""四层记忆：情景 / 语义 / 程序 / 工作，全部落在 SQLite（WAL）。"""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Any, Iterable

from ..config import DB_PATH
from ..util import now_cn, to_json

SCHEMA_PATH = Path(__file__).with_name("schema.sql")


class Store:
    def __init__(self, path: Path | str | None = None) -> None:
        import os
        p = path or os.environ.get("QUANT_DB") or DB_PATH
        self.path = Path(p)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._ledger_map: dict[str, str] = {}
        self._batch_depth = 0
        self.conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        self.conn.commit()
        self._migrate()

    def _migrate(self) -> None:
        """把老库补成新结构：decisions 加 mode 维度、orders 加 mode 列。

        决策表的主键从 (as_of, profile) 变成 (as_of, profile, mode)：
        同一天可以同时存在「14:30 的实时决策」和「15:35 的收盘决策」。
        SQLite 改不了约束，只能重建表；老数据一律标成 close。
        """
        try:
            cols = {r["name"] for r in self._q("PRAGMA table_info(decisions)")}
            if cols and "mode" not in cols:
                with self.batch():
                    self.conn.execute("""
                        CREATE TABLE decisions_v2 (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            as_of TEXT NOT NULL, profile TEXT NOT NULL,
                            mode TEXT NOT NULL DEFAULT 'close',
                            model TEXT, prompt_ver TEXT, snapshot_hash TEXT, targets_json TEXT,
                            cash REAL, confidence REAL, rationale TEXT, key_risks_json TEXT,
                            change_reason TEXT, injected_lesson_ids TEXT,
                            tokens_in INTEGER DEFAULT 0, tokens_out INTEGER DEFAULT 0,
                            cost REAL DEFAULT 0, validated INTEGER DEFAULT 0,
                            reject_reason TEXT, source TEXT, raw_response TEXT,
                            created_at TEXT,
                            UNIQUE (as_of, profile, mode))""")
                    self.conn.execute("""
                        INSERT INTO decisions_v2 (
                            id, as_of, profile, mode, model, prompt_ver, snapshot_hash,
                            targets_json, cash, confidence, rationale, key_risks_json,
                            change_reason, injected_lesson_ids, tokens_in, tokens_out,
                            cost, validated, reject_reason, source, raw_response, created_at)
                        SELECT id, as_of, profile, 'close', model, prompt_ver, snapshot_hash,
                            targets_json, cash, confidence, rationale, key_risks_json,
                            change_reason, injected_lesson_ids, tokens_in, tokens_out,
                            cost, validated, reject_reason, source, raw_response, created_at
                        FROM decisions""")
                    self.conn.execute("DROP TABLE decisions")
                    self.conn.execute("ALTER TABLE decisions_v2 RENAME TO decisions")
                    self.conn.execute("CREATE INDEX IF NOT EXISTS idx_decisions_profile "
                                      "ON decisions(profile, as_of)")
            ocols = {r["name"] for r in self._q("PRAGMA table_info(orders)")}
            if ocols and "mode" not in ocols:
                with self.batch():
                    self.conn.execute("ALTER TABLE orders ADD COLUMN mode TEXT DEFAULT 'close'")
        except Exception as exc:  # noqa: BLE001
            # 迁移失败不能静默：账本是实盘的唯一真相，宁可启动失败也不要带病运行
            raise RuntimeError(f"数据库结构迁移失败：{exc}") from exc

    def close(self) -> None:
        with self._lock:
            try:
                self.conn.close()
            except Exception:
                pass

    # ------------------------------------------------------------ transaction
    @contextmanager
    def batch(self):
        """把多条写入合成一个事务：要么全成，要么全滚。

        早先每条语句都是 `execute + commit`：一次成交要写「持仓 → 现金 → 成交记录」
        三段，中间任何一步失败（磁盘满、进程被杀、库被另一个连接锁住）都会留下
        「股数加了、钱没扣」这种账实背离，而且是**静默**的。
        可重入：嵌套调用只有最外层真正 BEGIN/COMMIT。
        """
        with self._lock:
            if self._batch_depth:
                self._batch_depth += 1
                try:
                    yield
                finally:
                    self._batch_depth -= 1
                return
            # 连接上若已有隐式事务（sqlite3 的自动 begin），先收干净再显式开事务
            if self.conn.in_transaction:
                self.conn.commit()
            self.conn.execute("BEGIN IMMEDIATE")
            self._batch_depth = 1
            try:
                yield
                self.conn.commit()
            except BaseException:
                self.conn.rollback()
                raise
            finally:
                self._batch_depth = 0

    # ------------------------------------------------------------ helpers
    def _q(self, sql: str, params: Iterable[Any] = ()) -> list[dict]:
        with self._lock:
            cur = self.conn.execute(sql, tuple(params))
            return [dict(r) for r in cur.fetchall()]

    def _x(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self.conn.execute(sql, tuple(params))
            if not self._batch_depth:
                self.conn.commit()
            return cur

    def _xmany(self, sql: str, rows: list[tuple]) -> None:
        with self._lock:
            self.conn.executemany(sql, rows)
            if not self._batch_depth:
                self.conn.commit()

    # ------------------------------------------------------------ meta
    def set_meta(self, key: str, value: Any) -> None:
        self._x("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, to_json(value)))

    def get_meta(self, key: str, default: Any = None) -> Any:
        rows = self._q("SELECT value FROM meta WHERE key=?", (key,))
        if not rows:
            return default
        try:
            return json.loads(rows[0]["value"])
        except Exception:
            return rows[0]["value"]

    # ------------------------------------------------------------ ledger
    def set_ledger_map(self, mapping: dict[str, str] | None) -> None:
        """组合 → 账本名。多个组合可指向同一账本，从而共用持仓/现金/净值。"""
        self._ledger_map = {str(k): str(v) for k, v in (mapping or {}).items() if k and v}

    def ledger_of(self, profile: str) -> str:
        """该组合实际使用的账本名（默认就是自己）。"""
        return self._ledger_map.get(profile, profile)

    # ------------------------------------------------------------ account
    def init_account(self, profile: str, capital: float) -> None:
        profile = self.ledger_of(profile)
        row = self._q("SELECT * FROM accounts WHERE profile=?", (profile,))
        if not row:
            self._x("INSERT INTO accounts(profile,cash,initial_capital,updated_at) VALUES(?,?,?,?)",
                    (profile, capital, capital, now_cn().isoformat()))
        else:
            self._x("UPDATE accounts SET initial_capital=?, updated_at=? WHERE profile=?",
                    (capital, now_cn().isoformat(), profile))

    def account(self, profile: str, capital: float = 50000.0) -> dict:
        profile = self.ledger_of(profile)
        rows = self._q("SELECT * FROM accounts WHERE profile=?", (profile,))
        if not rows:
            self.init_account(profile, capital)
            rows = self._q("SELECT * FROM accounts WHERE profile=?", (profile,))
        return rows[0]

    def account_or_none(self, profile: str) -> dict | None:
        """只读查询：不存在的账户返回 None（不会像 account() 那样顺手建账）。"""
        rows = self._q("SELECT * FROM accounts WHERE profile=?", (self.ledger_of(profile),))
        return rows[0] if rows else None

    def set_cash(self, profile: str, cash: float) -> None:
        self._x("UPDATE accounts SET cash=?, updated_at=? WHERE profile=?",
                (round(cash, 4), now_cn().isoformat(), self.ledger_of(profile)))

    def cash(self, profile: str, default: float = 0.0) -> float:
        rows = self._q("SELECT cash FROM accounts WHERE profile=?", (self.ledger_of(profile),))
        return float(rows[0]["cash"]) if rows else default

    # ------------------------------------------------------------ positions
    def positions(self, profile: str) -> list[dict]:
        return self._q("SELECT * FROM positions WHERE profile=? AND shares>0 ORDER BY code",
                       (self.ledger_of(profile),))

    # ---- 按账本直查（不做 profile→ledger 映射，供「总持仓」聚合用）
    def ledgers(self) -> list[str]:
        return [r["profile"] for r in
                self._q("SELECT profile FROM accounts ORDER BY profile")]

    def positions_raw(self, ledger: str) -> list[dict]:
        return self._q("SELECT * FROM positions WHERE profile=? AND shares>0 ORDER BY code",
                       (ledger,))

    def cash_raw(self, ledger: str) -> float:
        rows = self._q("SELECT cash FROM accounts WHERE profile=?", (ledger,))
        return float(rows[0]["cash"]) if rows else 0.0

    def drop_ledger(self, ledger: str) -> None:
        """删掉一个账本（持仓/净值/账户行）。订单与决策保留作审计。"""
        with self._lock:
            for t in ("positions", "nav"):
                self.conn.execute(f"DELETE FROM {t} WHERE profile=?", (ledger,))
            self.conn.execute("DELETE FROM accounts WHERE profile=?", (ledger,))
            self.conn.commit()

    def all_positions(self) -> list[dict]:
        return self._q("SELECT * FROM positions WHERE shares>0")

    def position(self, profile: str, code: str) -> dict | None:
        rows = self._q("SELECT * FROM positions WHERE profile=? AND code=?",
                       (self.ledger_of(profile), code))
        return rows[0] if rows else None

    def upsert_position(self, profile: str, code: str, name: str, shares: int, cost: float,
                        last_price: float, entry_date: str, peak_price: float,
                        days_held: int) -> None:
        self._x(
            """INSERT INTO positions(profile,code,name,shares,cost,last_price,entry_date,peak_price,days_held,updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(profile,code) DO UPDATE SET
                 name=excluded.name, shares=excluded.shares, cost=excluded.cost,
                 last_price=excluded.last_price, entry_date=excluded.entry_date,
                 peak_price=excluded.peak_price,
                 days_held=excluded.days_held, updated_at=excluded.updated_at""",
            (self.ledger_of(profile), code, name, int(shares), round(cost, 4),
             round(last_price, 4), entry_date, round(peak_price, 4), int(days_held),
             now_cn().isoformat()))

    def remove_position(self, profile: str, code: str) -> None:
        self._x("DELETE FROM positions WHERE profile=? AND code=?",
                (self.ledger_of(profile), code))

    # ------------------------------------------------------------ corporate actions
    def record_action(self, ledger: str, code: str, day: str, ratio: float = 1.0,
                      kind: str = "", per_share: float = 0.0) -> None:
        """登记一处折算/除权（同一个 code+day 只登记一次，不重置已生效标记）。"""
        self._x(
            """INSERT INTO corporate_actions(code,day,profile,ratio,per_share,kind,created_at)
               VALUES(?,?,?,?,?,?,?)
               ON CONFLICT(code,day,profile) DO UPDATE SET
                 ratio=excluded.ratio, per_share=excluded.per_share, kind=excluded.kind
               WHERE corporate_actions.ratio<>excluded.ratio
                  OR corporate_actions.kind<>excluded.kind
                  OR corporate_actions.per_share<>excluded.per_share""",
            (code, str(day), ledger, float(ratio), float(per_share), kind or "",
             now_cn().isoformat()))

    def pending_actions(self, ledger: str, code: str | None = None) -> list[dict]:
        sql = "SELECT * FROM corporate_actions WHERE profile=? AND applied_at IS NULL"
        args: list[Any] = [ledger]
        if code:
            sql += " AND code=?"
            args.append(code)
        return self._q(sql + " ORDER BY day", args)

    def mark_action_applied(self, ledger: str, code: str, day: str) -> None:
        self._x("UPDATE corporate_actions SET applied_at=? "
                "WHERE profile=? AND code=? AND day=?",
                (now_cn().isoformat(), ledger, code, str(day)))

    def actions(self, ledger: str) -> list[dict]:
        return self._q("SELECT * FROM corporate_actions WHERE profile=? ORDER BY day", (ledger,))

    # ------------------------------------------------------------ decisions
    def save_decision(self, rec: dict) -> int:
        sql = """INSERT INTO decisions(as_of,profile,mode,model,prompt_ver,snapshot_hash,targets_json,cash,
                 confidence,rationale,key_risks_json,change_reason,injected_lesson_ids,tokens_in,tokens_out,
                 cost,validated,reject_reason,source,raw_response,created_at)
                 VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                 ON CONFLICT(as_of,profile,mode) DO UPDATE SET
                   model=excluded.model, prompt_ver=excluded.prompt_ver, snapshot_hash=excluded.snapshot_hash,
                   targets_json=excluded.targets_json, cash=excluded.cash, confidence=excluded.confidence,
                   rationale=excluded.rationale, key_risks_json=excluded.key_risks_json,
                   change_reason=excluded.change_reason, injected_lesson_ids=excluded.injected_lesson_ids,
                   tokens_in=excluded.tokens_in, tokens_out=excluded.tokens_out, cost=excluded.cost,
                   validated=excluded.validated, reject_reason=excluded.reject_reason, source=excluded.source,
                   raw_response=excluded.raw_response, created_at=excluded.created_at"""
        mode = str(rec.get("mode") or "close")
        cur = self._x(sql, (
            rec["as_of"], rec["profile"], mode, rec.get("model"), rec.get("prompt_ver"),
            rec.get("snapshot_hash"), to_json(rec.get("targets", [])), rec.get("cash", 0.0),
            rec.get("confidence", 0.0), rec.get("rationale", ""), to_json(rec.get("key_risks", [])),
            rec.get("change_reason", ""), to_json(rec.get("injected_lesson_ids", [])),
            int(rec.get("tokens_in", 0)), int(rec.get("tokens_out", 0)), float(rec.get("cost", 0.0)),
            1 if rec.get("validated") else 0, rec.get("reject_reason"), rec.get("source"),
            rec.get("raw_response"), now_cn().isoformat(),
        ))
        rows = self._q("SELECT id FROM decisions WHERE as_of=? AND profile=? AND mode=?",
                       (rec["as_of"], rec["profile"], mode))
        return int(rows[0]["id"]) if rows else int(cur.lastrowid or 0)

    def decision(self, as_of: str, profile: str, mode: str = "close") -> dict | None:
        rows = self._q("SELECT * FROM decisions WHERE as_of=? AND profile=? AND mode=?",
                       (as_of, profile, mode))
        return rows[0] if rows else None

    def last_decision(self, profile: str, before: str | None = None,
                      mode: str | None = None) -> dict | None:
        sql = "SELECT * FROM decisions WHERE profile=?"
        args: list[Any] = [profile]
        if before:
            sql += " AND as_of<?"
            args.append(before)
        if mode:
            sql += " AND mode=?"
            args.append(mode)
        sql += " ORDER BY as_of DESC, id DESC LIMIT 1"
        rows = self._q(sql, args)
        return rows[0] if rows else None

    def decisions(self, profile: str | None = None, limit: int = 60,
                  mode: str | None = None) -> list[dict]:
        sql = "SELECT * FROM decisions WHERE 1=1"
        args: list[Any] = []
        if profile:
            sql += " AND profile=?"
            args.append(profile)
        if mode:
            sql += " AND mode=?"
            args.append(mode)
        sql += " ORDER BY as_of DESC, id DESC LIMIT ?"
        args.append(limit)
        return self._q(sql, args)

    def count_decisions(self, as_of: str, profile: str, mode: str = "live") -> int:
        rows = self._q("SELECT COUNT(*) AS n FROM decisions WHERE as_of=? AND profile=? AND mode=?",
                       (as_of, profile, mode))
        return int(rows[0]["n"] or 0)

    def cost_today(self, day: str) -> float:
        rows = self._q("SELECT COALESCE(SUM(cost),0) AS c FROM decisions WHERE as_of=?", (day,))
        return float(rows[0]["c"] or 0.0)

    # ------------------------------------------------------------ snapshot
    def save_snapshot(self, as_of: str, profile: str, snap: dict, digest: str) -> None:
        self._x("""INSERT INTO snapshots(as_of,profile,snapshot_json,snapshot_hash,created_at)
                   VALUES(?,?,?,?,?) ON CONFLICT(as_of,profile) DO UPDATE SET
                   snapshot_json=excluded.snapshot_json, snapshot_hash=excluded.snapshot_hash,
                   created_at=excluded.created_at""",
                (as_of, profile, to_json(snap), digest, now_cn().isoformat()))

    def snapshot(self, as_of: str, profile: str) -> dict | None:
        rows = self._q("SELECT * FROM snapshots WHERE as_of=? AND profile=?", (as_of, profile))
        if not rows:
            return None
        try:
            return json.loads(rows[0]["snapshot_json"])
        except Exception:
            return None

    # ------------------------------------------------------------ lessons
    def add_lesson(self, lesson: dict) -> int:
        cur = self._x(
            """INSERT INTO lessons(valid_from,regime,scope,condition,action,evidence_n,win_rate,avg_ret,
               confidence,status,source_ids,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (lesson["valid_from"], lesson.get("regime", "ALL"), lesson.get("scope", "ALL"),
             lesson["condition"], lesson["action"], int(lesson.get("evidence_n", 0)),
             lesson.get("win_rate"), lesson.get("avg_ret"), float(lesson.get("confidence", 0.5)),
             lesson.get("status", "candidate"), to_json(lesson.get("source_ids", [])),
             now_cn().isoformat(), now_cn().isoformat()))
        return int(cur.lastrowid or 0)

    def lessons(self, status: str | None = None, limit: int = 200) -> list[dict]:
        if status:
            return self._q("SELECT * FROM lessons WHERE status=? ORDER BY valid_from DESC, id DESC LIMIT ?",
                           (status, limit))
        return self._q("SELECT * FROM lessons ORDER BY valid_from DESC, id DESC LIMIT ?", (limit,))

    def retrieve_lessons(self, as_of: str, regime: str, scope: str, max_n: int = 8) -> list[dict]:
        """§8.4 检索：as-of 强制、active + 证据≥5、regime/scope 匹配、置信度优先。"""
        rows = self._q(
            """SELECT * FROM lessons
               WHERE status='active' AND evidence_n>=5 AND valid_from<=?
                 AND (regime='ALL' OR regime=?) AND (scope='ALL' OR scope=?)
               ORDER BY confidence DESC, valid_from DESC, evidence_n DESC
               LIMIT ?""",
            (as_of, regime, scope, max_n))
        return rows

    def update_lesson(self, lesson_id: int, **fields: Any) -> None:
        if not fields:
            return
        cols = ", ".join(f"{k}=?" for k in fields)
        self._x(f"UPDATE lessons SET {cols}, updated_at=? WHERE id=?",
                (*fields.values(), now_cn().isoformat(), lesson_id))

    # ------------------------------------------------------------ orders
    def add_order(self, rec: dict) -> int:
        cur = self._x(
            """INSERT INTO orders(client_id,as_of,profile,code,name,side,shares,price,status,
               filled_shares,filled_price,fee,filled_at,reason,note,mode,created_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(client_id) DO UPDATE SET
                 shares=excluded.shares, price=excluded.price, status=excluded.status,
                 reason=excluded.reason, note=excluded.note, mode=excluded.mode
               WHERE orders.status='pending'""",
            (rec["client_id"], rec["as_of"], rec["profile"], rec["code"], rec.get("name"),
             rec["side"], int(rec["shares"]), float(rec.get("price") or 0.0),
             rec.get("status", "pending"), int(rec.get("filled_shares", 0)),
             rec.get("filled_price"), rec.get("fee", 0.0), rec.get("filled_at"),
             rec.get("reason", ""), rec.get("note", ""), str(rec.get("mode") or "close"),
             now_cn().isoformat()))
        rows = self._q("SELECT id FROM orders WHERE client_id=?", (rec["client_id"],))
        return int(rows[0]["id"]) if rows else int(cur.lastrowid or 0)

    def orders(self, profile: str | None = None, limit: int = 200, status: str | None = None) -> list[dict]:
        sql = "SELECT * FROM orders WHERE 1=1"
        args: list[Any] = []
        if profile:
            sql += " AND profile=?"
            args.append(profile)
        if status:
            sql += " AND status=?"
            args.append(status)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        return self._q(sql, args)

    def open_orders(self, profile: str, as_of: str | None = None) -> list[dict]:
        """未终结的订单。sent = 已由机器人发出去、柜台结果待核对。"""
        if as_of:
            return self._q("""SELECT * FROM orders WHERE profile=? AND as_of=?
                              AND status IN ('pending','sent','submitted','partial') ORDER BY id""",
                           (profile, as_of))
        return self._q("""SELECT * FROM orders WHERE profile=?
                          AND status IN ('pending','sent','submitted','partial') ORDER BY id""",
                       (profile,))

    def order(self, order_id: int) -> dict | None:
        rows = self._q("SELECT * FROM orders WHERE id=?", (order_id,))
        return rows[0] if rows else None

    def set_order_status(self, order_id: int, status: str, **fields: Any) -> None:
        cols = ["status=?"]
        vals: list[Any] = [status]
        for k in ("filled_shares", "filled_price", "fee", "filled_at", "note"):
            if k in fields:
                cols.append(f"{k}=?")
                vals.append(fields[k])
        vals.append(order_id)
        self._x(f"UPDATE orders SET {', '.join(cols)} WHERE id=?", vals)

    def add_fill(self, rec: dict) -> None:
        self._x("""INSERT INTO fills(order_id,as_of,profile,code,side,shares,price,fee,created_at)
                   VALUES(?,?,?,?,?,?,?,?,?)""",
                (rec.get("order_id"), rec["as_of"], rec["profile"], rec["code"], rec["side"],
                 int(rec["shares"]), float(rec["price"]), float(rec.get("fee", 0.0)),
                 now_cn().isoformat()))

    def fills(self, limit: int = 200) -> list[dict]:
        return self._q("SELECT * FROM fills ORDER BY id DESC LIMIT ?", (limit,))

    # ------------------------------------------------------------ nav
    def record_nav(self, as_of: str, profile: str, nav: float, cash: float,
                   market_value: float, drawdown: float, peak_nav: float) -> None:
        self._x("""INSERT INTO nav(as_of,profile,nav,cash,market_value,drawdown,peak_nav,created_at)
                   VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(as_of,profile) DO UPDATE SET
                   nav=excluded.nav, cash=excluded.cash, market_value=excluded.market_value,
                   drawdown=excluded.drawdown, peak_nav=excluded.peak_nav,
                   created_at=excluded.created_at""",
                (as_of, self.ledger_of(profile), round(nav, 2), round(cash, 2),
                 round(market_value, 2), round(drawdown, 6), round(peak_nav, 2),
                 now_cn().isoformat()))

    def nav_series(self, profile: str, limit: int = 400) -> list[dict]:
        rows = self._q("SELECT * FROM nav WHERE profile=? ORDER BY as_of DESC LIMIT ?",
                       (self.ledger_of(profile), limit))
        return list(reversed(rows))

    def latest_nav(self, profile: str) -> dict | None:
        rows = self._q("SELECT * FROM nav WHERE profile=? ORDER BY as_of DESC LIMIT 1",
                       (self.ledger_of(profile),))
        return rows[0] if rows else None

    def last_change_at(self, profile: str) -> str:
        """账本最后一次变动的时刻（持仓/现金/成交三者取最大）。

        用来判断「当前净值」是否还等于最后一次结算的那一笔：
        如果之后又成交或改过账，今日盈亏就不能拿「结算日」当基准。
        """
        ledger = self.ledger_of(profile)
        rows = self._q(
            "SELECT MAX(t) AS t FROM ("
            "  SELECT MAX(updated_at) AS t FROM positions WHERE profile=?"
            "  UNION ALL SELECT MAX(updated_at) FROM accounts WHERE profile=?"
            "  UNION ALL SELECT MAX(created_at) FROM fills WHERE profile=?)",
            (ledger, ledger, ledger))
        return str(rows[0]["t"] or "") if rows else ""

    # ------------------------------------------------------------ outcomes
    def record_outcome(self, decision_id: int, as_of: str, horizon: int, nav: float,
                       ret: float, drawdown: float, hit_stop: bool = False) -> None:
        self._x("""INSERT INTO outcomes(decision_id,as_of,horizon,nav,ret,drawdown,hit_stop,created_at)
                   VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(decision_id,horizon) DO UPDATE SET
                   nav=excluded.nav, ret=excluded.ret, drawdown=excluded.drawdown,
                   hit_stop=excluded.hit_stop""",
                (decision_id, as_of, horizon, nav, ret, drawdown, 1 if hit_stop else 0,
                 now_cn().isoformat()))

    # ------------------------------------------------------------ events
    def log_event(self, level: str, kind: str, message: str, payload: Any = None) -> None:
        self._x("INSERT INTO events(ts,level,kind,message,payload) VALUES(?,?,?,?,?)",
                (now_cn().isoformat(), level, kind, message, to_json(payload) if payload else None))

    def events(self, limit: int = 200) -> list[dict]:
        return self._q("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,))

    # ------------------------------------------------------------ reset
    def reset_profile(self, profile: str, capital: float) -> None:
        ledger = self.ledger_of(profile)
        with self._lock:
            # outcomes 没有 profile 列，先按 decision_id 清
            self.conn.execute(
                "DELETE FROM outcomes WHERE decision_id IN "
                "(SELECT id FROM decisions WHERE profile=?)", (profile,))
            # 账本层：持仓/现金/净值跟着账本走（共享账本会被一起清空）
            for t in ("positions", "nav"):
                self.conn.execute(f"DELETE FROM {t} WHERE profile=?", (ledger,))
            self.conn.execute("DELETE FROM accounts WHERE profile=?", (ledger,))
            # 策略层：订单/成交/决策/快照属于具体组合
            for t in ("orders", "fills", "decisions", "snapshots"):
                self.conn.execute(f"DELETE FROM {t} WHERE profile=?", (profile,))
            # 这些 meta 是「按 profile 记的状态」，不清会继承旧的熔断/冷却/结算日
            for key in (f"halt_until:{profile}", f"cooling:{profile}",
                        f"settled_day:{profile}", f"peak_reset:{profile}",
                        f"settled_day:{ledger}", f"peak_reset:{ledger}"):
                self.conn.execute("DELETE FROM meta WHERE key=?", (key,))
            self.conn.commit()
        self.init_account(profile, capital)
