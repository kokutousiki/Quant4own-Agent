"""个人量化系统 —— 低频 ETF 双池（稳健 / 进攻）。

模块划分：
    core      标的池、行情、特征、快照
    decision  LLM 决策 + 规则基线
    guard     硬约束校验、熔断
    memory    SQLite 四层记忆
    broker    paper / manual / qmt 执行通道
    live      每日流水线与调度
    review    周度归因
    backtest  规则回测
    ui        PyQt5 桌面端
"""

__version__ = "1.0.0"
