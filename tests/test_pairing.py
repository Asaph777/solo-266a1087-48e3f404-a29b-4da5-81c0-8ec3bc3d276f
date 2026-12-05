"""同接口日志配对求解与 /api/pairing/solve 的测试。

覆盖：
* 二分图最大匹配与“所有最大配法强制边”的图论核心（含 K2,2 歧义）；
* 日志字段别名/方向归一/多种包结构解析；
* 配对样例 pairing.json 的手算预期（宽证据 M=4、2 对已确认、K2,2 歧义块）；
* 补交一致探测生效后收紧为 4 对已确认、撤下生效批次后回到 2 对；
* 矛盾证据 / 缺证证据清空配对并给出原因；
* 每边 12 条上限、范围校验、未知日志、无工作区等错误路径；
* 批次撤下 / 重新生效状态机。
"""

import io
import json
import unittest

from app import create_app, pairing, solver


# ---------------------------------------------------------------------------
# 纯图论核心
# ---------------------------------------------------------------------------

class MatchingCoreTests(unittest.TestCase):
    def test_k22_has_max_two_and_no_forced_edges(self):
        left = ["a", "b"]
        right = ["x", "y"]
        edges = {("a", "x"), ("a", "y"), ("b", "x"), ("b", "y")}
        self.assertEqual(pairing.matching_size(left, right, edges), 2)
        forced = pairing.forced_edges_in_graph(left, right, edges, 2)
        self.assertEqual(forced, set())

    def test_path_graph_forces_two_edges(self):
        # 边 {a-x, a-y, b-x}：唯一的大小 2 匹配是 {a-y, b-x}。
        left = ["a", "b"]
        right = ["x", "y"]
        edges = {("a", "x"), ("a", "y"), ("b", "x")}
        self.assertEqual(pairing.matching_size(left, right, edges), 2)
        forced = pairing.forced_edges_in_graph(left, right, edges, 2)
        self.assertEqual(forced, {("a", "y"), ("b", "x")})

    def test_isolated_edge_is_forced(self):
        left = ["a", "b"]
        right = ["x", "y"]
        edges = {("a", "x")}
        self.assertEqual(pairing.matching_size(left, right, edges), 1)
        forced = pairing.forced_edges_in_graph(left, right, edges, 1)
        self.assertEqual(forced, {("a", "x")})

    def test_deterministic_matching_order(self):
        left = ["f2", "f1"]
        right = ["r2", "r1"]
        edges = {("f1", "r1"), ("f1", "r2"), ("f2", "r1"), ("f2", "r2")}
        m1 = pairing.max_matching(left, right, edges)
        m2 = pairing.max_matching(list(reversed(left)), list(reversed(right)), edges)
        self.assertEqual(m1, m2)
        self.assertEqual(len(m1), 2)


# ---------------------------------------------------------------------------
# 解析
# ---------------------------------------------------------------------------

class LogParseTests(unittest.TestCase):
    def test_direction_aliases_and_interface_keys(self):
        f, issues = pairing.parse_log({
            "log_id": "g1", "hostname": "gw-1", "time_ms": "1730000080100",
            "endpoint": "POST /api/pay", "role": "gateway_forward",
        }, 0)
        self.assertIsNotNone(f)
        self.assertEqual(f.direction, pairing.DIRECTION_FORWARD)
        self.assertEqual(f.interface, "POST /api/pay")
        self.assertEqual(f.ts_ms, 1_730_000_080_100)
        self.assertEqual([i for i in issues if i["code"] == "log_direction_unknown"], [])

        r, _ = pairing.parse_log({
            "id": "d1", "host": "ds-1", "ts_ms": 1000,
            "path": "/api/pay", "side": "downstream_receive",
        }, 1)
        self.assertEqual(r.direction, pairing.DIRECTION_RECEIVE)
        self.assertEqual(r.interface, "/api/pay")

    def test_chinese_direction_tokens(self):
        self.assertEqual(pairing.normalize_direction("网关转发"), pairing.DIRECTION_FORWARD)
        self.assertEqual(pairing.normalize_direction("下游接收"), pairing.DIRECTION_RECEIVE)
        self.assertEqual(pairing.normalize_direction("weird"), pairing.DIRECTION_UNKNOWN)

    def test_missing_host_or_bad_ts_skipped(self):
        rec, issues = pairing.parse_log({"id": "x", "ts_ms": 1}, 0)
        self.assertIsNone(rec)
        self.assertTrue(any(i["code"] == "log_host_missing" for i in issues))
        rec2, issues2 = pairing.parse_log({"id": "x", "host": "h", "ts_ms": "nope"}, 1)
        self.assertIsNone(rec2)
        self.assertTrue(any(i["code"] == "log_ts_invalid" for i in issues2))

    def test_extract_records_shapes(self):
        payload = {"forward_logs": [{"id": "f"}], "receive_logs": [{"id": "r"}]}
        raw = pairing.extract_log_records(payload)
        self.assertEqual(len(raw), 2)
        self.assertEqual(raw[0]["direction"], "forward")
        self.assertEqual(raw[1]["direction"], "receive")
        self.assertEqual(len(pairing.extract_log_records({"logs": [{"id": 1}]})), 1)
        self.assertEqual(len(pairing.extract_log_records([{"id": 1}])), 1)


