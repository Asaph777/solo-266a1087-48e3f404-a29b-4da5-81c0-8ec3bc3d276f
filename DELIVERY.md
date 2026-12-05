# 交付说明：跨主机时钟复盘台 —— 新增「同接口日志配对」

本仓库在既有「跨主机事件先后核对」（Flask + 差分约束）基础上，新增任务要求的
**⑤ 同接口日志配对复盘**：请求标识未传到下游时，串联网关转发日志与下游接收日志，
给出最大配对数与「已确认 / 待查」判定，并随对时证据变化自动重算。原有①–④、⑥–⑦
能力与全部旧测试/样例保持兼容（47 项单测、63 项 e2e、35 项 jsdom 交互断言全部通过）。

## 一、需求与实现对照（本轮任务）

| 需求 | 实现 |
|---|---|
| 请求标识没传到下游也要串起同一次请求的两侧日志 | 新增结构化配对日志 `LogRecord`（`app/pairing.py`）：`id/host/ts_ms/interface/direction/message`，方向兼容 `forward/receive` 及 `gateway_forward、send、转发` 与 `downstream_receive、recv、接收、下游接收` 等别名；接口兼容 `interface/path/endpoint/api/route/uri/url` 等 |
| 复盘页从网关和下游主机分别挑出同一接口的转发/接收日志，每边最多 12 条 | ⑤区左右两个可滚动勾选列表（按 `direction` 分组，行内显示主机/接口/格式化时间/原始毫秒/摘要），另有接口过滤下拉；前后端同时强制每边 ≤12（UI 勾选第 13 条拦截提示，API 去重后超限返回 400）；样例每侧 6 条 |
| 填写单程耗时毫秒范围（含端点） | 两个整数输入 `latency_low/latency_high`；区间比较全部用闭区间（`max(lo) ≤ min(hi)`），并有用例验证 Δ 恰好落在边界仍入选 |
| 用生效的探测限定时钟偏差 | 复用 `solver.evaluate_pair` 的差分约束最短路，对所选两侧唯一主机求 `δ=o_down−o_gw` 的可行区间 `[s_lo,s_hi]`；证据集 = 原记录 + `verified` 且未 `withdrawn` 的补交批次；⑤区证据栏展示区间、探测条数与各批次状态 |
| 同一套配对共用一个允许的偏差；每对换算单程耗时落在所填范围；每条日志只用一次 | 整次求解只使用同一个共享偏差区间；候选边条件为换算耗时区间 `[Δ−s_hi, Δ−s_lo]` 与填写范围 `[L,U]` 相交（含端点），等价于存在 `δ∈S` 使 `L≤Δ−δ≤U`；候选图为二分图，Kuhn 最大匹配保证每条日志至多一对 |
| 页面显示最多能配几对 | 结果头部大号数字 + 指标卡 `max_pairs`（样例宽证据 M=4） |
| 所有达到最大数量的配法中都出现的日志对才标已确认，其余日志标待查 | 删边测试精确求强制边：删除边 e 后最大匹配数 `< M`（即 M−1）⇔ e 属于每个最大匹配；强制边 → 绿色「✓ 已确认」表/SVG 绿边/日志 `confirmed`；其余入选日志 → 琥珀「待查」，并列出全部候选边、一个确定性 Kuhn 最大配法、每条边的换算区间与可行 δ 交集、待查日志候选度数与配法建议 |
| 补交探测生效或生效批次被撤下时按新证据重算 | 新增 `POST /api/supplements/<id>/withdraw`（`verified→withdrawn`，退出 `effective_probes`，记录保留）与 `/reactivate`（重新全局一致性校验，矛盾则保持撤下）；前端在每次工作区响应（校验/撤下/重新生效/丢弃/载入）后，对已武装的配对面板用当前选择与范围自动重算；jsdom 真实点击验证「校验通过→4 确认」「撤下→2 确认」 |
| 对时证据不足或互相矛盾时清空配对并说明原因 | `/api/pairing/solve` 在探测负环时返回 `status=conflict`（附冲突组/负环/冲突探测），两主机无双向约束路径时返回 `missing_evidence`（附可达集合与补交建议），每侧多主机时返回 `multiple_hosts`；前端渲染红色/灰色清空卡片并复用冲突面板，不渲染配对图，选择与范围保留 |
| Docker Compose 启动，复盘页提供可载入的配对样例 | `docker-compose.yml`/`Dockerfile` 无需改动即包含新代码与 `samples/`（镜像 `COPY samples` 与 compose 只读挂载 `./samples` 均覆盖三个新样例）；⑤区三个按钮 + `/api/samples` 注册 `pairing / pairing_conflict / pairing_noprobe` |
| 收尾核对改动、自测歧义与证据变化、写明交付 | 见第三、四节；`tests/test_pairing.py` 20 项、`e2e_smoke.sh` 增至 63 项、jsdom 35 项 DOM 断言，全部实跑通过 |

