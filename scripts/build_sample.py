#!/usr/bin/env python3
"""生成可直接载入的复盘样例（samples/incident.json 与配对样例等）。

所有时间差均由显式的“真实时刻 + 固定主机偏差 + 非负单程时延”构造，
因此样例的预期结论可以手算复核：

  主机偏差 o（本地 = 真实 + o，毫秒）：
      gateway-01    +120
      mesh-relay-03  -40
      downstream-02 +250
      billing-04    +500（无任何探测覆盖 -> 用于演示“缺证”）

  探测 P1：gateway-01 <-> mesh-relay-03（两跳中的第一跳）
  探测 P2：mesh-relay-03 <-> downstream-02（第二跳）
  => 事件 E01(gateway 重试, 真实 15000) 与 E02(下游断连, 真实 14000)
     的真实差 D = T_E02 - T_E01 = -1000 ms。
     推算区间约 [-1050, -930]，确定“下游断连严格早于网关重试”。

  E06(下游重连, 真实 15000) 与 E01 真实同时，但多跳给出的偏差范围
  不足以排除 ±，故 E01/E06 的范围包含 0，演示“无法判定严格先后”。

  supplement_ok：gateway-01 <-> downstream-02 直连紧区间探测，
     校验通过后把 E01/E02 范围收紧到 [-1010, -988]。
  supplement_bad：声称 gateway-01/downstream-02 偏差差在 [500,600]，
     与原多跳约束 [60,180] 形成负环，校验应拦截并列出冲突探测。
  supplement_invalid：单条探测自身 L > U（空区间）。

配对样例（pairing*.json）使用同一对主机与同两条两跳探测，
配对日志的相对时刻按“共享偏差区间 + 耗时范围”精心构造，
预期结果见 DELIVERY.md「配对样例手算复核」。

运行：python3 scripts/build_sample.py
"""

from __future__ import annotations

import json
from pathlib import Path

BASE = 1_730_000_000_000  # 2024-10-28 附近的 epoch 毫秒，仅为让时刻像真实日志

OFFSET = {
    "gateway-01": 120,
    "mesh-relay-03": -40,
    "downstream-02": 250,
    "billing-04": 500,
}


def probe(pid, src, dst, t_req_send_true, d_ab, proc_dst, d_ba, note=""):
    """按物理模型生成一条探测的四个本地毫秒时刻。"""
    t1 = t_req_send_true                 # 请求在 src 真实发出
    t2 = t1 + d_ab                       # 请求在 dst 真实到达（单程 d_ab）
    t3 = t2 + proc_dst                   # 应答在 dst 真实发出（处理耗时）
    t4 = t3 + d_ba                       # 应答在 src 真实到达（单程 d_ba）
    oa, ob = OFFSET[src], OFFSET[dst]
    return {
        "id": pid,
        "src_host": src,
        "dst_host": dst,
        "t_req_send_src": BASE + t1 + oa,
        "t_req_recv_dst": BASE + t2 + ob,
        "t_resp_send_dst": BASE + t3 + ob,
        "t_resp_recv_src": BASE + t4 + oa,
        "note": note,
    }


def event(eid, host, true_t, etype, message, level="info"):
    return {
        "id": eid,
        "host": host,
        "ts_ms": BASE + true_t + OFFSET[host],
        "type": etype,
        "message": message,
        "level": level,
    }


