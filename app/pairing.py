"""同接口两侧日志配对求解（请求标识未传到下游时的复盘能力）。

场景
----
网关（gateway 主机）把某个接口（如 ``POST /api/pay``）的请求转发给下游
（downstream 主机），但请求标识没有随请求传到下游，无法按 ID 直接串联。
值班员在复盘页从两侧分别挑出同一接口的转发日志与接收日志（每边至多 12 条），
填写预期单程耗时范围 ``[L, U]``（毫秒，含端点），并要求：

1. 用**当前生效探测**（原记录 + 已生效且未撤下的补交批次）限定两台主机
   之间的时钟偏差差 ``δ = o_down − o_gateway`` 的可行区间 ``S=[s_lo,s_hi]``
   —— 直接复用 :mod:`app.solver` 的差分约束最短路结果；
2. **同一套配对共用一个允许的偏差**：整次配对只使用这一个共享偏差区间
   （不对每对日志各自重估时钟）。候选对 ``(f,r)`` 的本地时差
   ``Δ = t_recv − t_send``，在共享偏差下换算出的单程耗时区间为
   ``[Δ − s_hi, Δ − s_lo]``；它与值班员填写的范围 ``[L,U]`` **相交（含端点）**
   即成为候选边 —— 等价于存在一个被探测允许的偏差取值使该对耗时落在填写范围；
3. 每条日志至多使用一次 —— 候选边构成二分图，求最大基数匹配，
   页面显示最多可配对数 ``M``；
4. 只有在**所有**达到 ``M`` 的配法（最大匹配）中都出现的日志对才标为
   ``confirmed``（已确认，即图中的强制边），其余日志标为 ``pending``（待查）。
   强制边用删边测试精确判定：删除该边后最大匹配数降为 ``M−1``。

证据不足（两主机间探测不连通、给不出偏差区间）或证据矛盾（生效探测构成
负环）时，``solve_pairing`` 返回 ``status`` 为 ``missing_evidence`` /
``conflict`` 的清空结果并附原因，由页面清空配对并说明。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Iterable

from . import solver

#: 每侧最多挑选的日志条数（需求硬性上限）。
MAX_SIDE_LOGS = 12

#: 配对方向（相对于“网关转发 → 下游接收”这一方向）。
DIRECTION_FORWARD = "forward"
DIRECTION_RECEIVE = "receive"
DIRECTION_UNKNOWN = "unknown"

STATUS_OK = "ok"
STATUS_CONFLICT = "conflict"
STATUS_MISSING_EVIDENCE = "missing_evidence"
STATUS_MULTIPLE_HOSTS = "multiple_hosts"


# ---------------------------------------------------------------------------
# 配对日志记录与解析
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class LogRecord:
    """一条带主机、本地毫秒时刻与接口名的转发/接收日志。"""

    id: str
    host: str
    ts_ms: int
    interface: str = ""
    direction: str = DIRECTION_UNKNOWN   # forward | receive | unknown
    type: str = "log"
    message: str = ""
    level: str = "info"

    def to_view(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "host": self.host,
            "ts_ms": self.ts_ms,
            "interface": self.interface,
            "direction": self.direction,
            "type": self.type,
            "message": self.message,
            "level": self.level,
        }


_LOG_ID_KEYS = ("id", "log_id", "record_id", "logId", "name")
_LOG_HOST_KEYS = (
    "host", "hostname", "host_name", "source_host", "src_host", "instance",
    "node", "machine",
)
_LOG_TS_KEYS = (
    "ts_ms", "timestamp_ms", "ts", "time_ms", "local_ms", "local_timestamp_ms",
    "timestamp", "time", "log_time", "event_time",
)
_LOG_INTERFACE_KEYS = (
    "interface", "interface_name", "api", "api_path", "path", "request_path",
    "route", "endpoint", "uri", "url", "method_path", "resource", "service_path",
)
_LOG_DIRECTION_KEYS = (
    "direction", "side", "role", "log_direction", "direction_type", "stage",
    "kind", "log_type", "log_kind", "type", "category", "traffic_direction",
)
_LOG_MESSAGE_KEYS = ("message", "msg", "detail", "description", "text", "raw")
_LOG_LEVEL_KEYS = ("level", "severity")

_FORWARD_TOKENS = {
    "forward", "fwd", "send", "sent", "sending", "outbound", "egress",
    "gateway", "gw", "gateway-forward", "gateway_forward", "gw_forward",
    "gateway_send", "gateway-send", "request_forward", "req_forward",
    "forward_log", "forwardlog", "转发", "网关转发", "网关发出", "请求转发",
    "网关", "上游转发",
}
_RECEIVE_TOKENS = {
    "receive", "recv", "received", "receiving", "inbound", "ingress",
    "downstream", "ds", "downstream-receive", "downstream_receive",
    "ds_receive", "downstream_recv", "downstream-recv", "request_receive",
    "req_recv", "receive_log", "receivelog", "接收", "下游接收", "下游收到",
    "请求接收", "下游",
}


def _pick(raw: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for k in keys:
        if k in raw and raw[k] is not None:
            return raw[k]
    return None


def coerce_int(value: Any) -> int | None:
    """把毫秒值规整为 int（接受整数、整值浮点、纯数字字符串）。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if math.isfinite(value) and value.is_integer():
            return int(value)
        return None
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        try:
            return int(s)
        except ValueError:
            try:
                f = float(s)
            except ValueError:
                return None
            if math.isfinite(f) and f.is_integer():
                return int(f)
    return None


