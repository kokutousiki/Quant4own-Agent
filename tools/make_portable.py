"""把当前程序打包成「绿色版」目录（可直接拷到别的电脑）。

    python tools/make_portable.py                 # 生成 dist/QUANT-portable/
    python tools/make_portable.py --zip           # 再压成 zip
    python tools/make_portable.py --with-data     # 连账本/行情缓存一起带（迁移用）

不包含 Python 运行时：目标机器需要 Python 3.11+，然后双击「安装依赖.bat」。
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
NAME = "QUANT-portable"

INCLUDE_DIRS = ["quant", "assets", "docs", "tools", "tests"]
INCLUDE_FILES = ["main.py", "run.bat", "requirements.txt", "README.md", "config.json"]
SKIP_DIRS = {"__pycache__", ".git", "data", "logs", "dist"}

INSTALL_BAT = """@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 安装依赖（清华源）...
python -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
if errorlevel 1 (
  echo.
  echo [x] 安装失败，检查是否装了 Python 3.11+ 且勾选 Add to PATH
  pause & exit /b 1
)
echo.
echo [√] 依赖装好，双击 run.bat 启动
pause
"""


def ignore(_dir, names):
    return [n for n in names if n in SKIP_DIRS or n.endswith(".pyc")]


def sanitize_config(cfg: dict, with_key: bool) -> dict:
    cfg = json.loads(json.dumps(cfg))
    cfg.setdefault("rpa", {})["auto_run"] = False          # 新机器默认不自动下单
    cfg.setdefault("broker", {})["auto_execute"] = False
    if not with_key:
        cfg.setdefault("llm", {})["api_key"] = ""
    cfg.setdefault("schedule", {})["enabled"] = True
    return cfg


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--zip", action="store_true")
    ap.add_argument("--with-data", action="store_true")
    ap.add_argument("--with-key", action="store_true", help="把 API Key 一起打包（注意保管）")
    args = ap.parse_args()

    if DIST.exists():
        shutil.rmtree(DIST)
    out = DIST / NAME
    out.mkdir(parents=True)

    for d in INCLUDE_DIRS:
        src = ROOT / d
        if src.exists():
            shutil.copytree(src, out / d, ignore=ignore)

    for f in INCLUDE_FILES:
        src = ROOT / f
        if src.exists():
            shutil.copy2(src, out / f)

    cfg_path = out / "config.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    cfg_path.write_text(json.dumps(sanitize_config(cfg, args.with_key),
                                   ensure_ascii=False, indent=2), encoding="utf-8")

    (out / "安装依赖.bat").write_text(INSTALL_BAT, encoding="utf-8-sig")

    if args.with_data:
        for d in ("data",):
            src = ROOT / d
            if src.exists():
                shutil.copytree(src, out / d)

    total = sum(f.stat().st_size for f in out.rglob("*") if f.is_file())
    n = sum(1 for f in out.rglob("*") if f.is_file())
    print(f"[√] 已生成 {out}")
    print(f"    文件 {n} 个，共 {total / 1e6:.1f} MB")
    print(f"    账本/缓存：{'已包含' if args.with_data else '未包含（首次启动自动拉取）'}")
    print(f"    API Key：{'已包含' if args.with_key else '已清空，到目标机器再填'}")

    if args.zip:
        target = DIST / NAME
        z = shutil.make_archive(str(target), "zip", DIST, NAME)
        print(f"[√] 压缩包 {z}  ({Path(z).stat().st_size / 1e6:.1f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