def build_pairing_logs():
    """构造配对样例的 6 条网关转发 + 6 条下游接收日志。

    坐标为相对 ``PAIR_BASE`` 的本地毫秒偏移；关键是两侧时刻差矩阵
    ``Δ = t_recv - t_send``（见 DELIVERY.md 手算表）：

      锚点对 A1: F1(x=100) -> R1(y=300)  Δ=200
      锚点对 A2: F2(x=360) -> R2(y=590)  Δ=230   （两对在时间上错开 >200ms，
                                                 互相不产生候选边，故恒为强制边）
      歧义块:    F3(x=1000)/F4(x=1140) 与 R3(y=1240)/R4(y=1400)
                 Δ 矩阵 = [[240, 400],
                           [100, 260]]
                 宽证据带 Δ∈[60,430]（S=[60,180], R=[0,250] 相交口径）下
                 四条边全在 -> K2,2 歧义块，两条直连边都不是强制边；
                 紧证据带 Δ∈[118,390]（S=[118,140]）下两条交叉边
                 Δ=100/400 被剔除，只剩 F3-R3(240)、F4-R4(260) 两条强制边。
      噪声日志 F5/F6、R5/R6 放在 ±4000ms 外，与任何核心日志都不构成候选边。
    """
    pair_base = 1_730_000_080_000
    fx = [
        ("log-gw-pay-fwd-01", 100, "网关把 POST /api/pay 转发给 payment-svc（第 1 次转发）"),
        ("log-gw-pay-fwd-02", 360, "网关把 POST /api/pay 转发给 payment-svc（另一请求转发）"),
        ("log-gw-pay-fwd-03", 1000, "网关把 POST /api/pay 转发给 payment-svc（重试窗口内转发）"),
        ("log-gw-pay-fwd-04", 1140, "网关把 POST /api/pay 转发给 payment-svc（重试窗口内转发）"),
        ("log-gw-pay-fwd-05", -4000, "网关把 POST /api/pay 转发给 payment-svc（窗口外的早期请求）"),
        ("log-gw-pay-fwd-06", 4000, "网关把 POST /api/pay 转发给 payment-svc（窗口外的晚期请求）"),
    ]
    ry = [
        ("log-ds-pay-recv-01", 300, "payment-svc 收到 POST /api/pay 并进入处理队列"),
        ("log-ds-pay-recv-02", 590, "payment-svc 收到 POST /api/pay 并进入处理队列"),
        ("log-ds-pay-recv-03", 1240, "payment-svc 收到 POST /api/pay（重试窗口内接收）"),
        ("log-ds-pay-recv-04", 1400, "payment-svc 收到 POST /api/pay（重试窗口内接收）"),
        ("log-ds-pay-recv-05", -4000, "payment-svc 收到 POST /api/pay（窗口外的早期请求）"),
        ("log-ds-pay-recv-06", 4000, "payment-svc 收到 POST /api/pay（窗口外的晚期请求）"),
    ]
    forwards = [
        {
            "id": lid,
            "host": "gateway-01",
            "ts_ms": pair_base + rel,
            "interface": "POST /api/pay",
            "direction": "forward",
            "type": "gateway_forward",
            "message": msg,
            "level": "info",
        }
        for lid, rel, msg in fx
    ]
    receives = [
        {
            "id": lid,
            "host": "downstream-02",
            "ts_ms": pair_base + rel,
            "interface": "POST /api/pay",
            "direction": "receive",
            "type": "downstream_receive",
            "message": msg,
            "level": "info",
        }
        for lid, rel, msg in ry
    ]
    return forwards, receives