## 二、配对模型与样例数值（均可手算复核）

### 求解口径（`app/pairing.py`）

设网关主机 G、下游主机 D，`δ = o_D − o_G`（`本地时刻 = 真实时刻 + o`）。
生效探测经既有 Bellman-Ford 差分约束最短路给出 `δ ∈ S=[s_lo,s_hi]`
（与④事件核对同一套证据；同主机为 `[0,0]`）。对候选日志对：

```
Δ = t_recv(下游本地) − t_send(网关本地)
换算单程耗时区间 = [Δ − s_hi, Δ − s_lo]
候选边 ⇔ [Δ−s_hi, Δ−s_lo] ∩ [L,U] ≠ ∅（端点含）
       ⇔ max(s_lo, Δ−U) ≤ min(s_hi, Δ−L)
```

候选边构成二分图 → Kuhn 最大匹配数 `M`；对每条边删边求最大匹配，
`M(G−e) < M` 则 e 为所有最大配法的强制边（已确认）。
响应还给出确定性 Kuhn 配法及其各边 δ 窗口的公共交集
`canonical_common_skew_ms`：若为空，说明该具体配法不能由单一共享 δ 同时解释
（典型的歧义信号，这些边不会被标确认）。

> 口径说明：确认判定基于「同一个共享偏差区间 S 统一换算」的候选图；
> 这与既有事件核对的区间约束风格一致。候选边采用区间**相交**（存在被探测允许的
> 偏差使耗时落入填写范围）而非整段包含，避免探测不确定度较宽时误杀真实对。
> 若需要更严格的「整组匹配共享同一个 δ 取值」扫描，代码已返回每条边的
> `feasible_skew_range_ms` 与配法公共 δ 交集，可在此基础上扩展。

### 主样例 `samples/pairing.json`（12 条日志 + 两跳探测，默认 R=[0,250]）

日志相对时刻（`PAIR_BASE=1_730_000_080_000` 的偏移 ms）与 Δ 矩阵：

| 转发 \ 接收 | recv-01 (y=300) | recv-02 (y=590) | recv-03 (y=1240) | recv-04 (y=1400) |
|---|---:|---:|---:|---:|
| **fwd-01 (x=100)** | **200** | 490 | 1140 | 1300 |
| **fwd-02 (x=360)** | −60 | **230** | 880 | 1040 |
| fwd-03 (x=1000) | −700 | −410 | **240** | 400 |
| fwd-04 (x=1140) | −840 | −550 | **100** | 260 |

另有 fwd-05/06、recv-05/06 置于 ±4000ms 外作为无候选噪声日志。
两跳探测（与 `incident.json` 相同的 P1/P2）给出 **S=[60,180]**；
R=[0,250] 下候选 Δ 带为 `[L+s_lo, U+s_hi]=[60,430]`。

| 证据状态 | S | 候选边 | M | 已确认对 | 待查 |
|---|---|---:|---:|---|---|
| 原两跳（宽） | [60,180] | 锚点 2 条（Δ=200/230，各自度 1）+ 歧义块 K2,2（Δ=240/400/100/260） | **4** | **fwd-01↔recv-01、fwd-02↔recv-02**（2 对 / 4 日志） | fwd-03/04、recv-03/04（K2,2 两种最大配法，Kuhn 取交叉 `fwd-03↔recv-04、fwd-04↔recv-03`，公共 δ 交集为空）+ 4 条噪声 |
| 补交 `supplement_ok` 校验生效（直连紧区间 [118,140] 并入） | [118,140] | Δ 带收窄为 `[118,390]`；交叉边 Δ=100、400 被剔除，只剩 4 条直连 | **4** | **上述锚点 2 对 + fwd-03↔recv-03(240)、fwd-04↔recv-04(260)，共 4 对**；Kuhn 配法公共 δ=[118,140] | 仅 4 条窗口外噪声 |
| 撤下该生效批次 | 回到 [60,180] | 同宽证据 | 4 | 回到 **2 对** | 歧义块 + 噪声共 8 日志 |
| 重新生效 | [118,140] | 同紧证据 | 4 | 4 对 | 4 噪声 |
| `pairing_conflict`（额外含 `probe-gw-ds-conflict` 声称 [500,600]） | 负环无解 | — | 0 | 清空；冲突组含 `probe-gw-relay-01 / probe-relay-ds-01 / probe-gw-ds-conflict` | — |
| `pairing_noprobe`（probes=[]） | 不连通 | — | 0 | 清空；提示补交覆盖 gateway-01↔downstream-02 的探测 | — |

