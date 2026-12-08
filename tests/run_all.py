"""一键跑全部测试：python tests/run_all.py"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
FILES = ["test_validator.py", "test_memory.py", "test_price.py", "test_profiles.py",
         "test_search_api.py", "test_news_stats.py", "test_intraday.py",
         "test_broker_http.py", "test_mobile.py", "test_rpa.py", "test_tasks.py",
         "test_backtest.py", "test_audit_fixes.py", "test_corporate_actions.py",
         "test_rsi4.py"]


def main() -> int:
    failed = 0
    for f in FILES:
        print(f"\n=== {f} ===")
        code = subprocess.call([sys.executable, str(HERE / f)])
        if code != 0:
            failed += 1
    print()
    if failed:
        print(f"[x] {failed} 个测试文件失败")
        return 1
    print("[√] 全部测试通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
