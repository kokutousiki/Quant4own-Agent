# 券商账户接口（Broker API）

本程序把"券商账户"抽象成一个只有 5 个端点的 HTTP 协议。任何能提供这 5 个接口的网关
（本仓库自带的 miniQMT 桥、券商自己的 REST、你写的撮合服务）都能被当作实盘通道使用。

- 代码：`quant/broker/http_api.py`（客户端）、`tools/qmt_bridge.py`（miniQMT 服务端实现）
- 配置：`设置 → 账户与执行通道 → HTTP 桥接`

---

## 1. 连接方式

| 通道 | 适用 | 配置项 |
|---|---|---|
| `qmt` | QMT 与本程序**同机** | QMT 路径 + 资金账号 |
| `http` | QMT 在**另一台机器**、或自建网关 | 桥接地址 + token |
| `manual` | 没有 QMT | 无（生成清单人工下单） |
| `paper` | 只想看流程 | 无 |

三种通道共享同一套账本与风控，切换只改配置，不动策略。

---

## 2. 协议

所有请求/响应都是 JSON，字符集 UTF-8。
如果配置了 token，请求头必须带 `Authorization: Bearer <token>`。

### GET /health

```json
{"ok": true, "broker": "qmt", "message": "qmt 桥接就绪"}
```

`ok=false` 或 HTTP 非 200 视为通道不可用，界面会显示为"未连接"。

### GET /account?profile=steady

```json
{
  "ok": true,
  "cash": 20461.90,          // 可用资金
  "available": 20461.90,
  "market_value": 29528.10,  // 持仓市值
  "total": 49990.00,         // 总资产
  "positions": [
    {"code": "510300", "name": "沪深300ETF", "shares": 3700,
     "available": 3700, "cost": 3.960, "last": 3.959, "market_value": 14648.3}
  ]
}
```

`shares` 是总持仓，`available` 是可卖（T+1 后等于总持仓）。
程序用这份快照和本地账本对账，差异会显示在「持仓 → 券商账户 → 对账」。

### POST /order

```json
{"code": "510300", "side": "buy", "shares": 100, "price": 3.959,
 "client_id": "2026-11-26:steady:510300:buy", "profile": "steady", "as_of": "2026-11-26"}
```

响应：

```json
{"ok": true, "status": "submitted", "order_id": "10023",
 "filled_shares": 0, "price": 3.959, "fee": 0, "message": "已报单 QMT#10023"}
```

- `status` 取值：`submitted`（已报待成交）/ `filled`（立即成交）/ `rejected`
- `client_id` 用于幂等：同一个 client_id 重复提交，网关应只受理一次
- `price` 传 0 表示用市价

### POST /cancel

```json
{"order_id": "10023", "client_id": "..."}
```

```json
{"ok": true, "message": "已撤单"}
```

### GET /orders?date=2026-11-26

```json
{"ok": true, "orders": [
  {"order_id": "10023", "code": "510300", "side": "buy",
   "shares": 100, "traded": 100, "price": 3.959, "status": "已成交"}
]}
```

用于人工核对，程序不依赖它。

---

## 3. 自带实现：miniQMT 桥接

### 3.1 准备

1. 券商开通 QMT / miniQMT 权限，装好客户端并**登录**（保持登录）
2. 找到 miniQMT 的数据目录，例如 `D:\国金QMT交易端\userdata_mini`
3. 确认 Python 能 `import xtquant`（QMT 安装目录下有 `xtquant`，可加进 PYTHONPATH）

### 3.2 启动桥接

```bat
python tools\qmt_bridge.py --qmt-path "D:\国金QMT交易端\userdata_mini" --account 你的资金账号
```

输出：

```
[√] QMT 已连接
[√] 监听 http://127.0.0.1:8899
    token = 7Xk2...
```

### 3.3 在程序里连上

`设置 → 账户与执行通道`：

- 执行通道：**HTTP 桥接**
- 桥接地址：`http://127.0.0.1:8899`
- 桥接 Token：上面打印的 token
- 点「测试账户连接」，应显示 `✓ HTTP 桥接 · 现金 ¥… · 持仓 N 只`

保存后，`持仓 → 券商账户` 会显示真实资金；点「以券商为准」可把本地账本对齐到券商。

### 3.4 跨机部署

QMT 只能跑 Windows。如果策略机是另一台机器（或云 Windows 只跑 QMT）：

```bat
python tools\qmt_bridge.py --qmt-path ... --account ... --host 0.0.0.0 --port 8899 --token 一个长口令
```

然后在另一台机器的程序里填 `http://<QMT机器IP>:8899`。
**必须**设 token，并且用防火墙只放行策略机的 IP——这个桥接能直接下单。

### 3.5 纯联调（不需要 QMT）

```bat
python tools\qmt_bridge.py --mock --port 8899 --token demo-token
```

内存假账户，现金 10 万，下单立即按给定价格成交，用来把「下单 → 对账 → 同步」整条链路跑通。

---

## 4. 自己实现网关

只要 5 个端点满足上面的形状即可，语言不限。最小骨架（Python 标准库）：

```python
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json

class H(BaseHTTPRequestHandler):
    def _send(self, code, obj):
        b = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code); self.send_header("Content-Length", str(len(b)))
        self.end_headers(); self.wfile.write(b)

    def do_GET(self):
        if self.path.startswith("/health"):
            return self._send(200, {"ok": True, "message": "ok"})
        if self.path.startswith("/account"):
            return self._send(200, {"ok": True, "cash": 100000, "available": 100000,
                                    "market_value": 0, "total": 100000, "positions": []})

ThreadingHTTPServer(("127.0.0.1", 8899), H).serve_forever()
```

---

## 5. 对账与账本同步

实盘里**券商才是唯一真相**，本地账本是影子账本：

1. 每次下单后，程序把订单记为 `submitted`
2. 「持仓 → 券商账户 → 刷新」拉取真实资金与持仓
3. 若与本地不一致，`对账` 一行会显示 `差异 N 项 · 现金 ±X`
4. 点「以券商为准」用券商快照覆盖本地现金与持仓（历史成交记录保留）

想让它自动做，在 `config.json` 里设：

```json
"broker": {"auto_sync": true}
```

开启后每次 15:05 结算前都会先同步一次券商账户。**建议只在 QMT/HTTP 通道下开启**，
人工通道开启会把手工维护的账本覆盖掉。

---

## 6. 安全清单

- 桥接默认只监听 `127.0.0.1`；对局域网开放前先想清楚谁能下单
- token 至少 16 位随机串，只放在 `config.json`（本机）
- 不要把桥接端口暴露到公网，不要用端口转发
- 程序化交易需按券商要求做报备；下单前用小资金验证一遍成交回报
