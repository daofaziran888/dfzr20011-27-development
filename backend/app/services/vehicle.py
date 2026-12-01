"""巡护船艇领域服务：船艇状态、出航/回航同步与船艇缺口回执办理。

迟到回航先在这里同步到船艇，再由任务派发按当时的班组回查原缺口。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.services import vessel_ledger
from app.services.base import BaseModuleService
from app.services.vessel_gap import service as vessel_gap
from app.store import store


class VehicleService(BaseModuleService):
    MODULE = "vehicle"
    ENTITY = "船艇记录"
    OPERATION_TERM = "登记出航"
    ACTION_HOLD = None
    LIST_FIELDS = ["船艇编号", "船艇类型", "巡航里程", "油料余量", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["船艇编号", "船艇类型", "巡航里程"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {
        "登记出航": "已确认",
        "同步回航": "已确认",
        "提交确认": "待确认",
        "撤回记录": "已撤回",
    }
    NEGATIVE_ACTIONS = ["撤回记录"]
    EXTRA_FIELDS = ["出航状态", "任务时段", "回航时间"]

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        entry, missing = super()._create_entry(values)
        if entry is None:
            return entry, missing
        for field in self.EXTRA_FIELDS:
            if field in values and field not in entry:
                entry[field] = values[field]
        if not entry.get("出航状态"):
            entry["出航状态"] = "在港"
        if not entry.get("任务时段"):
            entry["任务时段"] = ""
        if not entry.get("回航时间"):
            entry["回航时间"] = ""
        return entry, missing

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        if action in ("登记出航", "同步回航"):
            # 基类 run_action 已经开了本模块写事务，直接复用。
            return self._run_voyage_action(entry_id, action)
        return super()._run_action(entry_id, action)

    def _run_voyage_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"船艇记录 {entry_id} 不存在或已归档"
        now = datetime.now()
        if action == "登记出航":
            if entry.get("出航状态") == "回航中":
                return entry, f"船艇 {entry.get('船艇编号')} 仍在回航途中，需先同步回航"
            entry["出航状态"] = "出航"
            entry["任务时段"] = entry.get("任务时段") or entry.get("备注说明", "")
            entry["回航时间"] = ""
            entry["status"] = "已确认"
            entry["pending"] = False
            return entry, f"船艇 {entry.get('船艇编号')} 已登记出航"
        # 同步回航：迟到回航也要按实际时间落到船艇记录上。
        entry["出航状态"] = "在港"
        # 迟到回航按实际到港时间记，后续仍按这个时间判断是否赶得上原时段。
        entry["回航时间"] = (entry.get("回航时间") or "").strip() or now.isoformat(timespec="minutes")
        entry["任务时段"] = ""
        entry["status"] = "已确认"
        entry["pending"] = False
        entry["abnormal"] = False
        vessel_ledger.ledger.record(
            dispatch_id=int(entry.get("当前任务") or 0),
            commit_type="回航同步",
            vessel_id=entry_id,
            vessel_no=str(entry.get("船艇编号") or ""),
            boat_state="在港",
            operator=str(entry.get("负责人") or ""),
            note=f"回航时间 {now:%H:%M}；记录时间为 {entry['回航时间']}",
        )
        return entry, (
            f"船艇 {entry.get('船艇编号')} 回航已同步（{now:%H:%M}），"
            "可到任务派发回查原缺口是否仍归当班"
        )

    def vessel_gap_queue(
        self,
        shift: str | None = None,
        station: str | None = None,
        only_shift: bool = False,
    ) -> list[dict]:
        return vessel_gap.queue(shift=shift, station=station, only_shift=only_shift)

    def assign_gap(
        self,
        receipt_id: int,
        *,
        vessel_id: int | None = None,
        vessel_no: str | None = None,
        operator: str = "",
        shift: str = "",
    ) -> tuple[dict | None, str, bool]:
        return vessel_gap.assign(
            receipt_id,
            vessel_id=vessel_id,
            vessel_no=vessel_no,
            operator=operator,
            shift=shift,
        )

    def check_gap(self, receipt_id: int) -> tuple[dict | None, str]:
        return vessel_gap.check(receipt_id)

    def has_open_gap(self, entry_id: int) -> bool:
        receipts = vessel_gap.list_receipts(dispatch_id=entry_id, include_resolved=False)
        return bool(receipts)