# ---------------------------------------------------------------------------
# 求解器端到端（构造小场景 + 样例文件）
# ---------------------------------------------------------------------------

def probe_interval(pid, src, dst, lo, hi):
    """构造一条恰好给出偏差区间 [lo, hi] 的探测（四时刻整数）。

    令 s_a=0, r_b=hi（U=hi）；取 s_b=hi+20，则 r_a=s_b-lo，
    保证 L=s_b-r_a=lo 且两端时钟顺序正常。
    """
    s_send = 0
    r_recv = hi
    s_resp = hi + 20
    r_recv_src = s_resp - lo
    return solver.Probe(pid, src, dst, s_send, r_recv, s_resp, r_recv_src)


class SolvePairingScenarioTests(unittest.TestCase):
    def test_k22_timestamp_scenario_all_pending(self):
        # 探测给出 S=[0,100]；R=[0,300] -> 候选 Δ 带 [0,400]（含端点）。
        probes = [probe_interval("p", "gw", "ds", 0, 100)]
        fl = [
            pairing.LogRecord("f1", "gw", 0, "POST /pay", "forward"),
            pairing.LogRecord("f2", "gw", 100, "POST /pay", "forward"),
        ]
        rl = [
            pairing.LogRecord("r1", "ds", 200, "POST /pay", "receive"),   # Δ=200,100
            pairing.LogRecord("r2", "ds", 300, "POST /pay", "receive"),   # Δ=300,200
        ]
        res = pairing.solve_pairing(forward_logs=fl, receive_logs=rl,
                                    probes=probes, latency_low=0, latency_high=300)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["skew_range_ms"], [0, 100])
        self.assertEqual(res["max_pairs"], 2)
        self.assertEqual(res["confirmed_count"], 0)
        self.assertTrue(all(l["status"] == "pending" for l in res["logs"]))
        # 四条边都应是候选（K2,2）
        self.assertEqual(sum(1 for e in res["edges"] if e["eligible"]), 4)

    def test_inclusive_boundary_edges_qualify(self):
        probes = [probe_interval("p", "gw", "ds", 0, 100)]
        # Δ 下界边界 = L + s_lo = 0；上界边界 = U + s_hi = 300 + 100 = 400。
        fl = [pairing.LogRecord("f_low", "gw", 100, "/p", "forward"),
              pairing.LogRecord("f_high", "gw", 0, "/p", "forward")]
        rl = [pairing.LogRecord("r_low", "ds", 100, "/p", "receive"),   # Δ=0
              pairing.LogRecord("r_high", "ds", 400, "/p", "receive")]  # Δ=400
        res = pairing.solve_pairing(forward_logs=fl, receive_logs=rl,
                                    probes=probes, latency_low=0, latency_high=300)
        eligible = {(e["forward_id"], e["receive_id"]) for e in res["edges"] if e["eligible"]}
        self.assertIn(("f_low", "r_low"), eligible)       # Δ=0 触下界，含端点
        self.assertIn(("f_high", "r_high"), eligible)     # Δ=400 触上界，含端点

    def test_conflict_and_missing_return_cleared(self):
        bad = [solver.Probe("c1", "gw", "ds", 0, 10, 10, 10)]   # 区间 [0,10]
        other = [solver.Probe("c2", "gw", "ds", 0, 200, 210, 110)]  # L=100,U=200
        fl = [pairing.LogRecord("f1", "gw", 0, "/p", "forward")]
        rl = [pairing.LogRecord("r1", "ds", 100, "/p", "receive")]
        res = pairing.solve_pairing(forward_logs=fl, receive_logs=rl,
                                    probes=bad + other, latency_low=0, latency_high=250)
        self.assertEqual(res["status"], "conflict")
        self.assertEqual(res["max_pairs"], 0)
        self.assertEqual(res["confirmed_pairs"], [])
        self.assertTrue(res["conflicts"])

        res2 = pairing.solve_pairing(forward_logs=fl, receive_logs=rl,
                                     probes=[], latency_low=0, latency_high=250)
        self.assertEqual(res2["status"], "missing_evidence")
        self.assertEqual(res2["max_pairs"], 0)

    def test_too_many_logs_rejected(self):
        fl = [pairing.LogRecord(f"f{i}", "gw", i, "/p", "forward") for i in range(13)]
        rl = [pairing.LogRecord("r1", "ds", 100, "/p", "receive")]
        with self.assertRaises(ValueError):
            pairing.solve_pairing(forward_logs=fl, receive_logs=rl,
                                  probes=[], latency_low=0, latency_high=100)


