# 5s

Wego 航班查询客户端：Node.js 运行已提取的业务标识逻辑，Python 维护当前会话并请求初始化、创建搜索和航班结果接口。

本仓库只包含已验证查询路径所需的代码。不包含采集日志、历史 Cookie/令牌、航班响应、虚拟环境或未完成的挑战运行时。

## 环境

- Python 3.10 或更新版本（验证环境：3.11）
- Node.js 24，且 `node` 位于 PATH 中
- `curl_cffi==0.17.0`

Node 仅使用内置模块，无需安装 npm 依赖。

## 安装与运行

Windows PowerShell：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe test.py --origin ICT --destination CAI --outbound 2026-12-11 --inbound 2026-12-26 --proxy http://127.0.0.1:10090 --tls-profile firefox155 --skip-challenge --limit 3
```

将日期、航线及代理地址替换成自己的有效配置。程序不会自动启动代理、切换节点或使用历史会话。Linux/macOS 的 Python 路径为 `.venv/bin/python`。

当前查询为往返、1 成人、经济舱、USD。`--limit` 只限制控制台展示数量；JSON 文件保存本轮收到的全部可关联行程。

`--skip-challenge` 只跳过页面挑战运行时，Node 业务参数生成仍执行。本仓库未附带完整 Cloudflare/Turnstile 挑战实现，运行时请保留该参数。

## 输出与范围

- `live/flight_results.json`：本轮查询状态、行程、航段和报价。
- `live/requests.json`：本轮请求摘要。
- `live/business.proxylog.jsonl`：Node 业务运行日志。

输出文件每次运行覆盖，且全部被 Git 忽略。`success=true` 表示当前新搜索已返回可关联的行程和报价；`search_completed=false` 表示结果仍是首批，不能当作完整搜索或全市场最低价。

已验证在指定代理与 `firefox155` 兼容配置下取得实时结果。页面仍可能显示挑战，这不代表完整挑战链已通过。传输配置也不代表精确复刻采集环境的 Firefox 161；可用性取决于当前网络和服务端状态。

## 文件

- `test.py`：HTTP 会话、Node 调用、搜索轮询和结果整理。
- `runtime/business.code.js`：当前客户端、会话、分组及 Genzo 标识逻辑。
- `assets/rtproxy.js`：项目本地代理观察和日志基础文件。
- `requirements.txt`：Python 依赖。

业务运行时通过 `test.py` 启动；Python 会先创建所需的 `live/` 目录。代码不读取本地采集包来生成参数或模拟成功响应。
