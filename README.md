# 跨主机时钟复盘台（Flask）

网关重试日志与下游断连日志来自**不同主机**。本工具让值班员上传带主机名和本地毫秒时刻的
事件日志与往返探测记录，可反复任选两条事件核对先后；基于
**“单程耗时非负 + 每台主机在本次复盘内时钟偏差固定”** 的差分约束模型，结合多跳探测
推算两事件真实时间差范围；范围包含零时提示无法判定严格先后，探测不连通时提示缺证；
补交探测须经校验，校验期间仍可用原记录核查，通过后才合并；出现矛盾时列出相互冲突的
探测并保留原结论。

在此基础上，本版新增 **⑤ 同接口日志配对复盘**：当请求标识（trace/request id）
没传到下游、无法按 ID 串联同一次请求的两侧日志时，值班员从网关转发日志与下游接收
日志中分别挑出**同一接口**的记录（每边最多 12 条），填写单程耗时毫秒范围（含端点），
用**当前生效探测**限定两台主机的共享时钟偏差，求解二分图最大配对数；出现在**所有**
最大配法中的日志对标为「已确认」，其余为「待查」。补交探测生效或生效批次被撤下时
页面按新证据自动重算；对时证据不足或矛盾时清空配对并说明原因。页面提供三个可载入的
配对样例（歧义、矛盾、缺证）。

## 快速启动（Docker Compose，推荐）

```bash
docker compose up --build
# 打开 http://localhost:8000
```

- 镜像内已包含 `samples/` 下的可直接载入样例；Compose 还把宿主机 `./samples` 只读挂载进容器。
- 点击页面上的 **「📦 一键载入内置样例（多跳）」** 即可开始；默认选中的
  `evt-gw-retry-01`（gateway-01 重试）与 `evt-ds-disconnect-01`（downstream-02 断连）
  会自动给出结论：**下游断连严格早于网关重试，真实差 D=T_B−T_A ∈ [−1050, −930] ms**。
- 页面⑤区提供三个一键补交样例：
  - `supplement_ok`：直连紧区间探测，校验通过后范围收紧到 `[−1010, −988] ms`；
  - `supplement_bad`：与原两跳记录矛盾，校验拦截并列出冲突探测；
  - `supplement_invalid`：单条探测区间为空的非法记录。

### 同接口日志配对（⑤区）

- 点击 **「📦 载入配对样例（歧义 + 证据变化）」**（样例键 `pairing`）：
  12 条 `POST /api/pay` 日志（网关 `gateway-01` 6 条转发、下游 `downstream-02` 6 条接收）
  + 与主样例相同的两跳探测，默认耗时范围 `[0, 250] ms`，载入后自动计算：
  **最多配 4 对，仅 2 对锚点已确认**（`log-gw-pay-fwd-01↔log-ds-pay-recv-01`、
  `…-02↔…-02`）；`fwd-03/04` 与 `recv-03/04` 构成 K2,2 歧义块（两种最大配法），
  窗口外 4 条噪声日志无候选，全部标为待查。
- 到⑥区提交并「执行校验」`supplement_ok`（直连紧区间 `δ∈[118,140]`）：
  ⑤区自动重算，歧义块两条交叉边被剔除，**4 对全部已确认**；
  在批次卡片点 **「撤下」**（新增状态 `withdrawn`，退出有效证据，可「重新生效」）：
  ⑤区立即按两跳宽证据 `[60,180]` 重算，回到 2 对确认。
- 另有 **「⚠️ 矛盾证据样例」**（`pairing_conflict`，基线路径含负环）与
  **「🧭 缺证样例」**（`pairing_noprobe`，无探测）：两种情况下配对被清空并展示原因。
- 也可在⑤区手动勾选任意两侧日志（每边 ≤ 12）、修改耗时范围后点「计算最大配对」；
  勾选/范围变化在已武装后会自动重算。

端口可用 `PORT=8080 docker compose up --build` 覆盖；生产环境请设置
`FLASK_SECRET_KEY`。

