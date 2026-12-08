"""下单机器人（键盘注入，仅 Windows）。"""
from .robot import DEFAULT_TEMPLATES, OrderRobot, play, render

__all__ = ["OrderRobot", "render", "play", "DEFAULT_TEMPLATES"]
