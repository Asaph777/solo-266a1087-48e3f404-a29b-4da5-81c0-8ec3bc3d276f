"""HTTP API：载入数据、反复核对事件对、补交探测与校验。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from flask import Blueprint, current_app, jsonify, request, session

from . import solver
from . import pairing
from .store import WorkspaceStore

bp = Blueprint("api", __name__, url_prefix="/api")

SAMPLES_DIR = Path(__file__).resolve().parent.parent / "samples"
SAMPLE_FILES = {
    "incident": ("incident.json", "主样例：网关重试 vs 下游断连（含两跳探测）"),
    "supplement_ok": ("supplement_ok.json", "补交样例：直连探测，校验通过后收紧范围"),
    "supplement_bad": ("supplement_bad.json", "补交样例：与原记录矛盾，校验应拦截"),
    "supplement_invalid": ("supplement_invalid.json", "补交样例：单条探测区间为空"),
    "pairing": ("pairing.json", "配对样例：同接口网关转发/下游接收日志（歧义配对 + 证据变化）"),
    "pairing_conflict": ("pairing_conflict.json", "配对样例：生效探测互相矛盾，配对应清空并说明"),
    "pairing_noprobe": ("pairing_noprobe.json", "配对样例：两侧主机间无探测连通，证据不足"),
}


def store() -> WorkspaceStore:
    return current_app.extensions["workspace_store"]


def load_sample_payload(name: str) -> dict[str, Any]:
    fname, _ = SAMPLE_FILES[name]
    path = SAMPLES_DIR / fname
    if not path.exists():
        raise FileNotFoundError(f"样例文件不存在: {fname}")
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def resolve_wid(payload: dict[str, Any] | None = None) -> str | None:
    wid = request.headers.get("X-Workspace-Id")
    if not wid and payload:
        wid = payload.get("wid")
    if not wid:
        wid = session.get("wid")
    return wid


def get_workspace_or_404(wid: str | None):
    ws = store().get(wid)
    if ws is None:
        return None, (jsonify({"error": "工作区不存在或已过期，请重新载入数据"}), 404)
    return ws, None


def parse_json_body() -> dict[str, Any]:
    data = request.get_json(silent=True)
    if data is None:
        return {}
    if not isinstance(data, dict):
        return {"_raw": data}
    return data


def create_workspace_from_payload(payload: dict[str, Any], *, source_kind: str = "upload",
                                  name: str | None = None):
    """从 JSON 载荷创建工作区；支持 sample 快捷方式与多种包结构。"""
    if payload.get("sample"):
        sample_name = str(payload["sample"])
        if sample_name not in SAMPLE_FILES:
            raise FileNotFoundError(f"未知样例: {sample_name}")
        payload = load_sample_payload(sample_name)
        source_kind = "sample"
        name = name or payload.get("name") or SAMPLE_FILES[sample_name][1]

    events_raw, probes_raw = solver.extract_records(payload)
    events, event_issues = solver.parse_events(events_raw)
    probes, probe_issues = solver.parse_probes(probes_raw)
    logs_raw = pairing.extract_log_records(payload)
    logs, log_issues = pairing.parse_logs(logs_raw)
    issues = event_issues + probe_issues + log_issues

    if not events and not logs:
        raise ValueError("没有解析到任何有效记录：事件需包含 id、host、ts_ms；"
                         "配对日志需包含 id、host、ts_ms 与 interface")
    # 探测允许为空（此时任何跨主机核对/配对都会提示缺证）。
    defaults = payload.get("pairing_defaults")
    pairing_defaults = defaults if isinstance(defaults, dict) else {}
    ws = store().create(
        name=name or str(payload.get("name") or "值班复盘"),
        events=events, probes=probes, parse_issues=issues, source_kind=source_kind,
        logs=logs, pairing_defaults=pairing_defaults,
    )
    session["wid"] = ws.id
    return ws, issues


@bp.get("/health")
def health():
    return jsonify({"ok": True, "service": "clock-order-review", "model": "fixed-offset-diff-constraints"})


@bp.get("/samples")
def list_samples():
    return jsonify({
        "samples": [{"key": k, "file": v[0], "description": v[1]}
                    for k, v in SAMPLE_FILES.items()],
    })


@bp.get("/samples/<name>")
def get_sample(name: str):
    if name not in SAMPLE_FILES:
        return jsonify({"error": f"未知样例: {name}"}), 404
    return jsonify(load_sample_payload(name))


@bp.post("/workspace/load")
def workspace_load():
    try:
        payload = parse_json_body()
        ws, issues = create_workspace_from_payload(payload)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except FileNotFoundError as e:
        return jsonify({"error": str(e)}), 404
    return jsonify({"wid": ws.id, "issues": issues, "workspace": ws.to_view()})


@bp.post("/workspace/upload")
def workspace_upload():
    """multipart 上传：bundle（合并 JSON）或 events/probes 两个文件。"""
    try:
        bundle_file = request.files.get("bundle")
        events_file = request.files.get("events")
        probes_file = request.files.get("probes")
        logs_file = request.files.get("logs")

        payload: dict[str, Any] = {}
        if bundle_file is not None:
            try:
                payload = json.loads(bundle_file.read().decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError) as e:
                return jsonify({"error": f"合并包 JSON 解析失败: {e}"}), 400
            if not isinstance(payload, dict):
                return jsonify({"error": "合并包必须是 JSON 对象，含 events 与 probes"}), 400
        else:
            if events_file is not None:
                try:
                    ev_data = json.loads(events_file.read().decode("utf-8"))
                except (json.JSONDecodeError, UnicodeDecodeError) as e:
                    return jsonify({"error": f"事件日志 JSON 解析失败: {e}"}), 400
                payload["events"] = ev_data if isinstance(ev_data, list) else ev_data.get("events", [])
            if probes_file is not None:
                try:
                    pr_data = json.loads(probes_file.read().decode("utf-8"))
                except (json.JSONDecodeError, UnicodeDecodeError) as e:
                    return jsonify({"error": f"探测记录 JSON 解析失败: {e}"}), 400
                payload["probes"] = pr_data if isinstance(pr_data, list) else pr_data.get("probes", [])
            if logs_file is not None:
                try:
                    lg_data = json.loads(logs_file.read().decode("utf-8"))
                except (json.JSONDecodeError, UnicodeDecodeError) as e:
                    return jsonify({"error": f"配对日志 JSON 解析失败: {e}"}), 400
                payload["logs"] = lg_data if isinstance(lg_data, list) else lg_data.get("logs", [])

        if not payload:
            return jsonify({"error": "请上传 bundle 合并包，或分别上传 events 与 probes 文件"}), 400

        ws, issues = create_workspace_from_payload(
            payload, source_kind="upload",
            name=request.form.get("name") or "上传的复盘数据",
        )
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"wid": ws.id, "issues": issues, "workspace": ws.to_view()})


@bp.get("/state")
def get_state():
    payload = parse_json_body() if request.method == "POST" else {}
    ws, err = get_workspace_or_404(resolve_wid(payload))
    if err is not None:
        # 首次访问时前端允许 workspace 为 null。
        return jsonify({"workspace": None})
    return jsonify({"wid": ws.id, "workspace": ws.to_view()})


@bp.post("/check")
def check_pair():
    payload = parse_json_body()
    wid = resolve_wid(payload)
    ws, err = get_workspace_or_404(wid)
    if err is not None:
        return err
    a_id = payload.get("event_a") or payload.get("event_a_id")
    b_id = payload.get("event_b") or payload.get("event_b_id")
    if not a_id or not b_id:
        return jsonify({"error": "请提供 event_a 与 event_b"}), 400
    if a_id == b_id:
        return jsonify({"error": "请选择两条不同的事件"}), 400
    if a_id not in ws.events_by_id() or b_id not in ws.events_by_id():
        return jsonify({"error": "选择的事件不存在"}), 400

    by_id = ws.events_by_id()
    base_result = solver.evaluate_pair(by_id, ws.base_probes, a_id, b_id)
    effective = ws.effective_probes()
    result = solver.evaluate_pair(by_id, effective, a_id, b_id)

    using_merged = any(b.status == "verified" for b in ws.batches)
    response = {
        "wid": ws.id,
        "event_a_id": a_id,
        "event_b_id": b_id,
        "result": result,
        "base_result": base_result,
        "using": "merged" if using_merged else "original",
        "effective_probe_ids": [p.id for p in effective],
        "pending_batches": [{"id": b.id, "filename": b.filename}
                            for b in ws.pending_batches()],
        "verified_batches": [{"id": b.id, "filename": b.filename,
                              "verified_at": b.verified_at}
                             for b in ws.batches if b.status == "verified"],
    }
    # 合并记录若出现矛盾（理论上校验已拦截，此处为防御性兜底），
    # 明确给出保留的原结论。
    if result.get("status") == solver.CONFLICT:
        response["preserved_result"] = base_result
        response["preserved_note"] = "合并记录存在矛盾，已列出相互冲突的探测；当前保留原记录结论。"
    return jsonify(response)


# ---------------------------------------------------------------------------
# 同接口日志配对（请求标识缺失时串联网关转发与下游接收两侧日志）
# ---------------------------------------------------------------------------

def _parse_latency_range(payload: dict[str, Any]) -> tuple[int, int] | None:
    """从请求体解析单程耗时范围 [low, high]（整数毫秒，含端点）。"""
    raw_range = payload.get("latency_range")
    if isinstance(raw_range, (list, tuple)) and len(raw_range) == 2:
        low_v, high_v = raw_range[0], raw_range[1]
    else:
        low_v = payload.get("latency_low", payload.get("lat_lo",
                              payload.get("latency_min", payload.get("range_low"))))
        high_v = payload.get("latency_high", payload.get("lat_hi",
                               payload.get("latency_max", payload.get("range_high"))))
    low = solver._coerce_ms(low_v) if low_v is not None else None
    high = solver._coerce_ms(high_v) if high_v is not None else None
    if low is None or high is None:
        return None
    return low, high


@bp.post("/pairing/solve")
def pairing_solve():
    payload = parse_json_body()
    wid = resolve_wid(payload)
    ws, err = get_workspace_or_404(wid)
    if err is not None:
        return err

    forward_ids = payload.get("forward_ids") or payload.get("gw_log_ids") or []
    receive_ids = payload.get("receive_ids") or payload.get("ds_log_ids") or []
    if not isinstance(forward_ids, list) or not isinstance(receive_ids, list):
        return jsonify({"error": "forward_ids 与 receive_ids 必须是 ID 数组"}), 400
    # 去重保序后再做每边 12 条上限校验。
    forward_ids = list(dict.fromkeys(str(x) for x in forward_ids))
    receive_ids = list(dict.fromkeys(str(x) for x in receive_ids))
    if not forward_ids or not receive_ids:
        return jsonify({"error": "请至少各选择一条网关转发日志与下游接收日志"}), 400
    if len(forward_ids) > pairing.MAX_SIDE_LOGS or len(receive_ids) > pairing.MAX_SIDE_LOGS:
        return jsonify({"error": f"每边最多选择 {pairing.MAX_SIDE_LOGS} 条日志"
                                 f"（当前转发 {len(forward_ids)} / 接收 {len(receive_ids)}）"}), 400

    lat_range = _parse_latency_range(payload)
    if lat_range is None:
        return jsonify({"error": "请填写合法的单程耗时毫秒范围（两个整数，含端点）"}), 400
    lat_low, lat_high = lat_range
    if lat_low > lat_high:
        return jsonify({"error": f"单程耗时范围下界不能大于上界：[{lat_low}, {lat_high}]"}), 400

    logs_by_id = ws.logs_by_id()
    missing = [i for i in forward_ids + receive_ids if i not in logs_by_id]
    if missing:
        return jsonify({"error": f"所选日志不存在于当前工作区：{', '.join(missing[:8])}"}), 400

    forward_logs = [logs_by_id[i] for i in forward_ids]
    receive_logs = [logs_by_id[i] for i in receive_ids]
    effective = ws.effective_probes()

    try:
        result = pairing.solve_pairing(
            forward_logs=forward_logs,
            receive_logs=receive_logs,
            probes=effective,
            latency_low=lat_low,
            latency_high=lat_high,
        )
    except ValueError as e:
        return jsonify({"error": str(e)}), 400

    return jsonify({
        "wid": ws.id,
        "result": result,
        "effective_probe_ids": [p.id for p in effective],
        "verified_batches": [{"id": b.id, "filename": b.filename}
                             for b in ws.active_verified_batches()],
        "withdrawn_batches": [{"id": b.id, "filename": b.filename}
                              for b in ws.withdrawn_batches()],
    })


@bp.post("/supplements")
def add_supplement():
    wid = request.headers.get("X-Workspace-Id") or session.get("wid")
    payload: dict[str, Any] = {}
    raw_probes: list[Any] | None = None
    filename = "补交探测.json"

    if request.files.get("probes") is not None:
        f = request.files["probes"]
        filename = f.filename or filename
        try:
            data = json.loads(f.read().decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            return jsonify({"error": f"补交探测 JSON 解析失败: {e}"}), 400
        raw_probes = data if isinstance(data, list) else data.get("probes", [])
        wid = request.form.get("wid") or wid
    else:
        payload = parse_json_body()
        wid = payload.get("wid") or wid
        if payload.get("sample"):
            try:
                sample = load_sample_payload(str(payload["sample"]))
            except (KeyError, FileNotFoundError) as e:
                return jsonify({"error": f"未知补交样例: {payload.get('sample')}"}), 404
            raw_probes = sample.get("probes", [])
            filename = SAMPLE_FILES.get(str(payload["sample"]), ("", ""))[0]
        else:
            raw_probes = payload.get("probes")
            filename = payload.get("filename") or filename

    ws, err = get_workspace_or_404(wid)
    if err is not None:
        return err
    if not isinstance(raw_probes, list) or not raw_probes:
        return jsonify({"error": "补交探测需要是非空的 probes 数组"}), 400

    batch = store().add_batch(ws, filename=filename, raw_probes=raw_probes)
    return jsonify({
        "wid": ws.id,
        "batch": batch.to_view(),
        "workspace": ws.to_view(),
        "notice": "补交探测已提交，状态为待校验；校验完成前核对仍使用原记录。",
    })


@bp.post("/supplements/<batch_id>/verify")
def verify_supplement(batch_id: str):
    payload = parse_json_body()
    ws, err = get_workspace_or_404(resolve_wid(payload))
    if err is not None:
        return err
    batch = store().verify_batch(ws, batch_id)
    if batch is None:
        return jsonify({"error": "补交批次不存在"}), 404
    return jsonify({
        "wid": ws.id,
        "batch": batch.to_view(),
        "workspace": ws.to_view(),
    })


@bp.post("/supplements/<batch_id>/discard")
def discard_supplement(batch_id: str):
    payload = parse_json_body()
    ws, err = get_workspace_or_404(resolve_wid(payload))
    if err is not None:
        return err
    if not store().discard_batch(ws, batch_id):
        return jsonify({"error": "补交批次不存在"}), 404
    return jsonify({"wid": ws.id, "workspace": ws.to_view()})


@bp.post("/supplements/<batch_id>/withdraw")
def withdraw_supplement(batch_id: str):
    """撤下一个已生效批次：它立即退出有效探测集，配对/核对按新证据重算。"""
    payload = parse_json_body()
    ws, err = get_workspace_or_404(resolve_wid(payload))
    if err is not None:
        return err
    batch = store().withdraw_batch(ws, batch_id)
    if batch is None:
        return jsonify({"error": "补交批次不存在"}), 404
    return jsonify({
        "wid": ws.id,
        "batch": batch.to_view(),
        "workspace": ws.to_view(),
        "notice": "生效批次已撤下，当前核对与配对只使用原记录与其余生效批次。",
    })


@bp.post("/supplements/<batch_id>/reactivate")
def reactivate_supplement(batch_id: str):
    """重新生效一个被撤下的批次（重新做全局一致性校验）。"""
    payload = parse_json_body()
    ws, err = get_workspace_or_404(resolve_wid(payload))
    if err is not None:
        return err
    batch, conflict_report = store().reactivate_batch(ws, batch_id)
    if batch is None:
        return jsonify({"error": "补交批次不存在"}), 404
    resp: dict[str, Any] = {
        "wid": ws.id,
        "batch": batch.to_view(),
        "workspace": ws.to_view(),
    }
    if conflict_report is not None:
        resp["notice"] = "重新生效未通过：合并后探测矛盾，批次保持撤下。"
        resp["conflicts"] = conflict_report.get("conflicts", [])
    else:
        resp["notice"] = "批次已重新生效。"
    return jsonify(resp)