## 本地直接运行（无 Docker）

```bash
python3 -m pip install -r requirements.txt   # 或 pip install --target .vendor -r requirements.txt
python3 -m gunicorn -w 1 --threads 8 -b 0.0.0.0:8000 app:app
# 开发态也可：python3 -c "from app import app; app.run(host='0.0.0.0', port=8000)"
```

> 工作区保存在进程内存中（按浏览器会话/`X-Workspace-Id` 隔离），因此 Compose/Gunicorn
> 固定使用 **1 个 worker**；重启进程后重新载入样例或上传即可。

## 自测

```bash
bash scripts/selftest.sh          # 47 项 unittest（求解器 + Flask API + 配对求解/流程）
bash scripts/e2e_smoke.sh         # 对已启动的服务做 63 项 curl/jq 端到端断言
```

`selftest.sh` 会自动重新生成全部样例（含 `pairing*.json`），并自动把 `$ROOT/.vendor`
或 `/tmp/pyvendor` 加入 `PYTHONPATH`（沙箱中用 `pip install --target` 准备依赖时）。

配对功能另有一份 jsdom 真实 DOM 交互断言（35 项，沙箱中临时安装 jsdom 24 后运行，
脚本不在仓库内），覆盖：载入配对样例自动求解、确认/待查渲染、SVG 连线、接口过滤、
页面内提交/校验一致补交后收紧、页面内撤下后回退、矛盾/缺证样例清空、手动取消勾选重算，
且无未捕获页面错误。

## 数据格式

所有时刻为**本地毫秒整数**（epoch ms 或相对毫秒均可，差值不受基准影响）。

### 事件日志（JSON 数组，或合并包中的 `events`）

```json
[
  {
    "id": "evt-gw-retry-01",
    "host": "gateway-01",
    "ts_ms": 1730000015120,
    "type": "gateway_retry",
    "message": "POST /api/pay 第 2 次重试"
  }
]
```

`id` 缺失会自动编号并给出提示；`host`/`ts_ms` 缺失或不可解析的条目会被跳过并在页面提示。
字段名兼容 `event_id / hostname / timestamp_ms / time_ms` 等别名。

### 往返探测记录（JSON 数组，或合并包中的 `probes`）

每条探测记录请求与应答在两端的**四个时刻**：

| 字段 | 含义 | 所在时钟 |
|---|---|---|
| `src_host` | 发起端主机（请求发出、应答接收） | — |
| `dst_host` | 应答端主机（请求接收、应答发出） | — |
| `t_req_send_src` (`s_a`) | 请求在 src 发出 | src 本地钟 |
| `t_req_recv_dst` (`r_b`) | 请求在 dst 收到 | dst 本地钟 |
| `t_resp_send_dst` (`s_b`) | 应答在 dst 发出 | dst 本地钟 |
| `t_resp_recv_src` (`r_a`) | 应答在 src 收到 | src 本地钟 |

```json
[
  {
    "id": "probe-gw-relay-01",
    "src_host": "gateway-01",
    "dst_host": "mesh-relay-03",
    "t_req_send_src": 1730000010120,
    "t_req_recv_dst": 1730000009990,
    "t_resp_send_dst": 1730000009995,
    "t_resp_recv_src": 1730000010200
  }
]
```

也接受 `src/dst`、`source_host/destination_host`、`t1..t4` 以及
`{"a": {"host": ..., "req_send_ms": ..., "resp_recv_ms": ...}, "b": {...}}` 嵌套写法。

合并包：`{"name": "...", "events": [...], "probes": [...]}`，可在页面直接上传或拖入。

### 配对日志（JSON 数组，或合并包中的 `logs`）

配对功能使用独立的结构化日志（与 `events` 并存于同一工作区），每条描述一次接口的
转发或接收：

```json
{
  "id": "log-gw-pay-fwd-01",
  "host": "gateway-01",
  "ts_ms": 1730000080100,
  "interface": "POST /api/pay",
  "direction": "forward",
  "type": "gateway_forward",
  "message": "网关把 POST /api/pay 转发给 payment-svc"
}
```