# 向后兼容旧名字（api 层也曾调用 solver._coerce_ms 处理范围，这里提供同名工具）。
_coerce_int = coerce_int


def normalize_direction(value: Any) -> str:
    """把各种方向写法归一为 forward / receive / unknown。"""
    if value is None or not isinstance(value, str):
        return DIRECTION_UNKNOWN
    token = value.strip().lower().replace(" ", "_").replace("-", "_")
    if token in _FORWARD_TOKENS:
        return DIRECTION_FORWARD
    if token in _RECEIVE_TOKENS:
        return DIRECTION_RECEIVE
    compact = value.strip().lower()
    if any(t in compact for t in ("forward", "fwd", "转发", "网关发出", "请求发出")):
        return DIRECTION_FORWARD
    if any(t in compact for t in ("receive", "recv", "接收", "收到", "下游")):
        return DIRECTION_RECEIVE
    if "gateway" in compact or compact in ("gw",):
        return DIRECTION_FORWARD
    return DIRECTION_UNKNOWN


def parse_log(raw: Any, index: int) -> tuple[LogRecord | None, list[dict[str, str]]]:
    issues: list[dict[str, str]] = []
    if not isinstance(raw, dict):
        return None, [{"code": "log_not_object",
                       "message": f"第 {index + 1} 条配对日志不是对象：{type(raw).__name__}"}]

    lid = _pick(raw, _LOG_ID_KEYS)
    if lid is None or str(lid).strip() == "":
        lid = f"log-{index + 1}"
        issues.append({"code": "log_id_generated",
                       "message": f"第 {index + 1} 条日志缺少 id，已自动编号为 {lid}"})

    host = _pick(raw, _LOG_HOST_KEYS)
    if host is None or str(host).strip() == "":
        issues.append({"code": "log_host_missing",
                       "message": f"配对日志 {lid} 缺少主机名，已跳过"})
        return None, issues

    ts = coerce_int(_pick(raw, _LOG_TS_KEYS))
    if ts is None:
        issues.append({"code": "log_ts_invalid",
                       "message": f"配对日志 {lid}（主机 {host}）的本地毫秒时刻无法解析，已跳过"})
        return None, issues

    interface = _pick(raw, _LOG_INTERFACE_KEYS)
    interface_s = str(interface).strip() if interface is not None else ""
    if not interface_s:
        issues.append({"code": "log_interface_missing",
                       "message": f"配对日志 {lid} 未标注接口（interface/path），"
                                  "仍可在配对页手动选择，但无法按接口自动分组"})

    direction = normalize_direction(_pick(raw, _LOG_DIRECTION_KEYS))
    if direction == DIRECTION_UNKNOWN:
        issues.append({"code": "log_direction_unknown",
                       "message": f"配对日志 {lid}（{host}）未能识别转发/接收方向，"
                                  "请用 direction=forward/receive 标注"})

    etype = _pick(raw, ("type", "log_type", "kind")) or "log"
    message = _pick(raw, _LOG_MESSAGE_KEYS) or ""
    level = _pick(raw, _LOG_LEVEL_KEYS) or "info"
    return LogRecord(
        id=str(lid), host=str(host), ts_ms=ts, interface=interface_s,
        direction=direction, type=str(etype), message=str(message),
        level=str(level),
    ), issues


