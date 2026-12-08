"""生成 docs/architecture.svg + architecture.png（程序架构图）。

坐标一律用脚本算，改布局只改下面的 BOXES / EDGES，不用手改 SVG。

    python tools\\make_architecture.py
"""
from __future__ import annotations

import sys
from pathlib import Path
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"

W, H = 1680, 1160
BG = "#0d1117"
BAND = "#111823"
BAND_EDGE = "#1d2735"
BOX = "#18212e"
BOX_ALT = "#1b2636"
EDGE = "#2c3a4e"
TEXT = "#e6edf7"
MUTED = "#93a4bd"
CYAN = "#4cc9f0"
GREEN = "#3ddc97"
AMBER = "#f5a524"
VIOLET = "#a78bfa"
PINK = "#f472b6"
RED = "#f87171"

FONT = "Microsoft YaHei, Segoe UI, PingFang SC, sans-serif"

BOXES: list[dict] = [
    # ---------------- 接入 / 展示
    dict(id="gui", x=70, y=126, w=430, h=104, title="桌面端 · PyQt5",
         sub=["main.py → ui/main_window.py", "9 个页面 · 表格 model/view · 自绘图表",
              "单实例锁 · TaskManager 后台线程"], color=CYAN),
    dict(id="h5", x=528, y=126, w=300, h=104, title="手机端 · H5 只读看板",
         sub=["web/server.py · 令牌鉴权", "/api/summary · 5 秒轮询",
              "局域网 / Tailscale"], color=CYAN),
    dict(id="sched", x=856, y=126, w=330, h=104, title="调度器 · scheduler.py",
         sub=["7 个任务 · 每日幂等", "宽限窗口（执行类只有 8 分钟）",
              "也可 python -m quant.live.scheduler --loop"], color=CYAN),
    dict(id="rpa", x=1214, y=126, w=396, h=104, title="下单机器人 · rpa/",
         sub=["键盘注入券商 PC 客户端", "每笔先 {CLEAR} 清空字段",
              "真实模式逐笔标 sent（待核对）"], color=PINK),

    # ---------------- Engine 流水线
    dict(id="engine", x=70, y=272, w=1540, h=150, title="应用流水线 · live/engine.py",
         sub=["所有写账本的动作都走同一个 Engine：决策、执行、结算、对账、折算落账",
              "持有 cfg / store / hub / broker / ledger / risk / agent / notifier；"
              "写账本串行化（decision 锁 + ledger 锁 + SQLite 事务）"],
         chips=["① 更新行情", "② 收盘结算", "③ 拼装快照", "④ 决策", "⑤ 硬校验",
                "⑥ 建单/风控覆盖", "⑦ 执行", "⑧ 回填成交", "⑨ 与券商对账"], color=GREEN),

    # ---------------- 决策与风控
    dict(id="snap", x=70, y=470, w=360, h=132, title="快照 · core/snapshot.py",
         sub=["特征 + 新闻情绪 + 记忆检索 + 约束", "data_quality：degraded / missing / stale",
              "指纹 sha256，可重放"], color=VIOLET),
    dict(id="decide", x=452, y=470, w=360, h=132, title="决策 · decision/",
         sub=["agent.py：DeepSeek 只出权重，不算数", "rules.py：无 Key 时的规则基线",
              "预算熔断 · 失败回退策略"], color=VIOLET),
    dict(id="valid", x=834, y=470, w=380, h=132, title="硬校验 · guard/validator.py",
         sub=["单只上限 · 持仓数 · 权益上限 · 防御下限", "趋势门槛 · 最短持有 · 冷却期 · 调仓带",
              "任一不过 → 整单拒绝（不隐式裁剪）"], color=AMBER),
    dict(id="circuit", x=1236, y=470, w=374, h=132, title="熔断与卖出 · guard/",
         sub=["circuit.py：−10% / −12% / 组合 −12%,−18%",
              "波动 35% 降仓 · 指数 −5% 次日不新开",
              "sell_rules.py：MA20 / 时间止损（回测共用）"], color=AMBER),

    # ---------------- 执行与账本
    dict(id="broker", x=70, y=668, w=430, h=132, title="执行通道 · broker/",
         sub=["qmt.py：miniQMT 直连 · http_api.py：跨机桥接",
              "manual.py：人工清单 · paper.py：模拟",
              "状态机 pending → submitted/sent → partial → filled"], color=PINK),
    dict(id="ledger", x=522, y=668, w=430, h=132, title="账本 · broker/base.py::Ledger",
         sub=["成交 = 持仓 + 现金 + 成交流水（一个事务）", "卖出股数以账本实际记账为准",
              "费用计入成本 · 峰值/持有天数"], color=PINK),
    dict(id="settle", x=974, y=668, w=300, h=132, title="结算 · Engine.settle",
         sub=["收盘价 → 净值 / 回撤 / 峰值",
              "持有天数按 settled_day 推进", "15:30 复核当日 K 线后重算"], color=PINK),
    dict(id="recon", x=1296, y=668, w=314, h=132, title="对账 · reconcile / adopt",
         sub=["券商账户 vs 本地账本", "「以券商为准」整本替换",
              "人工通道明确拒绝假同步"], color=PINK),

    # ---------------- 数据与记忆
    dict(id="data", x=70, y=868, w=380, h=126, title="行情 · core/data.py",
         sub=["新浪 / 东财 → parquet 增量缓存", "折算识别 + 前复权（只改内存）",
              "合成数据不入库 · 交易日历缓存"], color=GREEN),
    dict(id="quote", x=472, y=868, w=300, h=126, title="盘中报价 · core/quote.py",
         sub=["东财 / 新浪 5 秒缓存", "只用于展示，不参与决策",
              "连续失败 → 60 秒熔断"], color=GREEN),
    dict(id="news", x=794, y=868, w=300, h=126, title="新闻与搜索 · core/",
         sub=["news.py：关键词情绪打分", "search_api.py：Tavily / Serper",
              "只把公开标题给模型"], color=GREEN),
    dict(id="store", x=1116, y=868, w=494, h=126, title="记忆 · memory/store.py（SQLite WAL）",
         sub=["情景：净值/决策/成交 · 语义：经验条目 (as-of 检索)",
              "程序：prompt 版本 · 工作：持仓/未平仓单",
              "transaction：batch() 多语句原子提交"], color=GREEN),

    # ---------------- 外部
    dict(id="ext_md", x=70, y=1040, w=300, h=54, title="行情源", sub=["新浪 / 东方财富（公开接口）"],
         color=MUTED, small=True),
    dict(id="ext_llm", x=392, y=1040, w=300, h=54, title="DeepSeek API",
         sub=["deepseek-flash · 严格 JSON"], color=MUTED, small=True),
    dict(id="ext_brk", x=714, y=1040, w=340, h=54, title="券商",
         sub=["miniQMT 柜台 / 券商 PC 客户端"], color=MUTED, small=True),
    dict(id="ext_store", x=1076, y=1040, w=534, h=54, title="本地磁盘",
         sub=["data/cache/*.parquet · data/quant.db · logs/"], color=MUTED, small=True),
]