- `direction`（兼容 `side/role/kind/log_type/...`）：`forward`（网关转发，
  也接受 `gateway_forward / send / 转发 / 网关转发` 等写法）或 `receive`
  （下游接收，兼容 `downstream_receive / recv / 接收 / 下游接收` 等）。
- `interface`（兼容 `path/endpoint/api/route/uri/url/...`）：两侧必须是**同一接口**，
  页面按方向分组展示；缺失会给出提示但不阻止选择。
- `ts_ms` 为该日志所在主机的本地毫秒整数，别名与事件相同。
- 合并包还支持 `{"forward_logs": [...], "receive_logs": [...]}` 分侧数组
  （自动补方向），以及 `pairing_defaults`：
  `{"forward_ids": [...], "receive_ids": [...], "latency_low": 0, "latency_high": 250}`，
  页面载入该样例后自动应用选择并求解。

内置配对样例键：`pairing`（歧义 + 证据变化主样例）、`pairing_conflict`
（生效探测含负环）、`pairing_noprobe`（两侧无探测连通）。

## 推算原理

设主机 `h` 的固定偏差为 `o_h`（`本地时刻 = 真实时刻 + o_h`）。对探测
`a=src, b=dst`，两段单程时延 `d_ab, d_ba ≥ 0`：

```
r_b - s_a = d_ab + (o_b - o_a)  ⇒  o_b - o_a ≤ U := r_b - s_a
r_a - s_b = d_ba - (o_b - o_a)  ⇒  o_b - o_a ≥ L := s_b - r_a
```

每条探测转化为两条差分约束边：`a→b` 权 `U`、`b→a` 权 `-L`。多跳路径即约束图上的
最短路：对事件主机 `i,j`，`X = o_j - o_i` 的可行范围为

```
lo = -dist(j → i)，hi = dist(i → j)
```

事件 A（主机 i，本地 `t_A`）与 B（主机 j，本地 `t_B`）的真实差
`D = T_B - T_A = (t_B - t_A) - X`，故

```
D ∈ [ (t_B - t_A) - hi, (t_B - t_A) - lo ]
```

判定：

- `D 下界 > 0` → **B 严格晚于 A**；`D 上界 < 0` → **B 严格早于 A**；
- 区间包含 `0`（含端点）→ **无法判定严格先后**；
- `i,j` 间任一方向无路径 → **探测不连通，提示缺证**（同主机事件偏差抵消，可直接比较）；
- 约束图存在负环 → **记录矛盾**：Bellman-Ford 抽取负环边与涉及的探测，并用留一法标出
  移除后可消除矛盾的探测，页面列出冲突清单。

## 日志配对原理（⑤区）

配对复用同一套探测约束。对所选转发侧唯一主机 G 与接收侧唯一主机 D，先由有效探测求
`δ = o_D − o_G` 的可行区间 `S=[s_lo, s_hi]`（即 `evaluate_pair` 的
`offset_diff_range`；同主机为 `[0,0]`；矛盾/不连通分别返回 `conflict` /
`missing_evidence`）。对候选日志对 `(f,r)`，令 `Δ = t_r − t_f`：

```
ℓ = T_r − T_f = (t_r − o_D) − (t_f − o_G) = Δ − δ
ℓ 的换算区间 = [Δ − s_hi, Δ − s_lo]
```

该对成为二分图候选边当且仅当换算区间与值班员填写的单程范围 `R=[L,U]`
**相交（端点含）**：

```
max(Δ−s_hi, L) ≤ min(Δ−s_lo, U)
等价于存在 δ ∈ S 使 L ≤ Δ−δ ≤ U，即
max(s_lo, Δ−U) ≤ min(s_hi, Δ−L)
```