def parse_logs(raw_list: Iterable[Any]) -> tuple[list[LogRecord], list[dict[str, str]]]:
    logs: list[LogRecord] = []
    issues: list[dict[str, str]] = []
    for i, raw in enumerate(raw_list):
        rec, iss = parse_log(raw, i)
        issues.extend(iss)
        if rec is not None:
            logs.append(rec)
    return logs, issues


def extract_log_records(payload: Any) -> list[Any]:
    """从合并包中取出配对日志原始数组。

    支持 ``logs`` / ``log_records`` / ``pairing_logs`` 统一数组，
    也支持分别给出的 ``forward_logs`` / ``receive_logs``（自动补方向）。
    顶层数组视为日志数组。
    """
    if isinstance(payload, list):
        return list(payload)
    if not isinstance(payload, dict):
        return []
    for key in ("logs", "log_records", "pairing_logs", "pairing"):
        v = payload.get(key)
        if isinstance(v, list):
            return list(v)
    merged: list[Any] = []
    fl = payload.get("forward_logs")
    rl = payload.get("receive_logs")
    if isinstance(fl, list):
        for item in fl:
            if isinstance(item, dict):
                item = dict(item)
                item.setdefault("direction", DIRECTION_FORWARD)
            merged.append(item)
    if isinstance(rl, list):
        for item in rl:
            if isinstance(item, dict):
                item = dict(item)
                item.setdefault("direction", DIRECTION_RECEIVE)
            merged.append(item)
    return merged


# ---------------------------------------------------------------------------
# 二分图最大匹配与“所有最大匹配强制边”
# ---------------------------------------------------------------------------

def max_matching(left_ids: list[str], right_ids: list[str],
                 edges: Iterable[tuple[str, str]]) -> list[tuple[str, str]]:
    """Kuhn 增广路求最大基数匹配；ID 排序保证结果确定。

    返回匹配边列表 ``[(left_id, right_id), ...]``。
    """
    right_set = set(right_ids)
    adj: dict[str, set[str]] = {l: set() for l in left_ids}
    for l, r in edges:
        if l in adj and r in right_set:
            adj[l].add(r)
    match_right: dict[str, str] = {}

    def augment(left: str, seen: set[str]) -> bool:
        for right in sorted(adj.get(left, ())):
            if right in seen:
                continue
            seen.add(right)
            owner = match_right.get(right)
            if owner is None or augment(owner, seen):
                match_right[right] = left
                return True
        return False

    for left in sorted(left_ids):
        augment(left, set())
    return sorted((l, r) for r, l in match_right.items())


def matching_size(left_ids: list[str], right_ids: list[str],
                  edges: Iterable[tuple[str, str]]) -> int:
    return len(max_matching(left_ids, right_ids, edges))


def forced_edges_in_graph(left_ids: list[str], right_ids: list[str],
                          edges: set[tuple[str, str]], m_size: int
                          ) -> set[tuple[str, str]]:
    """返回该图中出现在每一个最大匹配里的边（删边测试）。

    若删除边 ``e`` 后最大匹配数小于 ``m_size``（恰为 ``m_size−1``），
    则 ``e`` 是所有最大配法的必经边。
    """
    forced: set[tuple[str, str]] = set()
    for e in sorted(edges):
        if matching_size(left_ids, right_ids, edges - {e}) < m_size:
            forced.add(e)
    return forced


# ---------------------------------------------------------------------------
# 时钟偏差证据
# ---------------------------------------------------------------------------

