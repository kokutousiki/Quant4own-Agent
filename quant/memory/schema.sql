-- 个人量化系统 · SQLite 表结构（WAL 模式，由 store.py 在连接时开启）

CREATE TABLE IF NOT EXISTS accounts (
    profile         TEXT PRIMARY KEY,
    cash            REAL NOT NULL DEFAULT 0,
    initial_capital REAL NOT NULL DEFAULT 0,
    updated_at      TEXT
);

CREATE TABLE IF NOT EXISTS decisions (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    as_of               TEXT NOT NULL,
    profile             TEXT NOT NULL,
    mode                TEXT NOT NULL DEFAULT 'close',   -- close=收盘决策 / live=实时决策
    model               TEXT,
    prompt_ver          TEXT,
    snapshot_hash       TEXT,
    targets_json        TEXT,
    cash                REAL,
    confidence          REAL,
    rationale           TEXT,
    key_risks_json      TEXT,
    change_reason       TEXT,
    injected_lesson_ids TEXT,
    tokens_in           INTEGER DEFAULT 0,
    tokens_out          INTEGER DEFAULT 0,
    cost                REAL DEFAULT 0,
    validated           INTEGER DEFAULT 0,
    reject_reason       TEXT,
    source              TEXT,               -- llm / rules / hold
    raw_response        TEXT,
    created_at          TEXT,
    UNIQUE (as_of, profile, mode)
);
CREATE INDEX IF NOT EXISTS idx_decisions_profile ON decisions(profile, as_of);

CREATE TABLE IF NOT EXISTS snapshots (
    as_of        TEXT NOT NULL,
    profile      TEXT NOT NULL,
    snapshot_json TEXT NOT NULL,
    snapshot_hash TEXT NOT NULL,
    created_at   TEXT,
    PRIMARY KEY (as_of, profile)
);

CREATE TABLE IF NOT EXISTS lessons (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    valid_from  TEXT NOT NULL,
    regime      TEXT NOT NULL DEFAULT 'ALL',
    scope       TEXT NOT NULL DEFAULT 'ALL',
    condition   TEXT NOT NULL,
    action      TEXT NOT NULL,
    evidence_n  INTEGER NOT NULL DEFAULT 0,
    win_rate    REAL,
    avg_ret     REAL,
    confidence  REAL NOT NULL DEFAULT 0.5,
    status      TEXT NOT NULL DEFAULT 'candidate',  -- candidate / active / retired
    source_ids  TEXT,
    created_at  TEXT,
    updated_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_lessons_lookup ON lessons(status, valid_from, regime);

CREATE TABLE IF NOT EXISTS outcomes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    decision_id INTEGER NOT NULL,
    as_of       TEXT,
    horizon     INTEGER DEFAULT 1,
    nav         REAL,
    ret         REAL,
    drawdown    REAL,
    hit_stop    INTEGER DEFAULT 0,
    created_at  TEXT,
    UNIQUE (decision_id, horizon)
);

CREATE TABLE IF NOT EXISTS positions (
    profile    TEXT NOT NULL,
    code       TEXT NOT NULL,
    name       TEXT,
    shares     INTEGER NOT NULL DEFAULT 0,
    cost       REAL NOT NULL DEFAULT 0,
    last_price REAL,
    entry_date TEXT,
    peak_price REAL,
    days_held  INTEGER DEFAULT 0,
    profile_tag TEXT,
    updated_at TEXT,
    PRIMARY KEY (profile, code)
);

CREATE TABLE IF NOT EXISTS orders (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id     TEXT UNIQUE,
    as_of         TEXT NOT NULL,
    profile       TEXT NOT NULL,
    code          TEXT NOT NULL,
    name          TEXT,
    side          TEXT NOT NULL,          -- buy / sell
    shares        INTEGER NOT NULL,
    price         REAL,
    status        TEXT NOT NULL DEFAULT 'pending',
    filled_shares INTEGER DEFAULT 0,
    filled_price  REAL,
    fee           REAL DEFAULT 0,
    filled_at     TEXT,
    reason        TEXT,
    note          TEXT,
    mode          TEXT DEFAULT 'close',   -- 这笔单来自哪种决策：close / live
    created_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status, as_of);
-- 界面/执行按 (profile, status) 取待执行单，orders 会随每次决策增长
CREATE INDEX IF NOT EXISTS idx_orders_profile_status ON orders(profile, status);

CREATE TABLE IF NOT EXISTS fills (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id   INTEGER,
    as_of      TEXT,
    profile    TEXT,
    code       TEXT,
    side       TEXT,
    shares     INTEGER,
    price      REAL,
    fee        REAL,
    created_at TEXT
);
-- last_change_at 每次刷新看板都要 MAX(created_at) WHERE profile=?
CREATE INDEX IF NOT EXISTS idx_fills_profile ON fills(profile, created_at);

CREATE TABLE IF NOT EXISTS nav (
    as_of        TEXT NOT NULL,
    profile      TEXT NOT NULL,
    nav          REAL NOT NULL,
    cash         REAL,
    market_value REAL,
    drawdown     REAL,
    peak_nav     REAL,
    created_at   TEXT,
    PRIMARY KEY (as_of, profile)
);
-- nav 主键是 (as_of, profile)，但净值序列按 profile 取最近 N 条
CREATE INDEX IF NOT EXISTS idx_nav_profile ON nav(profile, as_of);

-- 折算/除权事件：由行情数据识别，落库后对账本只生效一次。
-- 没有这张表时，份额折算日会被当成 -50% 的暴跌，直接触发单标熔断 + 组合清仓。
CREATE TABLE IF NOT EXISTS corporate_actions (
    code       TEXT NOT NULL,
    day        TEXT NOT NULL,
    profile    TEXT NOT NULL,          -- 账本名（共享账本只调一次）
    ratio      REAL NOT NULL,          -- 折算：股数要乘的比例（分拆 >1，缩股 <1）
    per_share  REAL DEFAULT 0,         -- 分红：每份现金（元）
    kind       TEXT,                   -- split / reverse_split / distribution
    applied_at TEXT,                   -- 已调整账本的时间，NULL = 待处理
    created_at TEXT,
    PRIMARY KEY (code, day, profile)
);
-- 每次估值都要查「该账本还有哪些未生效事件」，主键是 (code, day, profile) 用不上
CREATE INDEX IF NOT EXISTS idx_ca_pending ON corporate_actions(profile, applied_at);

CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         TEXT,
    level      TEXT,
    kind       TEXT,
    message    TEXT,
    payload    TEXT
);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