def build_pairing_samples(out: Path, p1: dict, p2: dict, conflict_probe: dict) -> None:
    forwards, receives = build_pairing_logs()
    all_log_ids = [l["id"] for l in forwards]
    all_recv_ids = [l["id"] for l in receives]
    defaults = {
        "forward_ids": all_log_ids,
        "receive_ids": all_recv_ids,
        "latency_low": 0,
        "latency_high": 250,
    }

    pairing = {
        "name": "配对样例：同一接口的网关转发 vs 下游接收（请求标识缺失）",
        "description": (
            "网关 gateway-01 的 6 条 POST /api/pay 转发日志与下游 downstream-02 的 "
            "6 条接收日志均无请求标识可串联；生效探测为经 mesh-relay-03 的两跳记录"
            "（偏差差 δ=o_down−o_gw∈[60,180] ms），填写单程耗时 [0,250] ms。"
            "预期：最多配 4 对，仅 2 对锚点（fwd-01↔recv-01、fwd-02↔recv-02）"
            "在所有最大配法中出现→已确认；fwd-03/04 与 recv-03/04 构成 K2,2 歧义块"
            "→待查；窗口外 4 条噪声日志无候选→待查。"
            "提交并校验 supplement_ok（直连紧区间 [118,140]）后重算："
            "歧义块的两条交叉边被剔除，4 对全部已确认；撤下该生效批次后回到 2 对确认。"
        ),
        "time_unit": "millisecond",
        "clock_offset_model": "local_ms = true_ms + offset；配对共用探测给出的同一偏差区间",
        "interface": "POST /api/pay",
        "logs": forwards + receives,
        "probes": [p1, p2],
        "pairing_defaults": defaults,
    }
    (out / "pairing.json").write_text(
        json.dumps(pairing, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    conflict = {
        "name": "配对样例（矛盾证据）：生效探测互相矛盾，配对应清空",
        "description": (
            "与 pairing.json 相同的 12 条日志与选择，但生效探测在两跳记录之外"
            "还包含一条声称 δ∈[500,600] 的直连记录，构成负环；"
            "配对求解应返回 conflict、清空配对并列出冲突探测。"
        ),
        "interface": "POST /api/pay",
        "logs": forwards + receives,
        "probes": [p1, p2, conflict_probe],
        "pairing_defaults": defaults,
    }
    (out / "pairing_conflict.json").write_text(
        json.dumps(conflict, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    noprobe = {
        "name": "配对样例（缺证）：两侧主机间无探测连通，配对应清空",
        "description": (
            "与 pairing.json 相同的 12 条日志与选择，但工作区没有任何探测记录；"
            "无法限定 gateway-01 与 downstream-02 的时钟偏差，"
            "配对求解应返回 missing_evidence、清空配对并说明需补交对时探测。"
        ),
        "interface": "POST /api/pay",
        "logs": forwards + receives,
        "probes": [],
        "pairing_defaults": defaults,
    }
    (out / "pairing_noprobe.json").write_text(
        json.dumps(noprobe, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    root = Path(__file__).resolve().parent.parent
    out = root / "samples"
    out.mkdir(parents=True, exist_ok=True)

    p1 = probe(
        "probe-gw-relay-01", "gateway-01", "mesh-relay-03",
        t_req_send_true=10_000, d_ab=30, proc_dst=5, d_ba=45,
        note="网关到网格中继的往返探测（第一跳）",
    )
    p2 = probe(
        "probe-relay-ds-01", "mesh-relay-03", "downstream-02",
        t_req_send_true=20_000, d_ab=20, proc_dst=8, d_ba=25,
        note="网格中继到下游支付服务的往返探测（第二跳）",
    )

    events = [
        event("evt-gw-timeout-01", "gateway-01", 13_000, "gateway_timeout",
              "调用 payment-svc /pay 响应超时（timeout=800ms），开始重试", "warning"),
        event("evt-ds-disconnect-01", "downstream-02", 14_000, "downstream_disconnect",
              "与 gateway-01 的 TCP 连接被对端重置（RST），连接池摘除 10.20.0.8:8080",
              "critical"),
        event("evt-relay-pool-01", "mesh-relay-03", 14_500, "relay_pool_exhausted",
              "到 downstream-02 的连接池可用连接数降为 0", "warning"),
        event("evt-gw-retry-01", "gateway-01", 15_000, "gateway_retry",
              "POST /api/pay 第 2 次重试（retry_count=2），随后返回 502", "error"),
        event("evt-ds-reconnect-01", "downstream-02", 15_000, "downstream_reconnect",
              "支付通道重连成功，重新注册到服务网格", "info"),
        event("evt-billing-job-01", "billing-04", 14_800, "billing_job_start",
              "账单对账批处理开始（billing-04 上无任何探测覆盖）", "info"),
    ]

    incident = {
        "name": "GSB 复盘样例：网关重试与下游断连（跨主机多跳探测）",
        "description": (
            "网关 gateway-01 的重试日志与下游 downstream-02 的断连日志来自不同主机；"
            "两台主机之间没有直连探测，需经 mesh-relay-03 的两跳探测推算时间差。"
            "建议默认核对 evt-gw-retry-01（A）与 evt-ds-disconnect-01（B）。"
        ),
        "time_unit": "millisecond",
        "clock_offset_model": "每台主机在本次复盘内偏差固定，local_ms = true_ms + offset",
        "events": events,
        "probes": [p1, p2],
    }
    (out / "incident.json").write_text(
        json.dumps(incident, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 补交一致样例：直连紧区间探测，真实偏差 o_ds-o_gw = 130。
    p3 = probe(
        "probe-gw-ds-direct-ok", "gateway-01", "downstream-02",
        t_req_send_true=30_000, d_ab=10, proc_dst=10, d_ba=12,
        note="值班员补交的 gateway-01<->downstream-02 直连探测（紧区间）",
    )
    supplement_ok = {
        "name": "补交探测样例（一致）：网关与下游直连",
        "description": "校验通过后与原两跳记录合并，E01/E02 时间差范围将收紧到约 [-1010,-988] ms。",
        "probes": [p3],
    }
    (out / "supplement_ok.json").write_text(
        json.dumps(supplement_ok, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 补交矛盾样例：手工构造区间 [500,600]，与原约束 X∈[60,180] 冲突。
    bad = {
        "id": "probe-gw-ds-conflict",
        "src_host": "gateway-01",
        "dst_host": "downstream-02",
        "t_req_send_src": BASE + 40_000,
        "t_req_recv_dst": BASE + 40_600,   # U = 600
        "t_resp_send_dst": BASE + 40_700,
        "t_resp_recv_src": BASE + 40_200,  # L = 500
        "note": "与原多跳探测推出的偏差范围矛盾（构造的冲突补交）",
    }
    supplement_bad = {
        "name": "补交探测样例（矛盾）：应被校验拦截并列出冲突探测",
        "description": "该探测声称 o_downstream-02 - o_gateway-01 ∈ [500,600] ms，"
                       "而原两跳记录给出 [60,180] ms，合并后出现负环。",
        "probes": [bad],
    }
    (out / "supplement_bad.json").write_text(
        json.dumps(supplement_bad, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 结构非法样例：同应答端顺序正常但 L > U（单程非负假设下不可能）。
    invalid = {
        "id": "probe-self-empty-interval",
        "src_host": "gateway-01",
        "dst_host": "billing-04",
        "t_req_send_src": BASE + 50_000,
        "t_req_recv_dst": BASE + 50_100,   # U = 100
        "t_resp_send_dst": BASE + 50_300,
        "t_resp_recv_src": BASE + 50_150,   # L = 150 > U
        "note": "区间下界大于上界的非法探测",
    }
    supplement_invalid = {
        "name": "补交探测样例（非法）：空偏差区间",
        "probes": [invalid],
    }
    (out / "supplement_invalid.json").write_text(
        json.dumps(supplement_invalid, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 配对样例三件套（复用上面构造的 P1/P2 与矛盾探测 bad）。
    build_pairing_samples(out, p1, p2, bad)

    print("generated:")
    for p in sorted(out.glob("*.json")):
        print(" -", p.relative_to(root), p.stat().st_size, "bytes")


if __name__ == "__main__":
    main()
