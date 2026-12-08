"""本地预览手机端页面：起一个只读服务并打印地址（用于截图/调试）。

    python tools/mobile_preview.py --port 18766 --token preview
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QUANT_DB", str(ROOT / "data" / "demo.db"))

from quant.live.engine import Engine
from quant.web.server import MobileServer


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=18766)
    ap.add_argument("--token", default="preview")
    args = ap.parse_args()
    eng = Engine()
    srv = MobileServer(eng, token=args.token, port=args.port, bind="127.0.0.1")
    ok, info = srv.start()
    print("start:", ok, info)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        srv.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