def skew_evidence(probes: list[solver.Probe], host_forward: str,
                   host_receive: str) -> dict[str, Any]:
    """用事件核对同款差分约束求 δ=o_receive−o_forward 的可行区间。"""
    synthetic = {
        "__pair_forward__": solver.Event(id="__pair_forward__", host=host_forward, ts_ms=0),
        "__pair_receive__": solver.Event(id="__pair_receive__", host=host_receive, ts_ms=0),
    }
    result = solver.evaluate_pair(
        synthetic, list(probes), "__pair_forward__", "__pair_receive__",
    )
    status = result.get("status")
    if status == solver.CONFLICT:
        return {"status": STATUS_CONFLICT, "result": result}
    if status == solver.MISSING_EVIDENCE:
        return {"status": STATUS_MISSING_EVIDENCE, "result": result}
    rng = result.get("offset_diff_range")
    if not rng or len(rng) != 2:
        return {"status": STATUS_MISSING_EVIDENCE, "result": result}
    return {
        "status": STATUS_OK,
        "skew_range": (int(rng[0]), int(rng[1])),
        "chains": result.get("bound_chains") or {"upper": [], "lower": []},
        "same_host": bool(result.get("same_host")),
        "method": result.get("method", ""),
    }


# ---------------------------------------------------------------------------
# 配对求解
# ---------------------------------------------------------------------------

def _edge_view(f: LogRecord, r: LogRecord, *, skew_range: tuple[int, int],
               user_range: tuple[int, int], forced: bool,
               in_matching: bool) -> dict[str, Any]:
    s_lo, s_hi = skew_range
    l_lo, l_hi = user_range
    delta = r.ts_ms - f.ts_ms
    lat_lo, lat_hi = delta - s_hi, delta - s_lo
    overlap_lo = max(lat_lo, l_lo)
    overlap_hi = min(lat_hi, l_hi)
    # 仅由耗时范围推出的 δ 窗口 J=[Δ-U, Δ-L]，与共享偏差界 S 的交集即
    # “存在一个被探测允许的共用偏差使该对耗时落入填写范围”。
    j_lo, j_hi = delta - l_hi, delta - l_lo
    common_lo = max(s_lo, j_lo)
    common_hi = min(s_hi, j_hi)
    eligible = overlap_lo <= overlap_hi
    return {
        "pair_id": f"{f.id}~~{r.id}",
        "forward_id": f.id,
        "receive_id": r.id,
        "forward": f.to_view(),
        "receive": r.to_view(),
        "delta_local_ms": delta,
        "latency_interval_ms": [lat_lo, lat_hi],
        "user_range_ms": [l_lo, l_hi],
        "range_overlap_ms": [overlap_lo, overlap_hi] if eligible else None,
        "skew_window_ms": [j_lo, j_hi],
        "feasible_skew_range_ms": [common_lo, common_hi] if common_lo <= common_hi else None,
        "eligible": eligible,
        "forced": forced,
        "confirmed": forced,
        "in_display_matching": in_matching,
    }