# ---------------------------------------------------------------------------
# Flask API 全流程（使用 samples/ 下的配对样例）
# ---------------------------------------------------------------------------

class PairingApiTestCase(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app.testing = True
        self.client = self.app.test_client()

    def load_sample(self, key):
        resp = self.client.post("/api/workspace/load", json={"sample": key})
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        return resp.get_json()

    def solve_defaults(self, data, overrides=None):
        d = data["workspace"]["pairing_defaults"]
        body = {
            "forward_ids": d["forward_ids"],
            "receive_ids": d["receive_ids"],
            "latency_low": d["latency_low"],
            "latency_high": d["latency_high"],
        }
        if overrides:
            body.update(overrides)
        return self.client.post("/api/pairing/solve", json=body)

    def test_pairing_sample_wide_ambiguity_expectations(self):
        data = self.load_sample("pairing")
        ws = data["workspace"]
        self.assertEqual(len(ws["logs"]), 12)
        self.assertEqual(ws["pairing_defaults"]["latency_high"], 250)

        r = self.solve_defaults(data)
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        res = r.get_json()["result"]
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["skew_range_ms"], [60, 180])
        self.assertEqual(res["max_pairs"], 4)
        self.assertEqual(res["confirmed_count"], 2)
        confirmed = {(p["forward_id"], p["receive_id"]) for p in res["confirmed_pairs"]}
        self.assertEqual(confirmed, {
            ("log-gw-pay-fwd-01", "log-ds-pay-recv-01"),
            ("log-gw-pay-fwd-02", "log-ds-pay-recv-02"),
        })
        # K2,2 歧义块的两条直连边都不是强制边；Kuhn 确定性配法取交叉配对
        canon = {(p["forward_id"], p["receive_id"]) for p in res["matching"]}
        self.assertIn(("log-gw-pay-fwd-03", "log-ds-pay-recv-04"), canon)
        self.assertIn(("log-gw-pay-fwd-04", "log-ds-pay-recv-03"), canon)
        self.assertIsNone(res["canonical_common_skew_ms"])  # 交叉配法无公共 δ

        status_by_id = {l["id"]: l["status"] for l in res["logs"]}
        for lid in ("log-gw-pay-fwd-01", "log-ds-pay-recv-01",
                    "log-gw-pay-fwd-02", "log-ds-pay-recv-02"):
            self.assertEqual(status_by_id[lid], "confirmed", lid)
        for lid in ("log-gw-pay-fwd-03", "log-gw-pay-fwd-04",
                    "log-ds-pay-recv-03", "log-ds-pay-recv-04",
                    "log-gw-pay-fwd-05", "log-gw-pay-fwd-06",
                    "log-ds-pay-recv-05", "log-ds-pay-recv-06"):
            self.assertEqual(status_by_id[lid], "pending", lid)
        # 窗口外噪声日志没有候选边
        noise = {l["id"]: l for l in res["logs"] if l["id"].endswith(("fwd-05", "fwd-06", "recv-05", "recv-06"))}
        self.assertTrue(all(l["candidate_degree"] == 0 for l in noise.values()))

    def test_verify_tightens_then_withdraw_reverts(self):
        data = self.load_sample("pairing")
        r = self.solve_defaults(data).get_json()["result"]
        self.assertEqual(r["confirmed_count"], 2)

        # 提交一致直连补交 -> pending 期间配对仍用宽证据
        sup = self.client.post("/api/supplements", json={"sample": "supplement_ok"})
        self.assertEqual(sup.status_code, 200, sup.get_data(as_text=True))
        bid = sup.get_json()["batch"]["id"]
        r_pending = self.solve_defaults(data).get_json()["result"]
        self.assertEqual(r_pending["skew_range_ms"], [60, 180])
        self.assertEqual(r_pending["confirmed_count"], 2)

        # 校验生效 -> 紧区间 [118,140]，歧义块消解为 4 对全部确认
        ver = self.client.post(f"/api/supplements/{bid}/verify", json={})
        self.assertEqual(ver.status_code, 200)
        self.assertEqual(ver.get_json()["batch"]["status"], "verified")
        r_tight = self.solve_defaults(data).get_json()
        res = r_tight["result"]
        self.assertEqual(res["skew_range_ms"], [118, 140])
        self.assertEqual(res["max_pairs"], 4)
        self.assertEqual(res["confirmed_count"], 4)
        confirmed = {(p["forward_id"], p["receive_id"]) for p in res["confirmed_pairs"]}
        self.assertEqual(confirmed, {
            ("log-gw-pay-fwd-01", "log-ds-pay-recv-01"),
            ("log-gw-pay-fwd-02", "log-ds-pay-recv-02"),
            ("log-gw-pay-fwd-03", "log-ds-pay-recv-03"),
            ("log-gw-pay-fwd-04", "log-ds-pay-recv-04"),
        })
        self.assertEqual(res["canonical_common_skew_ms"], [118, 140])
        self.assertIn(bid, [b["id"] for b in r_tight["verified_batches"]])

        # 撤下生效批次 -> 回到宽证据与 2 对确认
        wd = self.client.post(f"/api/supplements/{bid}/withdraw", json={})
        self.assertEqual(wd.status_code, 200)
        self.assertEqual(wd.get_json()["batch"]["status"], "withdrawn")
        self.assertNotIn("probe-gw-ds-direct-ok", wd.get_json()["workspace"]["effective_probe_ids"])
        r_wide = self.solve_defaults(data).get_json()["result"]
        self.assertEqual(r_wide["skew_range_ms"], [60, 180])
        self.assertEqual(r_wide["confirmed_count"], 2)
        # 撤下的批次仍保留在工作区批次列表中（状态 withdrawn），可重新生效
        state = self.client.get("/api/state").get_json()["workspace"]
        wb = next(b for b in state["batches"] if b["id"] == bid)
        self.assertEqual(wb["status"], "withdrawn")

        # 重新生效 -> 再次收紧
        react = self.client.post(f"/api/supplements/{bid}/reactivate", json={})
        self.assertEqual(react.status_code, 200)
        self.assertEqual(react.get_json()["batch"]["status"], "verified")
        r_again = self.solve_defaults(data).get_json()["result"]
        self.assertEqual(r_again["skew_range_ms"], [118, 140])
        self.assertEqual(r_again["confirmed_count"], 4)

    def test_conflict_sample_clears_pairing_with_reason(self):
        data = self.load_sample("pairing_conflict")
        r = self.solve_defaults(data)
        self.assertEqual(r.status_code, 200)
        res = r.get_json()["result"]
        self.assertEqual(res["status"], "conflict")
        self.assertEqual(res["reason_code"], "probe_conflict")
        self.assertEqual(res["max_pairs"], 0)
        self.assertEqual(res["confirmed_pairs"], [])
        ids = res["conflicts"][0]["probe_ids"]
        self.assertIn("probe-gw-ds-conflict", ids)
        self.assertIn("probe-gw-relay-01", ids)
        self.assertTrue(res["message"])

    def test_noprobe_sample_clears_pairing_with_reason(self):
        data = self.load_sample("pairing_noprobe")
        r = self.solve_defaults(data)
        self.assertEqual(r.status_code, 200)
        res = r.get_json()["result"]
        self.assertEqual(res["status"], "missing_evidence")
        self.assertEqual(res["reason_code"], "skew_not_connected")
        self.assertEqual(res["max_pairs"], 0)
        self.assertEqual(res["matching"], [])
        self.assertIn("gateway-01", res["message"])

    def test_validation_errors(self):
        data = self.load_sample("pairing")
        d = data["workspace"]["pairing_defaults"]
        base = {"forward_ids": d["forward_ids"], "receive_ids": d["receive_ids"],
                "latency_low": 0, "latency_high": 250}

        # 每边超过 12 条：上限校验先于日志存在性校验，用 13 个任意 id 断言 400
        r = self.client.post("/api/pairing/solve", json={
            **base, "forward_ids": [f"x-{i}" for i in range(13)]})
        self.assertEqual(r.status_code, 400)
        self.assertIn("12", r.get_json()["error"])

        # 范围非法
        r = self.client.post("/api/pairing/solve", json={**base, "latency_low": 300, "latency_high": 100})
        self.assertEqual(r.status_code, 400)
        r = self.client.post("/api/pairing/solve", json={**base, "latency_low": "abc", "latency_high": 100})
        self.assertEqual(r.status_code, 400)

        # 未知日志 id
        r = self.client.post("/api/pairing/solve", json={**base, "forward_ids": ["nope"]})
        self.assertEqual(r.status_code, 400)
        self.assertIn("不存在", r.get_json()["error"])

        # 空选择
        r = self.client.post("/api/pairing/solve", json={**base, "forward_ids": []})
        self.assertEqual(r.status_code, 400)

    def test_solve_without_workspace_404(self):
        client = create_app().test_client()
        r = client.post("/api/pairing/solve", json={
            "forward_ids": ["a"], "receive_ids": ["b"],
            "latency_low": 0, "latency_high": 10})
        self.assertEqual(r.status_code, 404)

    def test_samples_list_includes_pairing_keys(self):
        r = self.client.get("/api/samples")
        keys = {s["key"] for s in r.get_json()["samples"]}
        self.assertIn("pairing", keys)
        self.assertIn("pairing_conflict", keys)
        self.assertIn("pairing_noprobe", keys)
        r2 = self.client.get("/api/samples/pairing")
        self.assertEqual(r2.status_code, 200)
        self.assertIn("logs", r2.get_json())

    def test_multipart_logs_upload_creates_pairing_workspace(self):
        logs = [
            {"id": "g1", "host": "gw-a", "ts_ms": 1000, "interface": "/api/x",
             "direction": "forward", "message": "fwd"},
            {"id": "d1", "host": "ds-b", "ts_ms": 1300, "interface": "/api/x",
             "direction": "receive", "message": "recv"},
        ]
        # 无探测：配对应返回缺证清空；但工作区与日志已建立、选择可解析。
        data = {"logs": (io.BytesIO(json.dumps(logs).encode()), "logs.json")}
        r = self.client.post("/api/workspace/upload", data=data,
                            content_type="multipart/form-data")
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        ws = r.get_json()["workspace"]
        self.assertEqual(len(ws["logs"]), 2)
        r2 = self.client.post("/api/pairing/solve", json={
            "forward_ids": ["g1"], "receive_ids": ["d1"],
            "latency_low": 0, "latency_high": 500})
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.get_json()["result"]["status"], "missing_evidence")


if __name__ == "__main__":
    unittest.main(verbosity=2)