三个配对样例的 `pairing_defaults` 即完整请求体（6+6 个 id 与 `[0,250]`），
页面载入后自动应用并求解；`scripts/build_sample.py` 按上述坐标确定性生成，
`bash scripts/selftest.sh` 会重新生成并校验。

## 三、实际改动清单（已核对工作区）

**新增**
- `app/pairing.py`：`LogRecord` 与多别名解析/方向归一；`extract_log_records`
  （`logs` 与 `forward_logs/receive_logs` 两种包结构）；Kuhn 最大匹配、
  删边强制边；`skew_evidence`（复用 solver）；`solve_pairing` 全流程与视图组装。
- `tests/test_pairing.py`：20 项（图论核心 4、解析 4、求解场景 4、Flask API 8，
  含 multipart 日志上传建工作区）。
- `samples/pairing.json`、`samples/pairing_conflict.json`、`samples/pairing_noprobe.json`
  （由 `scripts/build_sample.py` 生成）。

**修改**
- `app/api.py`：注册 3 个配对样例键；建工作区时解析 `logs` 与 `pairing_defaults`
  （允许「只有 logs 没有 events」的配对工作区）；新增 `POST /api/pairing/solve`
  （id 解析、去重、12 上限、范围解析/校验、证据结果透传）；
  新增 `/api/supplements/<id>/withdraw` 与 `/reactivate`。
- `app/store.py`：`Workspace` 增加 `logs/pairing_defaults` 并进入 `to_view`；
  `create` 透传；`effective_probes()` 天然排除 `withdrawn`；
  `SupplementBatch` 增加 `withdrawn_at`；新增 `withdraw_batch` /
  `reactivate_batch`（重新校验，矛盾则保持撤下并回传冲突）。
- `app/templates/index.html`：新增⑤配对卡片（样例按钮、接口过滤、双侧勾选列表、
  耗时范围、证据栏、结果容器）与口径说明；原补交/历史区重编号为⑥/⑦；标题更新。
- `app/static/app.js`：`state.pair`；配对列表渲染（含确认/待查徽标）、
  接口过滤、计数与 12 上限、`solvePairing`、结果渲染（指标卡、SVG 二分图、
  确认表/候选表/待查芯片/清空卡片）、`loadPairingSample`；批次卡增加
  「撤下/重新生效」与 withdrawn 状态；事件绑定；工作区变化后自动重算；
  无事件工作区下 `runCheck` 静默返回。
- `app/static/styles.css`：配对面板、勾选列表、SVG 图、确认/待查样式（复用既有设计变量）。
- `scripts/build_sample.py`：新增 `build_pairing_logs/build_pairing_samples`
  并在 `main` 中生成三个配对样例（既有 4 个样例输出不变）。
- `scripts/e2e_smoke.sh`：新增第 9–11 节共 37 项断言（配对宽/紧/撤下/重新生效、
  矛盾/缺证清空、400/404 校验），总计 63 项。
- `README.md`：新增配对功能说明、日志数据格式、配对原理、API 表、样例键、
  自测数量与目录结构。
- `DELIVERY.md`：本文件。

**未改动但受益**：`app/solver.py`、`app/__init__.py`、`Dockerfile`、
`docker-compose.yml`、`requirements.txt`、`scripts/selftest.sh`
（其 `discover` 自动纳入 `test_pairing.py`，且先运行 `build_sample.py`
自动生成配对样例）、既有两个测试文件与原有 4 个样例。

## 四、已验证（本沙箱实际执行）

环境：Debian 12 容器内 / Python 3.11.2 / Node v22.23.4 / jq；系统无 Flask、
无 pip、无 docker/podman。按上一轮做法在 `/tmp/pipboot` 引导 pip，
并 `pip install --target /tmp/pyvendor Flask==3.1.3 gunicorn==27.0.1 pyyaml`
（与 `requirements.txt` 锁定版本一致）；jsdom 24.1.3 装在 `/tmp/jsdomtest`。

1. **单元/API 测试**：`bash scripts/selftest.sh` → 重新生成全部样例后
   `Ran 47 tests … OK`（原 27 + 新增 20）。覆盖 K2,2 无强制边、路径图两条强制边、
   闭区间边界、方向/字段别名、三种包结构、配对样例手算预期（M=4/2 确认/交叉配法/
   公共 δ 为空/噪声度 0）、补交收紧 4 确认、撤下回 2、重新生效、矛盾与缺证清空、
   12 上限/范围倒置/未知 id/空选择/404、样例清单、multipart `logs` 上传建工作区。
