"""复盘工作区与补交探测的状态管理（进程内存储，单 worker 部署）。

状态机
------
* 初始上传的事件与探测构成 ``base_probes``，即“原记录”。
* 每次补交生成一个 ``pending`` 批次：校验完成前，核对始终使用
  ``base_probes`` + 已 ``verified`` 的历史批次，pending 批次不参与推算。
* 执行校验时，把候选合并集（原记录 + 已通过批次 + 本批次）交给
  solver 做全局一致性检查：
    - 通过 => 批次 ``verified``，此后核对使用合并记录；
    - 失败 => 批次 ``rejected``，返回相互冲突的探测，有效记录保持不变，
      原结论继续保留。
"""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from . import solver
from . import pairing


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


@dataclass
class SupplementBatch:
    id: str
    filename: str
    probes: list[solver.Probe]
    issues: list[dict[str, str]]
    created_at: str
    status: str = "pending"          # pending | verified | rejected | withdrawn
    verified_at: str | None = None
    withdrawn_at: str | None = None
    verification: dict[str, Any] | None = None

    def to_view(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "filename": self.filename,
            "status": self.status,
            "created_at": self.created_at,
            "verified_at": self.verified_at,
            "withdrawn_at": self.withdrawn_at,
            "probe_count": len(self.probes),
            "probe_ids": [p.id for p in self.probes],
            "probes": [p.to_view() for p in self.probes],
            "issues": self.issues,
            "verification": self.verification,
        }


@dataclass
class Workspace:
    id: str
    name: str
    created_at: str
    events: list[solver.Event]
    base_probes: list[solver.Probe]
    parse_issues: list[dict[str, str]] = field(default_factory=list)
    source_kind: str = "upload"      # sample | upload
    batches: list[SupplementBatch] = field(default_factory=list)
    # 同接口两侧日志配对用的结构化日志（网关转发 / 下游接收）。
    logs: list[pairing.LogRecord] = field(default_factory=list)
    # 样例自带的配对面板默认选择与耗时范围（前端载入后自动应用并重算）。
    pairing_defaults: dict[str, Any] = field(default_factory=dict)

    def events_by_id(self) -> dict[str, solver.Event]:
        return {e.id: e for e in self.events}

    def logs_by_id(self) -> dict[str, pairing.LogRecord]:
        return {l.id: l for l in self.logs}

    def effective_probes(self) -> list[solver.Probe]:
        """当前核对应使用的探测：原记录 + 所有校验通过且未被撤下的补交批次。

        ``withdrawn``（已生效但被值班员撤下）与 ``rejected`` / ``pending``
        一样不参与推算；撤下是可逆的（可重新生效），批次记录保留。
        """
        probes = list(self.base_probes)
        for b in self.batches:
            if b.status == "verified":
                probes.extend(b.probes)
        return probes

    def pending_batches(self) -> list[SupplementBatch]:
        return [b for b in self.batches if b.status == "pending"]

    def active_verified_batches(self) -> list[SupplementBatch]:
        return [b for b in self.batches if b.status == "verified"]

    def withdrawn_batches(self) -> list[SupplementBatch]:
        return [b for b in self.batches if b.status == "withdrawn"]

    def to_view(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "created_at": self.created_at,
            "source_kind": self.source_kind,
            "events": [e.to_view() for e in self.events],
            "logs": [l.to_view() for l in self.logs],
            "pairing_defaults": self.pairing_defaults,
            "probes": [p.to_view() for p in self.base_probes],
            "parse_issues": self.parse_issues,
            "batches": [b.to_view() for b in self.batches],
            "effective_probe_ids": [p.id for p in self.effective_probes()],
            "graph": solver.summarize_probe_graph(self.effective_probes()),
            "base_graph": solver.summarize_probe_graph(self.base_probes),
        }