随后在候选二分图上求最大基数匹配（Kuhn 增广路，ID 排序保证确定性），
`M = 最大匹配数` 即「最多能配几对」。对每条候选边 `e` 做删边测试：
`e` 出现在**所有**最大匹配中 ⇔ 删除 `e` 后最大匹配数 `< M`（恰为 `M−1`）；
这些边即「已确认」对，与它们相连的日志标 `confirmed`，其余被选日志标 `pending`。
响应同时返回一个确定性最大配法（Kuhn 结果）、每条边的换算区间/可行 δ 交集、
以及该配法各边所需 δ 窗口的公共交集（为空说明该具体配法不能由单一共享 δ 解释，
正是歧义信号）。每侧选择上限 12 条在前后端同时强制。

证据集合 = 原记录 + 所有 `verified` 且未 `withdrawn` 的补交批次；
`withdraw` 把已生效批次置为 `withdrawn`（保留记录、退出证据），
`reactivate` 重新做全局一致性校验后恢复 `verified`。工作区任何变化后，
已武装的配对面板都会用当前选择与范围自动重算。

## 补交校验状态机

```
上传补交 probes → pending（不参与推算；核对仍用 原记录 + 已通过批次）
                      │  点击「执行校验」
                      ├─ 结构/全局一致 → verified（并入有效记录，之后核对用合并记录）
                      └─ 矛盾/非法     → rejected（列出冲突探测；有效记录不变，原结论保留）
```

## HTTP API 一览

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/` | 复盘页 |
| GET | `/api/health` | 健康检查 |
| GET | `/api/samples` / `/api/samples/<key>` | 样例清单 / 样例内容 |
| POST | `/api/workspace/load` | JSON 建工作区，body 为合并包或 `{"sample":"incident"}` |
| POST | `/api/workspace/upload` | multipart：`bundle` 或 `events`+`probes` 文件 |
| GET | `/api/state` | 当前工作区（cookie 会话或 `X-Workspace-Id`） |
| POST | `/api/check` | `{event_a, event_b}` → 有效记录结论 + `base_result` 原记录锚点 |
| POST | `/api/pairing/solve` | `{forward_ids[], receive_ids[], latency_low, latency_high}` → 配对结果（`status=ok/conflict/missing_evidence/multiple_hosts`、`max_pairs`、`confirmed_pairs`、`matching`、`edges`、`logs`、`skew_range_ms`）；每侧 ≤12 条，非法输入 400 |
| POST | `/api/supplements` | JSON `{probes}`/`{sample}` 或 multipart `probes` 文件 → pending 批次 |
| POST | `/api/supplements/<id>/verify` | 执行校验，通过则合并，失败返回冲突 |
| POST | `/api/supplements/<id>/discard` | 丢弃批次（删除记录） |
| POST | `/api/supplements/<id>/withdraw` | 撤下已生效批次（置 `withdrawn`，退出有效证据，可重算） |
| POST | `/api/supplements/<id>/reactivate` | 重新生效被撤批次（重新一致性校验，矛盾则保持撤下） |

## 目录结构

```
app/
  __init__.py      # Flask 工厂 + gunicorn 入口 app:app
  api.py           # HTTP 路由与工作区装配（含 /api/pairing/solve、撤下/重新生效）
  solver.py        # 解析、差分约束/最短路、负环冲突定位、事件对推算
  pairing.py       # 配对日志解析/方向归一、共享偏差区间、二分图最大匹配、
                   #   删边法求所有最大配法强制边（已确认/待查）与证据清空结果
  store.py         # 工作区与补交批次状态机（pending/verified/rejected/withdrawn）
  templates/index.html
  static/app.js, styles.css
samples/           # incident 主样例 + 3 个补交样例 + pairing/pairing_conflict/pairing_noprobe
                   #   （均由 scripts/build_sample.py 按物理模型生成，数值可复算）
tests/             # 47 项 unittest（test_solver 16 / test_api 11 / test_pairing 20）
scripts/           # build_sample.py / selftest.sh / e2e_smoke.sh（63 项端到端断言）
Dockerfile, docker-compose.yml, requirements.txt, .dockerignore, .gitignore
README.md, DELIVERY.md
```