def solve_pairing(*, forward_logs: list[LogRecord], receive_logs: list[LogRecord],
                  probes: list[solver.Probe], latency_low: int, latency_high: int,
                  max_per_side: int = MAX_SIDE_LOGS) -> dict[str, Any]:
    """执行一次完整配对求解，返回可直接给前端的结果字典。

    输入校验失败抛 ``ValueError``（API 层转 400）；证据问题返回带
    ``status=conflict/missing_evidence/multiple_hosts`` 的清空结果（HTTP 200）。
    """
    if not isinstance(forward_logs, list) or not isinstance(receive_logs, list):
        raise ValueError("forward_logs / receive_logs 必须是日志数组")
    if not forward_logs or not receive_logs:
        raise ValueError("请至少各选择一条网关转发日志与下游接收日志")
    if len(forward_logs) > max_per_side or len(receive_logs) > max_per_side:
        raise ValueError(f"每边最多选择 {max_per_side} 条日志")
    if isinstance(latency_low, bool) or isinstance(latency_high, bool) or \
            not isinstance(latency_low, int) or not isinstance(latency_high, int):
        raise ValueError("单程耗时范围必须是整数毫秒")
    if latency_low > latency_high:
        raise ValueError(f"单程耗时范围下界不能大于上界：[{latency_low}, {latency_high}]")

    f_hosts = sorted({f.host for f in forward_logs})
    r_hosts = sorted({r.host for r in receive_logs})
    if len(f_hosts) != 1 or len(r_hosts) != 1:
        return {
            "status": STATUS_MULTIPLE_HOSTS,
            "reason_code": "multiple_hosts_per_side",
            "message": (
                "同一套配对只共用一个网关钟与一个下游钟的偏差："
                f"所选转发日志来自 {len(f_hosts)} 台主机 {f_hosts}，"
                f"接收日志来自 {len(r_hosts)} 台主机 {r_hosts}；"
                "请把每边选择收敛到同一台网关主机与同一台下游主机。"
            ),
            "forward_hosts": f_hosts,
            "receive_hosts": r_hosts,
            "max_pairs": 0,
            "confirmed_count": 0,
            "confirmed_pairs": [],
            "matching": [],
            "edges": [],
            "logs": [],
        }

    host_f, host_r = f_hosts[0], r_hosts[0]
    evidence = skew_evidence(probes, host_f, host_r)
    probe_ids = [p.id for p in probes]

    if evidence["status"] == STATUS_CONFLICT:
        res = evidence["result"]
        return {
            "status": STATUS_CONFLICT,
            "reason_code": "probe_conflict",
            "message": (
                "当前生效的对时探测互相矛盾（差分约束存在负环），"
                "不存在满足全部探测的固定时钟偏差，已清空配对；"
                "请先在补交批次区处理冲突探测（撤下/丢弃矛盾批次或修正记录）后重算。"
            ),
            "host_forward": host_f,
            "host_receive": host_r,
            "latency_range_ms": [latency_low, latency_high],
            "effective_probe_ids": probe_ids,
            "conflicts": res.get("conflicts", []),
            "structural_issues": res.get("structural_issues", []),
            "max_pairs": 0,
            "confirmed_count": 0,
            "confirmed_pairs": [],
            "matching": [],
            "edges": [],
            "logs": [],
        }

    if evidence["status"] == STATUS_MISSING_EVIDENCE:
        res = evidence["result"]
        reach = res.get("host_reachability") or {}
        return {
            "status": STATUS_MISSING_EVIDENCE,
            "reason_code": "skew_not_connected",
            "message": (
                f"对时证据不足：生效探测在 {host_f} 与 {host_r} 之间没有双向连通的"
                "约束路径，无法限定两台主机的时钟偏差，已清空配对；"
                "请补交覆盖这两台主机（或经中继连通）的往返探测并校验生效后重算。"
            ),
            "host_forward": host_f,
            "host_receive": host_r,
            "latency_range_ms": [latency_low, latency_high],
            "effective_probe_ids": probe_ids,
            "host_reachability": reach,
            "skew_chains": res.get("bound_chains") or {},
            "max_pairs": 0,
            "confirmed_count": 0,
            "confirmed_pairs": [],
            "matching": [],
            "edges": [],
            "logs": [],
        }

    s_lo, s_hi = evidence["skew_range"]
    user_range = (latency_low, latency_high)

    forwards = sorted(forward_logs, key=lambda x: x.id)
    receives = sorted(receive_logs, key=lambda x: x.id)
    left_ids = [f.id for f in forwards]
    right_ids = [r.id for r in receives]

    # 全部交叉候选边（含不兼容边，供页面展示换算区间与淘汰原因）。
    edge_views: list[dict[str, Any]] = []
    eligible: set[tuple[str, str]] = set()
    edge_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for f in forwards:
        for r in receives:
            view = _edge_view(
                f, r, skew_range=(s_lo, s_hi), user_range=user_range,
                forced=False, in_matching=False,
            )
            edge_views.append(view)
            edge_by_key[(f.id, r.id)] = view
            if view["eligible"]:
                eligible.add((f.id, r.id))

    m_global = matching_size(left_ids, right_ids, eligible)
    canonical = max_matching(left_ids, right_ids, eligible) if m_global else []
    canonical_keys = {tuple(e) for e in canonical}
    forced = forced_edges_in_graph(left_ids, right_ids, eligible, m_global) if m_global else set()

    # 回填 forced / in_display_matching 标记。
    for view in edge_views:
        key = (view["forward_id"], view["receive_id"])
        view["forced"] = key in forced
        view["confirmed"] = key in forced
        view["in_display_matching"] = key in canonical_keys

    confirmed_pairs = [edge_by_key[k] for k in sorted(forced)]
    matching_view = [edge_by_key[k] for k in sorted(canonical)]

    # 展示用最大配法能否由同一个偏差值解释（各 matched 边 δ 窗口的交集）。
    common_skew: list[int] | None = None
    if canonical:
        lo, hi = s_lo, s_hi
        ts_f = {f.id: f.ts_ms for f in forwards}
        ts_r = {r.id: r.ts_ms for r in receives}
        for l, r in canonical:
            delta = ts_r[r] - ts_f[l]
            lo = max(lo, delta - latency_high)
            hi = min(hi, delta - latency_low)
        common_skew = [lo, hi] if lo <= hi else None

    # 每条被选日志的状态：与任一强制边相连 => 已确认，否则待查。
    confirmed_log_ids: set[str] = set()
    for l, r in forced:
        confirmed_log_ids.add(l)
        confirmed_log_ids.add(r)

    degree: dict[str, int] = {lid: 0 for lid in left_ids + right_ids}
    for l, r in eligible:
        degree[l] += 1
        degree[r] += 1
    partner_of: dict[str, str] = {}
    for l, r in canonical:
        partner_of[l] = r
        partner_of[r] = l

    logs_view: list[dict[str, Any]] = []
    for rec in forwards:
        logs_view.append({
            **rec.to_view(),
            "side": DIRECTION_FORWARD,
            "status": "confirmed" if rec.id in confirmed_log_ids else "pending",
            "candidate_degree": degree.get(rec.id, 0),
            "canonical_partner_id": partner_of.get(rec.id),
        })
    for rec in receives:
        logs_view.append({
            **rec.to_view(),
            "side": DIRECTION_RECEIVE,
            "status": "confirmed" if rec.id in confirmed_log_ids else "pending",
            "candidate_degree": degree.get(rec.id, 0),
            "canonical_partner_id": partner_of.get(rec.id),
        })

    return {
        "status": STATUS_OK,
        "reason_code": "paired",
        "message": (
            f"生效探测限定共享偏差 δ=o_{host_r}−o_{host_f}∈[{s_lo},{s_hi}] ms；"
            f"按耗时范围 [{latency_low},{latency_high}] ms 得候选图，"
            f"最多可配 {m_global} 对，其中 {len(forced)} 对在所有最大配法中都出现"
            "（已确认），其余日志标记为待查。"
        ),
        "host_forward": host_f,
        "host_receive": host_r,
        "skew_range_ms": [s_lo, s_hi],
        "skew_same_host": evidence.get("same_host", False),
        "skew_chains": evidence.get("chains") or {"upper": [], "lower": []},
        "effective_probe_ids": probe_ids,
        "latency_range_ms": [latency_low, latency_high],
        "limits": {"max_per_side": max_per_side},
        "max_pairs": m_global,
        "confirmed_count": len(forced),
        "confirmed_pairs": confirmed_pairs,
        "matching": matching_view,
        "canonical_common_skew_ms": common_skew,
        "edges": edge_views,
        "logs": logs_view,
        "model": (
            "生效探测经差分约束最短路给出共享偏差区间 S；候选对换算单程耗时区间 "
            "[Δ−s_hi, Δ−s_lo] 与填写范围 [L,U] 相交（含端点）即为候选边；"
            "二分图最大基数匹配给出最多配对数；删边测试找出所有最大匹配的强制边"
            "（=所有达到最大对数的配法中都出现的日志对）。"
        ),
    }