class WorkspaceStore:
    def __init__(self) -> None:
        self._workspaces: dict[str, Workspace] = {}
        self._lock = threading.RLock()

    def create(self, *, name: str, events: list[solver.Event],
               probes: list[solver.Probe], parse_issues: list[dict[str, str]] | None = None,
               source_kind: str = "upload",
               logs: list[pairing.LogRecord] | None = None,
               pairing_defaults: dict[str, Any] | None = None) -> Workspace:
        ws = Workspace(
            id=_new_id("ws"),
            name=name or "未命名复盘",
            created_at=_now(),
            events=events,
            base_probes=probes,
            parse_issues=parse_issues or [],
            source_kind=source_kind,
            logs=logs or [],
            pairing_defaults=pairing_defaults or {},
        )
        with self._lock:
            self._workspaces[ws.id] = ws
        return ws

    def get(self, wid: str | None) -> Workspace | None:
        if not wid:
            return None
        with self._lock:
            return self._workspaces.get(wid)

    def add_batch(self, ws: Workspace, *, filename: str,
                  raw_probes: list[Any]) -> SupplementBatch:
        probes, issues = solver.parse_probes(
            raw_probes, source="supplement",
        )
        # 重新打上批次 id（parse 时还没有批次号）。
        batch_id = _new_id("sup")
        probes = [
            solver.Probe(
                id=p.id, src=p.src, dst=p.dst,
                t_req_send_src=p.t_req_send_src,
                t_req_recv_dst=p.t_req_recv_dst,
                t_resp_send_dst=p.t_resp_send_dst,
                t_resp_recv_src=p.t_resp_recv_src,
                source="supplement", batch_id=batch_id,
            )
            for p in probes
        ]
        batch = SupplementBatch(
            id=batch_id, filename=filename or "补交探测",
            probes=probes, issues=issues, created_at=_now(),
        )
        with self._lock:
            ws.batches.append(batch)
        return batch

    def verify_batch(self, ws: Workspace, batch_id: str) -> SupplementBatch | None:
        with self._lock:
            batch = next((b for b in ws.batches if b.id == batch_id), None)
            if batch is None:
                return None
            candidate = ws.base_probes + [
                p for b in ws.batches if b.status == "verified" for p in b.probes
            ] + batch.probes
            report = solver.find_conflicts(candidate)

            blocking_issues = [i for i in batch.issues
                              if i.get("code") in ("probe_not_object", "probe_host_missing",
                                                   "probe_time_invalid")]
            if not report["feasible"] or blocking_issues:
                batch.status = "rejected"
                batch.verified_at = _now()
                batch.verification = {
                    "ok": False,
                    "reason": "conflict" if not report["feasible"] else "invalid_records",
                    "message": ("校验未通过：合并后的探测记录存在矛盾，"
                                "未并入有效记录；原结论继续保留。"
                                if not report["feasible"]
                                else "校验未通过：补交探测存在无法解析或关键字段缺失的记录。"),
                    "conflicts": report["conflicts"],
                    "structural_issues": report["structural_issues"],
                    "blocking_issues": blocking_issues,
                    "candidate_probe_ids": [p.id for p in candidate],
                    "merged_probe_count": len(candidate),
                }
            else:
                batch.status = "verified"
                batch.verified_at = _now()
                batch.verification = {
                    "ok": True,
                    "message": "校验通过：补交探测与原记录及已通过的补交记录一致，"
                                "已合并，后续核对使用合并后的记录。",
                    "conflicts": [],
                    "candidate_probe_ids": [p.id for p in candidate],
                    "merged_probe_count": len(candidate),
                }
            return batch

    def discard_batch(self, ws: Workspace, batch_id: str) -> bool:
        with self._lock:
            before = len(ws.batches)
            ws.batches = [b for b in ws.batches if b.id != batch_id]
            return len(ws.batches) < before

    def withdraw_batch(self, ws: Workspace, batch_id: str) -> SupplementBatch | None:
        """把一个已生效（verified）批次撤下：不再参与有效探测，记录保留。"""
        with self._lock:
            batch = next((b for b in ws.batches if b.id == batch_id), None)
            if batch is None:
                return None
            if batch.status != "verified":
                return batch  # 非生效批次无需撤下，原样返回
            batch.status = "withdrawn"
            batch.withdrawn_at = _now()
            batch.verification = {
                **(batch.verification or {}),
                "withdrawn": True,
                "withdrawn_at": batch.withdrawn_at,
                "message": "该生效批次已被值班员撤下，不再参与核对与配对推算；"
                           "可在批次卡片上重新生效或丢弃。",
            }
            return batch

    def reactivate_batch(self, ws: Workspace, batch_id: str) -> tuple[SupplementBatch | None, dict[str, Any] | None]:
        """重新生效一个被撤下的批次；重新做全局一致性校验。

        返回 ``(batch, conflict_report)``：若重新合并后出现矛盾，批次保持
        ``withdrawn`` 并返回冲突报告；成功则回到 ``verified``。
        """
        with self._lock:
            batch = next((b for b in ws.batches if b.id == batch_id), None)
            if batch is None:
                return None, None
            if batch.status != "withdrawn":
                return batch, None
            candidate = ws.base_probes + [
                p for b in ws.batches
                if b.status == "verified" for p in b.probes
            ] + batch.probes
            report = solver.find_conflicts(candidate)
            if not report["feasible"]:
                batch.verification = {
                    **(batch.verification or {}),
                    "reactivate_blocked": True,
                    "message": "重新生效失败：与当前其他有效探测合并后出现矛盾，批次保持撤下。",
                    "conflicts": report["conflicts"],
                }
                return batch, report
            batch.status = "verified"
            batch.withdrawn_at = None
            batch.verification = {
                **(batch.verification or {}),
                "withdrawn": False,
                "reactivated_at": _now(),
                "message": "批次已重新生效，与当前有效记录一致，后续核对与配对使用合并记录。",
                "conflicts": [],
            }
            return batch, None
