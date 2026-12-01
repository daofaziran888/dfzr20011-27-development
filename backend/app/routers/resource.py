"""统一资源接口：查询、导出、登记和动作按模块 key 分派到领域服务。
新增跨模块查询和离线同步接口。"""
from __future__ import annotations

import csv
import io
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from app.schemas import ActionPayload, ActionResult, EntryPayload, PageResult
from app.services import service_for
from app.store import store
from app.services.offline_sync import OfflineSyncService
from app.services.patrol_route import PatrolRouteService
from app.services.pollution import PollutionService
from app.services.water_sample import WaterSampleService
from app.services.photo import PhotoService
from app.services.species import SpeciesService
from app.services.marker import MarkerService
from app.services.report import ReportService
from app.services.vehicle import VehicleService
from app.services.vessel_gap import service as vessel_gap_service

router = APIRouter(prefix="/api", tags=["业务资源"])


def require_service(module: str):
    service = service_for(module)
    if service is None:
        raise HTTPException(status_code=404, detail=f"未知业务模块：{module}")
    return service


# ── 固定路径必须在 /api/{module} 之前注册，否则会被动态路径抢先匹配 ──

@router.get("/dispatch/{entry_id}/vessel-gap")
def dispatch_vessel_gap(entry_id: int, shift: str | None = Query(default=None)) -> dict[str, Any]:
    """任务派发查看原缺口：含此前申请、改班对比和已承诺船号。"""
    detail = vessel_gap_service.dispatch_gaps(entry_id, current_shift=shift)
    if detail is None:
        raise HTTPException(status_code=404, detail=f"任务单 {entry_id} 不存在或已归档")
    return detail


@router.get("/dispatch/{entry_id}/vessel-availability")
def dispatch_vessel_availability(
    entry_id: int,
    window: str | None = Query(default=None),
    station: str = Query(default=""),
) -> dict[str, Any]:
    """按任务时段核对船艇；读取失败与确实无船分别返回。"""
    if store.find("dispatch", entry_id) is None:
        raise HTTPException(status_code=404, detail=f"任务单 {entry_id} 不存在或已归档")
    return vessel_gap_service.preview(entry_id, window, station=station)


@router.get("/vessel-gap/queue")
def vessel_gap_queue(
    shift: str | None = Query(default=None),
    station: str | None = Query(default=None),
    only_shift: bool = Query(default=False),
) -> dict[str, Any]:
    """仍等船的回执；值守员回到手机先看这里。"""
    items = vessel_gap_service.queue(shift=shift, station=station, only_shift=only_shift)
    return {"items": items, "total": len(items)}


@router.get("/vehicle/{entry_id}/vessel-gap-queue")
def vehicle_gap_queue(
    entry_id: int,
    shift: str | None = Query(default=None),
) -> list[dict[str, Any]]:
    """巡护船艇按缺口回执继续办理分配。"""
    if store.find("vehicle", entry_id) is None:
        raise HTTPException(status_code=404, detail=f"船艇记录 {entry_id} 不存在或已归档")
    return VehicleService().vessel_gap_queue(shift=shift)


@router.get("/vessel-gap")
def list_vessel_gaps(
    dispatch_id: int | None = Query(default=None),
    station: str | None = Query(default=None),
    state: str | None = Query(default=None),
    shift: str | None = Query(default=None),
    include_resolved: bool = Query(default=True),
) -> dict[str, Any]:
    items = vessel_gap_service.list_receipts(
        dispatch_id=dispatch_id,
        station=station,
        state=state,
        shift=shift,
        include_resolved=include_resolved,
    )
    return {"items": items, "total": len(items)}


@router.get("/vessel-gap/{receipt_id}")
def get_vessel_gap(receipt_id: int) -> dict[str, Any]:
    receipt = vessel_gap_service.get_receipt(receipt_id)
    if receipt is None:
        raise HTTPException(status_code=404, detail=f"回执 {receipt_id} 不存在")
    return vessel_gap_service.present(receipt)


@router.post("/dispatch/{entry_id}/vessel-gap")
def create_vessel_gap(
    entry_id: int,
    station: str = Query(default=""),
    window: str | None = Query(default=None),
    operator: str = Query(default=""),
    shift: str = Query(default=""),
) -> ActionResult:
    """为无船巡护申请生成船艇缺口回执。"""
    receipt, message = vessel_gap_service.create_receipt(
        dispatch_id=entry_id,
        station=station,
        window_text=window,
        operator=operator,
        shift=shift,
    )
    return ActionResult(ok=receipt is not None, message=message, entry=receipt)