EDGES = [
    # 接入 → 引擎
    ("gui", "engine"), ("h5", "engine"), ("sched", "engine"),
    ("rpa", "broker"),
    # 引擎 ↔ 决策链
    ("engine", "snap"), ("engine", "decide"), ("engine", "valid"), ("engine", "circuit"),
    ("snap", "decide"), ("decide", "valid"), ("valid", "circuit"),
    # 引擎 ↔ 执行
    ("engine", "broker"), ("engine", "settle"), ("engine", "recon"),
    ("broker", "ledger"), ("settle", "recon"),
    # 数据 ↔ 引擎
    ("data", "engine"), ("quote", "engine"), ("news", "snap"), ("store", "engine"),
    # 外部
    ("ext_md", "data"), ("ext_llm", "decide"), ("ext_brk", "broker"), ("ext_store", "store"),
]


def _box(b: dict) -> str:
    x, y, w, h = b["x"], b["y"], b["w"], b["h"]
    c = b["color"]
    small = b.get("small")
    out = [f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="10" '
           f'fill="{BOX}" stroke="{EDGE}" stroke-width="1.2"/>',
           f'<rect x="{x}" y="{y}" width="4" height="{h}" rx="2" fill="{c}" opacity="0.9"/>']
    tx = x + 18
    if small:
        out.append(f'<text x="{tx}" y="{y + 24}" font-size="14.5" font-weight="600" '
                   f'fill="{TEXT}">{escape(b["title"])}</text>')
        for i, line in enumerate(b["sub"][:1]):
            out.append(f'<text x="{tx}" y="{y + 44}" font-size="11.5" fill="{MUTED}">'
                       f'{escape(line)}</text>')
        return "".join(out)

    out.append(f'<text x="{tx}" y="{y + 26}" font-size="15.5" font-weight="700" '
               f'fill="{TEXT}">{escape(b["title"])}</text>')
    ly = y + 49
    for line in b["sub"]:
        out.append(f'<text x="{tx}" y="{ly}" font-size="11.8" fill="{MUTED}">{escape(line)}</text>')
        ly += 17

    chips = b.get("chips") or []
    if chips:
        cx, cy = tx, y + h - 34
        for chip in chips:
            cw = 15 + len(chip) * 11.2
            if cx + cw > x + w - 14:
                cx, cy = tx, cy + 20
            out.append(f'<rect x="{cx:.0f}" y="{cy:.0f}" width="{cw:.0f}" height="20" rx="6" '
                       f'fill="{BOX_ALT}" stroke="{EDGE}"/>')
            out.append(f'<text x="{cx + 7:.0f}" y="{cy + 14:.0f}" font-size="11" '
                       f'fill="{c}">{escape(chip)}</text>')
            cx += cw + 6
    return "".join(out)


def _center(b: dict, side: str) -> tuple[float, float]:
    if side == "top":
        return b["x"] + b["w"] / 2, b["y"]
    if side == "bottom":
        return b["x"] + b["w"] / 2, b["y"] + b["h"]
    if side == "left":
        return b["x"], b["y"] + b["h"] / 2
    return b["x"] + b["w"], b["y"] + b["h"] / 2


