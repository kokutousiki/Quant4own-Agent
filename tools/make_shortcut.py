"""创建「QUANT 个人量化终端」快捷方式（桌面 + 开始菜单）。

    python tools/make_shortcut.py            # 桌面 + 开始菜单
    python tools/make_shortcut.py --desktop  # 只建桌面
    python tools/make_shortcut.py --remove   # 删除已建快捷方式

用 pythonw.exe 启动，所以不会闪黑框；图标取 assets/quant.ico。
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ICO = ROOT / "assets" / "quant.ico"
MAIN = ROOT / "main.py"
NAME = "QUANT 个人量化终端.lnk"
DESC = "A股 ETF 低频量化终端（稳健池 / 进攻池）"

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _works(exe: Path) -> bool:
    try:
        r = subprocess.run([str(exe), "-c", "import PyQt5, pandas, pyarrow"],
                           capture_output=True, timeout=90,
                           creationflags=NO_WINDOW)
        return r.returncode == 0
    except Exception:
        return False


def find_python() -> Path | None:
    cands: list[Path] = []
    la, up = os.environ.get("LOCALAPPDATA"), os.environ.get("USERPROFILE")
    if la:
        cands.append(Path(la) / "Programs" / "Python" / "Python312" / "python.exe")
        cands.append(Path(la) / "Programs" / "Python" / "Python311" / "python.exe")
    if up:
        cands.append(Path(up) / "anaconda3" / "python.exe")
        cands.append(Path(up) / "miniconda3" / "python.exe")
    env_py = os.environ.get("QUANT_PY")
    if env_py:
        cands.insert(0, Path(env_py))
    try:
        out = subprocess.run(["where", "python.exe"], capture_output=True, text=True,
                             creationflags=NO_WINDOW).stdout
        for line in out.splitlines():
            if line.strip():
                cands.append(Path(line.strip()))
    except Exception:
        pass
    for c in cands:
        try:
            if c and c.exists() and c.suffix.lower() == ".exe" and _works(c):
                return c
        except Exception:
            continue
    return None


def targets() -> dict[str, Path]:
    home = Path(os.environ.get("USERPROFILE", str(Path.home())))
    out = {"desktop": home / "Desktop" / NAME}
    appdata = os.environ.get("APPDATA")
    if appdata:
        out["startmenu"] = Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / \
            "Programs" / NAME
    return out


def make_link(lnk: Path, target: Path, args: str, icon: Path, hotkey: str = "") -> None:
    import win32com.client  # pywin32，Anaconda 自带
    shell = win32com.client.Dispatch("WScript.Shell")
    lnk.parent.mkdir(parents=True, exist_ok=True)
    sc = shell.CreateShortCut(str(lnk))
    sc.TargetPath = str(target)
    sc.Arguments = args
    sc.WorkingDirectory = str(ROOT)
    sc.IconLocation = f"{icon},0"
    sc.Description = DESC
    sc.WindowStyle = 1
    if hotkey:
        sc.Hotkey = hotkey
    sc.save()


def read_link(lnk: Path) -> dict:
    import win32com.client
    shell = win32com.client.Dispatch("WScript.Shell")
    sc = shell.CreateShortCut(str(lnk))
    return {"target": sc.TargetPath, "args": sc.Arguments,
            "workdir": sc.WorkingDirectory, "icon": sc.IconLocation}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--desktop", action="store_true", help="只建桌面快捷方式")
    ap.add_argument("--remove", action="store_true", help="删除快捷方式")
    args = ap.parse_args()

    tgt = targets()
    if args.remove:
        for p in tgt.values():
            if p.exists():
                p.unlink()
                print("已删除", p)
        return 0

    if not ICO.exists():
        subprocess.run([sys.executable, str(ROOT / "tools" / "make_icon.py")], check=False)

    py = find_python()
    if py:
        pythonw = py.with_name("pythonw.exe")
        target = pythonw if pythonw.exists() else py
        cmd_args = f'"{MAIN}"'
        how = f"{target.name} {MAIN.name}（无控制台）"
    else:
        target = ROOT / "run.bat"
        cmd_args = ""
        how = "run.bat（未找到带 PyQt5 的 Python，退回批处理启动）"
        print("[!] 没找到带 PyQt5 的 Python，快捷方式指向 run.bat（会有控制台窗口）")

    wanted = ["desktop"] if args.desktop else list(tgt.keys())
    for key in wanted:
        lnk = tgt[key]
        make_link(lnk, target, cmd_args, ICO, hotkey="CTRL+ALT+Q" if key == "desktop" else "")
        info = read_link(lnk)
        print(f"[√] {lnk}")
        print(f"     目标 : {info['target']} {info['args']}")
        print(f"     目录 : {info['workdir']}")
        print(f"     图标 : {info['icon']}")
    print(f"\n启动方式：{how}")
    print("桌面快捷键：Ctrl + Alt + Q")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