@router.post("/vessel-gap/{receipt_id}/check")
def check_vessel_gap(receipt_id: int) -> ActionResult:
    receipt, message = vessel_gap_service.check(receipt_id)
    return ActionResult(ok=receipt is not None, message=message, entry=receipt)


@router.post("/vessel-gap/{receipt_id}/assign")
def assign_vessel_gap(receipt_id: int, payload: dict[str, Any]) -> ActionResult:
    """正式承诺船号；同一船在重叠时段只能承诺给一个任务。"""
    receipt, message, ok = vessel_gap_service.assign(
        receipt_id,
        vessel_id=payload.get("vessel_id"),
        vessel_no=payload.get("vessel_no"),
        operator=str(payload.get("operator") or ""),
        shift=str(payload.get("shift") or ""),
    )
    return ActionResult(ok=ok, message=message, entry=receipt)


@router.get("/{module}", response_model=PageResult[dict])
def list_entries(
    module: str,
    request: Request,
    keyword: str | None = Query(default=None),
    status: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=200),
) -> PageResult[dict]:
    service = require_service(module)
    filters = {
        key: value.strip()
        for key, value in request.query_params.items()
        if key in service.LIST_FIELDS and value.strip()
    }
    items, total = service.list_entries(
        filters=filters, keyword=keyword, status=status, page=page, size=size)
    return PageResult(items=items, total=total, page=page, size=size)


@router.get("/{module}/export")
def export_entries(
    module: str,
    request: Request,
    keyword: str | None = Query(default=None),
    status: str | None = Query(default=None),
) -> StreamingResponse:
    service = require_service(module)
    filters = {
        key: value.strip()
        for key, value in request.query_params.items()
        if key in service.LIST_FIELDS and value.strip()
    }
    items, _ = service.list_entries(
        filters=filters, keyword=keyword, status=status, page=1, size=1_000_000)
    output = io.StringIO()
    output.write("\ufeff")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(["id", *service.LIST_FIELDS, "status"])
    for item in items:
        values = [item.get("id"), *(item.get(field, "") for field in service.LIST_FIELDS),
                  item.get("status", "")]
        writer.writerow([
            "'" + str(value) if str(value or "").startswith(("=", "+", "-", "@")) else value
            for value in values
        ])
    return StreamingResponse(
        iter([output.getvalue()]), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{module}.csv"'},
    )


@router.get("/{module}/{entry_id}", response_model=dict)
def get_entry(module: str, entry_id: int) -> dict[str, Any]:
    service = require_service(module)
    entry = service.get_entry(entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"{service.ENTITY} {entry_id} 不存在或已归档")
    return entry


@router.post("/{module}", response_model=ActionResult)
def create_entry(module: str, payload: EntryPayload) -> ActionResult:
    service = require_service(module)
    entry, missing = service.create_entry(payload.values)
    if missing:
        return ActionResult(ok=False, message=f"缺少必填字段：{'、'.join(missing)}")
    return ActionResult(ok=True, message=f"{service.ENTITY}已登记", entry=entry)


@router.post("/{module}/{entry_id}/actions", response_model=ActionResult)
def run_action(module: str, entry_id: int, payload: ActionPayload) -> ActionResult:
    service = require_service(module)
    entry, message = service.run_action(entry_id, payload.action.strip())
    return ActionResult(ok=entry is not None, message=message, entry=entry)


# ═══════════════════════════════════════════════════════
# 跨模块关联查询 API
# ═══════════════════════════════════════════════════════

@router.get("/cross/route/{route_id}/detail")
def route_detail(route_id: int) -> dict[str, Any]:
    """获取巡护路线详情，含关联的水样、物种、界桩途经点。"""
    patrol = PatrolRouteService()
    result = patrol.get_route_detail(route_id)
    if result is None:
        raise HTTPException(status_code=404, detail=f"路线 {route_id} 不存在")
    return result