def _edge(a: dict, b: dict) -> str:
    ax, ay = _center(a, "bottom")
    bx, by = _center(b, "top")
    if abs(ax - bx) < 6:
        d = f'M {ax:.0f} {ay:.0f} L {bx:.0f} {by - 6:.0f}'
    else:
        mid = (ay + by) / 2
        d = (f'M {ax:.0f} {ay:.0f} L {ax:.0f} {mid:.0f} '
             f'L {bx:.0f} {mid:.0f} L {bx:.0f} {by - 6:.0f}')
    return f'<path d="{d}" fill="none" stroke="#33455c" stroke-width="1.4" marker-end="url(#arw)"/>'


def build() -> str:
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" '
        f'viewBox="0 0 {W} {H}" font-family="{FONT}">',
        '<defs><marker id="arw" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" '
        'markerHeight="6" orient="auto-start-reverse">'
        '<path d="M 0 0 L 10 5 L 0 10 z" fill="#3f5674"/></marker></defs>',
        f'<rect width="{W}" height="{H}" fill="{BG}"/>',
        f'<text x="52" y="56" font-size="26" font-weight="700" fill="{TEXT}">'
        'QUANT · 个人量化终端 · 程序架构</text>',
        f'<text x="52" y="84" font-size="13" fill="{MUTED}">'
        'A 股 ETF 低频量化 · 双组合 · LLM 出权重 + 代码硬约束 · 桌面端 + 手机只读 · '
        '所有账本写入单事务</text>',
        f'<text x="{W - 52}" y="56" font-size="12.5" text-anchor="end" fill="{MUTED}">'
        'RSI 第四轮 · 2026-12-01</text>',
        f'<text x="{W - 52}" y="80" font-size="12.5" text-anchor="end" fill="{MUTED}">'
        'tools/make_architecture.py 生成</text>',
    ]

    bands = [(104, 246, "① 接入 / 展示"),
             (250, 442, "② 应用流水线"),
             (448, 622, "③ 决策与风控（代码硬约束）"),
             (646, 820, "④ 执行与账本（单事务）"),
             (846, 1000, "⑤ 数据与记忆"),
             (1012, 1104, "⑥ 外部依赖")]
    for y0, y1, label in bands:
        parts.append(f'<rect x="40" y="{y0}" width="{W - 80}" height="{y1 - y0}" rx="14" '
                     f'fill="{BAND}" opacity="0.55" stroke="{BAND_EDGE}"/>')
        parts.append(f'<text x="54" y="{y0 + 22}" font-size="12.5" font-weight="600" '
                     f'fill="{MUTED}" opacity="0.9">{escape(label)}</text>')

    by_id = {b["id"]: b for b in BOXES}
    for a, b in EDGES:
        parts.append(_edge(by_id[a], by_id[b]))
    for b in BOXES:
        parts.append(_box(b))

    legend = [
        ("接入", CYAN), ("流水线", GREEN), ("决策", VIOLET),
        ("风控", AMBER), ("执行/账本", PINK), ("数据/外部", MUTED),
    ]
    x = 52
    for name, color in legend:
        parts.append(f'<rect x="{x}" y="1130" width="10" height="10" rx="3" fill="{color}"/>')
        parts.append(f'<text x="{x + 16}" y="1139" font-size="11.5" fill="{MUTED}">{name}</text>')
        x += 26 + len(name) * 12

    parts.append(f'<text x="{W - 52}" y="1139" font-size="11.5" text-anchor="end" '
                 f'fill="{MUTED}">08:10 决策兜底 · 08:30 行情 · 08:40 补单 · 09:35 执行 · '
                 f'15:05 结算 · 15:10 信号 · 15:30 快照+复核 · 15:35 决策 · 18:05 修复</text>')
    parts.append("</svg>")
    return "".join(parts)


def render_png(svg_path: Path, png_path: Path, scale: float = 1.6) -> bool:
    try:
        from PyQt5.QtCore import QSize, Qt
        from PyQt5.QtGui import QImage, QPainter
        from PyQt5.QtSvg import QSvgRenderer
    except Exception as exc:  # noqa: BLE001
        print(f"跳过 PNG（没有 QtSvg）：{exc}")
        return False
    app = None
    from PyQt5.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(sys.argv)
    r = QSvgRenderer(str(svg_path))
    img = QImage(int(W * scale), int(H * scale), QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setRenderHint(QPainter.TextAntialiasing, True)
    r.render(p)
    p.end()
    img.save(str(png_path))
    del app
    return True


def main() -> int:
    DOCS.mkdir(parents=True, exist_ok=True)
    svg = DOCS / "architecture.svg"
    png = DOCS / "architecture.png"
    svg.write_text(build(), encoding="utf-8")
    print(f"写出 {svg}（{svg.stat().st_size / 1024:.0f} KB）")
    if render_png(svg, png):
        print(f"写出 {png}（{png.stat().st_size / 1024:.0f} KB）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
