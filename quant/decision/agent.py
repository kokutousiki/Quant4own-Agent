"""LLM 决策层：DeepSeek 调用 / 严格 JSON 解析 / 成本与预算控制 / 失败回退。"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

from .. import config as cfgmod
from ..core import pool
from ..core.snapshot import compact_for_prompt
from ..util import BUS

PROMPT_DIR = Path(__file__).parent
PROMPT_FILES = {"steady": "prompt_steady_v3.md",
                "aggressive_lf": "prompt_aggressive_v4.md",
                "aggressive": "prompt_aggressive_short.md"}
# 版本号与文件里的约束文本严格对应：2026-11-28 起「目标 0 的清仓不受调仓带限制」，
# 因此 steady/aggressive_lf 各升一个小版本，历史决策仍可凭 prompt_ver 区分口径。
PROMPT_VER = {"steady": "steady_v3.1",
              "aggressive_lf": "aggressive_v4.1",
              "aggressive": "aggressive_short_v1"}
DEFAULT_PROMPT = "aggressive_lf"


class LLMError(RuntimeError):
    pass


class BudgetExceeded(LLMError):
    pass


def prompt_text(profile: str) -> str:
    """按组合取 prompt 模板；新增组合没配模板时回落到进攻池模板，不抛 KeyError。"""
    name = PROMPT_FILES.get(profile) or PROMPT_FILES[DEFAULT_PROMPT]
    p = PROMPT_DIR / name
    if not p.exists():
        p = PROMPT_DIR / PROMPT_FILES[DEFAULT_PROMPT]
    return p.read_text(encoding="utf-8")


def extract_json(text: str) -> dict:
    if not text:
        raise LLMError("空响应")
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*", "", t)
    t = re.sub(r"\s*```$", "", t)
    try:
        obj = json.loads(t)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    start = t.find("{")
    if start < 0:
        raise LLMError(f"响应不是 JSON: {t[:120]}")
    depth = 0
    for i in range(start, len(t)):
        ch = t[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(t[start:i + 1])
                except Exception as exc:
                    raise LLMError(f"JSON 解析失败: {exc}") from exc
    raise LLMError("JSON 括号不闭合")


class DecisionAgent:
    def __init__(self, cfg: dict, store=None) -> None:
        self.cfg = cfg
        self.llm = cfg.get("llm", {})
        self.store = store

    # ------------------------------------------------------------ state
    def key(self) -> str:
        return cfgmod.api_key(self.cfg)

    def available(self) -> bool:
        return bool(self.key()) and bool(self.llm.get("enabled", True))

    def model(self) -> str:
        return self.llm.get("model", "deepseek-flash")

    def today_cost(self, as_of: str) -> float:
        return self.store.cost_today(as_of) if self.store else 0.0

    # ------------------------------------------------------------ prompt
    def render(self, snapshot: dict, profile: str) -> str:
        lim = pool.limits(self.cfg, profile)
        st = pool.strategy(self.cfg, profile)
        mapping = {
            "SNAPSHOT": json.dumps(compact_for_prompt(snapshot), ensure_ascii=False, indent=1),
            "AS_OF": snapshot.get("as_of", ""),
            "max_single": f"{float(lim.get('max_single', 0.25)):.0%}",
            "max_positions": str(int(lim.get("max_positions", 3))),
            "max_equity": f"{float(snapshot.get('constraints', {}).get('max_equity', lim.get('max_equity', 1.0))):.0%}",
            "max_equity_hard": f"{float(snapshot.get('constraints', {}).get('max_equity_hard', snapshot.get('constraints', {}).get('max_equity', 1.0))):.0%}",
            "min_defensive": f"{float(lim.get('min_defensive', 0.0)):.0%}",
            "rebalance_band": f"{float(lim.get('rebalance_band', 0.05)):.0%}",
            "min_hold_days": str(int(lim.get("min_hold_days", 0))),
            "cooldown_days": str(int(lim.get("cooldown_days", 0))),
            "max_vol20": f"{float(st.get('max_vol20', 0.4)):.0%}",
            "top_n": str(int(st.get("top_n", 3))),
        }
        text = prompt_text(profile)
        for k, v in mapping.items():
            text = text.replace("{{" + k + "}}", str(v))
        leftovers = re.findall(r"\{\{[A-Za-z_]+\}\}", text)
        if leftovers:
            raise LLMError(f"prompt 占位符未替换: {leftovers}")
        return text

    # ------------------------------------------------------------ call
    def call(self, prompt: str) -> tuple[str, dict, float]:
        key = self.key()
        if not key:
            raise LLMError("未配置 API Key")
        base = (self.llm.get("base_url") or "https://api.deepseek.com").rstrip("/")
        url = f"{base}/chat/completions"
        body = {
            "model": self.model(),
            "messages": [
                {"role": "system", "content": "你是严格的量化决策输出器。只输出一个合法 JSON 对象，不输出任何多余文字。"},
                {"role": "user", "content": prompt},
            ],
            "temperature": float(self.llm.get("temperature", 0)),
            "max_tokens": 4000,
            "stream": False,
            "response_format": {"type": "json_object"},
        }
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        timeout = float(self.llm.get("timeout_sec", 120))
        retries = int(self.llm.get("max_retries", 2))
        last: Exception | None = None
        for attempt in range(retries + 1):
            try:
                req = urllib.request.Request(
                    url, data=data,
                    headers={"Content-Type": "application/json",
                             "Authorization": f"Bearer {key}"},
                    method="POST")
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    payload = json.loads(resp.read().decode("utf-8", "replace"))
                content = payload["choices"][0]["message"]["content"]
                usage = payload.get("usage", {}) or {}
                t_in = int(usage.get("prompt_tokens", 0))
                t_out = int(usage.get("completion_tokens", 0))
                cost = self._cost(t_in, t_out)
                return content, {"tokens_in": t_in, "tokens_out": t_out}, cost
            except urllib.error.HTTPError as exc:
                detail = ""
                try:
                    detail = exc.read().decode("utf-8", "replace")[:300]
                except Exception:
                    pass
                last = LLMError(f"HTTP {exc.code}: {detail or exc.reason}")
                if exc.code in (400, 401, 402, 403):
                    break
            except Exception as exc:  # noqa: BLE001
                last = exc
            if attempt < retries:
                time.sleep(2 ** attempt + 1)
        raise LLMError(f"调用失败: {last}")

    def _cost(self, t_in: int, t_out: int) -> float:
        pin = float(self.llm.get("price_in_cny_per_mtok", 1.0))
        pout = float(self.llm.get("price_out_cny_per_mtok", 2.0))
        return round(t_in / 1e6 * pin + t_out / 1e6 * pout, 6)

    # ------------------------------------------------------------ decide
    def decide(self, snapshot: dict, profile: str) -> dict:
        as_of = snapshot["as_of"]
        budget = float(self.llm.get("daily_budget_cny", 2.0))
        spent = self.today_cost(as_of)
        prompt = self.render(snapshot, profile)
        est = self._estimate_cost(prompt)
        if spent + est > budget:
            raise BudgetExceeded(f"今日预算超限：已花 ¥{spent:.3f}，本次预计 ¥{est:.3f}，预算 ¥{budget:.2f}")

        started = time.time()
        content, usage, cost = self.call(prompt)
        obj = extract_json(content)
        targets = obj.get("targets")
        if not isinstance(targets, list):
            raise LLMError("响应缺少 targets 数组")
        result = {
            "source": "llm",
            "model": self.model(),
            "prompt_ver": PROMPT_VER.get(profile) or PROMPT_VER[DEFAULT_PROMPT],
            "as_of": str(obj.get("as_of") or as_of),
            "targets": targets,
            "cash": float(obj.get("cash", 0.0) or 0.0),
            "confidence": float(obj.get("confidence", 0.5) or 0.5),
            "rationale": str(obj.get("rationale", ""))[:800],
            "key_risks": [str(x) for x in (obj.get("key_risks") or [])][:6],
            "change_reason": str(obj.get("change_reason", ""))[:500],
            "tokens_in": usage["tokens_in"],
            "tokens_out": usage["tokens_out"],
            "cost": cost,
            "raw": content[:20000],
            "elapsed": round(time.time() - started, 2),
            "prompt_chars": len(prompt),
        }
        BUS.info(f"LLM 决策完成 {profile} @ {as_of}",
                 tokens_in=usage["tokens_in"], tokens_out=usage["tokens_out"],
                 cost=f"¥{cost:.4f}", elapsed=result["elapsed"])
        return result

    def _estimate_cost(self, prompt: str) -> float:
        t_in = len(prompt) // 2
        return self._cost(t_in, 2500)

    def probe(self) -> tuple[bool, str]:
        """设置页「测试连接」。"""
        if not self.key():
            return False, "未配置 API Key"
        url = (self.llm.get("base_url") or "https://api.deepseek.com").rstrip("/") + "/models"
        try:
            req = urllib.request.Request(url, headers={"Authorization": f"Bearer {self.key()}"})
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
            models = [m.get("id") for m in data.get("data", [])]
            return True, f"连接正常，可用模型：{', '.join(models[:6]) or '未知'}"
        except Exception as exc:  # noqa: BLE001
            return False, f"连接失败：{exc}"