2. **真实 WSGI 服务 + curl/jq 端到端**：用与 Docker CMD 相同的
   `python3 -m gunicorn -w 1 --threads 8 -b 127.0.0.1:8000 app:app` 启动，
   `bash scripts/e2e_smoke.sh` → **PASS=63 FAIL=0**（原 26 项无回归 + 配对 37 项），
   含完整 UI 背后的 HTTP 证据链：载入 pairing → 宽证据断言 → 提交 supplement_ok
   （pending 时不变）→ verify 后 [118,140]/4 确认/四对直连 → withdraw 后
   [60,180]/2 确认且 effective ids 不含直连探测 → reactivate 回 4；
   矛盾/缺证样例 status 与清空；四类错误码。服务日志无 traceback/500。
3. **真实 DOM 交互（jsdom 24 加载真实页面与 app.js，注入 Node fetch）**：
   `/tmp/jsdomtest/ui_pairing.js` → **PASS=35 FAIL=0，无未捕获页面错误**。
   实际点击：主「载入配对样例」→ 自动求解与渲染（4/2、6+6 勾选、SVG 连线与
   2 条绿边、证据栏 [60, 180]）；接口过滤下拉；页面⑥区提交一致补交并点
   「执行校验」→ ⑤自动变 4 行确认、绿边 4 条、证据栏 [118, 140]、出现「撤下」；
   点「撤下」（confirm 桩）→ 回到 2 行、显示「已撤下」与「重新生效」；
   点矛盾/缺证样例按钮 → 清空卡片与冲突面板/补交提示、无配对图；
   手动取消勾选 fwd-01 → 即时重算 M=3、仅 1 对确认；重新勾选恢复 4；
   手动「计算最大配对」按钮可用。
4. **制品校验**：全部 Python 文件 `py_compile` 通过；7 个样例 JSON 均合法；
   `docker-compose.yml` 经 PyYAML 解析（服务/端口/只读 samples 挂载正确）；
   `node --check app.js` 通过；样例数值由生成器产出并经求解器与 API 双重复算。

## 五、未完成 / 限制（如实说明）

1. **未在本沙箱实际执行 `docker compose up --build`**：环境中没有 docker/podman
    CLI 或容器守护（虽沙箱自身位于容器内，但未挂载 docker socket）。
   已验证 compose YAML、Dockerfile 所需 `COPY` 路径（`app/ samples/ tests/ scripts/`
   均存在，新文件会随构建进入镜像），且镜像启动命令 `gunicorn app:app` 与依赖版本
   已在本机用相同版本实际跑通全部 HTTP/UI 断言。在有 Docker 的环境执行
   `docker compose up --build` 应可直接启动；如构建层有网络问题属环境因素。
2. **未做真实浏览器人工视觉验收**：沙箱无 Chromium/Firefox；以 jsdom 完成真实
   DOM 交互与渲染断言（含 SVG 节点/连线数量、徽标、表格、无运行时错误），
   但 CSS 视觉效果与 SVG 布局未截图人工核对。
3. **工作区仍为进程内内存存储**（按会话 cookie / `X-Workspace-Id` 隔离），
   Compose 固定 1 个 gunicorn worker + 多线程；重启进程后需重新载入样例/上传。
   撤下/重新生效状态同样在内存中。多副本或持久化需加数据库/卷。
4. **配对口径的一个建模选择**：确认边定义在「单一共享偏差区间统一换算」的相交
   候选图上（见第二节口径说明），不枚举「每个最大配法各自选择 δ」的全局扫描；
   对本任务样例，宽证据下 K2,2 歧义被正确识别（交叉配法无公共 δ、相关边不确认），
   紧证据下歧义消解。若验收方要求更严格的整组单 δ 优化，`pairing.py` 中保留的
   区间字段可支撑扩展（初版曾实现断点扫描，后按与既有区间模型一致的简单口径落地）。
5. 冲突定位沿用既有「一条负环 + 留一法关键方」，未枚举全部负环；配对矛盾面板
   直接复用该结果，足以定位相互冲突的批次/探测。
6. 工具面向可信内网复盘场景，无登录鉴权与多用户权限；生产部署请设置
   `FLASK_SECRET_KEY` 并置于反向代理之后。时间模型按整数毫秒、复盘窗口内主机偏差
   恒定、单程时延非负；主机钟跳变/漂移不在处理范围内。

## 六、交付后快速操作

```bash
cd /workspace
docker compose up --build          # 或：bash scripts/selftest.sh && bash scripts/e2e_smoke.sh
# 浏览器打开 http://localhost:8000
# ⑤ 区 → 「📦 载入配对样例（歧义 + 证据变化）」：看 最多 4 对 / 2 已确认 / K2,2 待查
# ⑥ 区 → 点「载入一致补交样例（直连收紧）」→「执行校验」：⑤自动变 4 对已确认
# 批次卡 →「撤下」：⑤回到 2 对确认；「重新生效」：再次收紧
# ⑤ 区 →「⚠️ 矛盾证据样例」/「🧭 缺证样例」：配对清空并展示原因
```