@router.get("/cross/pollution/{pollution_id}/rectifications")
def pollution_rectifications(pollution_id: int) -> list[dict[str, Any]]:
    """获取污染事件关联的整改督办单。"""
    pollution = PollutionService()
    return pollution.get_rectifications(pollution_id)


@router.get("/cross/sample/{sample_id}/photos")
def sample_photos(sample_id: int) -> list[dict[str, Any]]:
    """获取水质采样绑定的现场影像。"""
    sample = WaterSampleService()
    return sample.get_sample_photos(sample_id)


@router.post("/cross/photo/{photo_id}/link-sample")
def link_photo_to_sample(photo_id: int, sample_id: int = Query(...)) -> ActionResult:
    """将现场影像绑定到水质采样记录。"""
    photo_svc = PhotoService()
    success = photo_svc.link_to_sample(photo_id, sample_id)
    if not success:
        return ActionResult(ok=False, message="影像或采样记录不存在")
    return ActionResult(ok=True, message="影像已绑定到采样记录")


@router.post("/cross/photo/{photo_id}/link-bankline")
def link_photo_to_bankline(photo_id: int, bankline_id: int = Query(...)) -> ActionResult:
    """将现场影像绑定到岸线变化记录。"""
    photo_svc = PhotoService()
    success = photo_svc.link_to_bankline(photo_id, bankline_id)
    if not success:
        return ActionResult(ok=False, message="影像或岸线记录不存在")
    return ActionResult(ok=True, message="影像已绑定到岸线记录")


@router.post("/cross/marker/{marker_id}/add-to-route")
def add_marker_to_route(marker_id: int, route_id: int = Query(...)) -> ActionResult:
    """将界桩添加为巡护路线途经点。"""
    marker_svc = MarkerService()
    success = marker_svc.add_to_route(marker_id, route_id)
    if not success:
        return ActionResult(ok=False, message="界桩或路线不存在")
    return ActionResult(ok=True, message="界桩已添加为途经点")


@router.post("/cross/sample/{sample_id}/link-route")
def link_sample_to_route(sample_id: int, route_id: int = Query(...)) -> ActionResult:
    """将水质采样关联到巡护路线。"""
    sample = store.find("water_sample", sample_id)
    route = store.find("patrol_route", route_id)
    if sample is None or route is None:
        return ActionResult(ok=False, message="采样记录或路线不存在")
    store.link_sample_to_route(sample_id, route_id)
    return ActionResult(ok=True, message="采样记录已关联到巡护路线")


@router.post("/cross/species/{species_id}/link-route")
def link_species_to_route(species_id: int, route_id: int = Query(...)) -> ActionResult:
    """将物种观察关联到巡护路线。"""
    species = store.find("species", species_id)
    route = store.find("patrol_route", route_id)
    if species is None or route is None:
        return ActionResult(ok=False, message="物种记录或路线不存在")
    store.link_species_to_route(species_id, route_id)
    return ActionResult(ok=True, message="物种记录已关联到巡护路线")


# ═══════════════════════════════════════════════════════
# 离线同步 API
# ═══════════════════════════════════════════════════════

@router.post("/offline/sync")
def offline_sync_batch(payload: dict[str, Any]) -> dict[str, Any]:
    """接收离线批量数据：客户端断网时暂存的数据通过此接口回传。"""
    batch = payload.get("batch", payload.get("data", []))
    if not isinstance(batch, list):
        return {"received": 0, "synced": 0, "failed": 0, "errors": ["数据格式错误：batch 应为数组"]}
    svc = OfflineSyncService()
    return svc.receive_offline_batch(batch)


@router.get("/offline/status")
def offline_sync_status() -> dict[str, Any]:
    """获取离线同步状态：待同步队列和最近同步记录。"""
    svc = OfflineSyncService()
    return {
        "pending": svc.get_pending_syncs(),
        "latest": svc.get_latest_syncs(limit=10),
    }


@router.post("/report/generate")
def generate_report(period: str = Query(...), river_section: str = Query(...), issuer: str = Query(...)) -> ActionResult:
    """从污染事件和整改督办汇总生成月度简报。"""
    report_svc = ReportService()
    entry, missing = report_svc.generate_from_pollutions(period, river_section, issuer)
    if missing:
        return ActionResult(ok=False, message=f"缺少必填字段：{'、'.join(missing)}")
    return ActionResult(ok=True, message="简报已生成", entry=entry)
