"""任务派发领域服务：派发任务时生成船艇缺口回执，办理分配后登记船号。

无船巡护先生成缺口回执，再由巡护船艇侧继续办理；回执与船号承诺分开保存，
任务改班后仍可回查此前申请。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.vessel_gap import service as vessel_gap
from app.store import store


class DispatchService(BaseModuleService):
    MODULE = "dispatch"
    ENTITY = "任务单"
    OPERATION_TERM = "派发任务"
    ACTION_HOLD = None
    LIST_FIELDS = ["任务内容", "指派人员", "执行时段", "完成状态", "登记编号", "负责人", "生效版本", "备注说明", "滩口", "值守班次"]
    REQUIRED_FIELDS = ["任务内容", "指派人员", "执行时段"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {
        "派发任务": "已确认",
        "提交确认": "待确认",
        "撤回记录": "已撤回",
    }
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        if action == "生成船艇缺口回执":
            entry = store.find(self.MODULE, entry_id)
            if entry is None:
                return None, f"任务单 {entry_id} 不存在或已归档"
            if entry.get("status") == "已撤回":
                return None, f"任务单 {entry_id} 已撤回，不能生成船艇缺口回执"
            receipt, message = vessel_gap.create_receipt(
                dispatch_id=entry_id,
                station=str(entry.get("滩口") or ""),
                window_text=str(entry.get("执行时段") or ""),
                operator=str(entry.get("负责人") or ""),
                shift=str(entry.get("值守班次") or ""),
            )
            if receipt is None:
                return None, message
            return entry, message

        entry, message = super()._run_action(entry_id, action)
        if entry and action == "派发任务":
            receipt, receipt_message = vessel_gap.create_receipt(
                dispatch_id=entry_id,
                station=str(entry.get("滩口") or ""),
                window_text=str(entry.get("执行时段") or ""),
                operator=str(entry.get("负责人") or ""),
                shift=str(entry.get("值守班次") or ""),
            )
            if receipt:
                message += f"，{receipt_message}"
            else:
                message += f"，但缺口回执未生成：{receipt_message}"
        if entry and action == "撤回记录":
            closed = vessel_gap.close_for_dispatch(
                entry_id, "任务已撤回，缺口回执一并退回"
            )
            if closed:
                message += f"，已退回 {closed} 张未办结的船艇缺口回执"
        return entry, message

    def vessel_gap(self, entry_id: int) -> dict[str, Any] | None:
        return vessel_gap.dispatch_gaps(entry_id)
