"""船艇缺口回执：任务在某个时段看不到可用船时的办理凭据。

三种等待状态必须分开说明原因：
- 暂时没有结果：还没完成核对，或执行时段无法解析；
- 读取失败：船艇/承诺数据读取异常，绝不能当成该时段无船；
- 无可用船：读取成功且逐艘核对后确实没有可承诺的船。
船号只能按船艇 id 正式承诺；重叠时段内一艘船只能属于一个任务。
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime
import sqlite3
from typing import Iterator

from app import time_window
from app.services import vessel_ledger
from app.store import store

WAITING_STATES = ("暂时没有结果", "读取失败", "无可用船", "船号冲突", "待确认船号")
RESOLVED_STATES = ("已落实船艇", "已退回")
ACTIVE_COMMITMENT = "正式承诺"

# 只写出时刻、没写日期的时段按当天理解。
_today = date.today()

# 供测试或运维显式模拟船艇数据源不可读；绝不与"确实无船"混用。
_read_failure_reason: str | None = None


def simulate_read_failure(reason: str = "船艇数据源连接超时") -> None:
    global _read_failure_reason
    _read_failure_reason = reason


def clear_read_failure() -> None:
    global _read_failure_reason
    _read_failure_reason = None


class VesselGapService:
    ENTITY = "船艇缺口回执"
    MODULE = "vessel_gap"
    SCHEMA = (
        "CREATE TABLE IF NOT EXISTS vessel_gap_receipts ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "receipt_no TEXT, "
        "dispatch_id INTEGER NOT NULL, "
        "station TEXT NOT NULL DEFAULT '', "
        "window_text TEXT NOT NULL DEFAULT '', "
        "window_start TEXT, "
        "window_end TEXT, "
        "state TEXT NOT NULL, "
        "reason TEXT NOT NULL DEFAULT '', "
        "vessel_id INTEGER, "
        "vessel_no TEXT NOT NULL DEFAULT '', "
        "accepted_window_start TEXT, "
        "accepted_window_end TEXT, "
        "operator TEXT NOT NULL DEFAULT '', "
        "shift TEXT NOT NULL DEFAULT '', "
        "attempt_count INTEGER NOT NULL DEFAULT 0, "
        "last_attempt_at TEXT, "
        "created_at TEXT NOT NULL, "
        "updated_at TEXT NOT NULL)"
    )

    def ensure_schema(self, db: sqlite3.Connection | None = None) -> None:
        own = db is None
        if own:
            # 已在写事务里时复用同一连接，避免再开连接造成锁等待。
            active = store._active_db()
            if active is not None:
                vessel_ledger.ledger.ensure_schema(active)
                active.execute(self.SCHEMA)
                return
            db = store.connect()
        try:
            vessel_ledger.ledger.ensure_schema(db)
            db.execute(self.SCHEMA)
            # 外部事务里的建表不能自行提交，否则会提前放掉写锁
            if own:
                db.commit()
        finally:
            if own:
                db.close()

    @contextmanager
    def _edit(self) -> Iterator[sqlite3.Connection]:
        """复用调用方已开启的写事务，避免同一任务派发动作里再开连接造成锁等待。"""
        active = store._active_db()
        if active is not None:
            self.ensure_schema(active)
            yield active
            return
        with store.edit("dispatch") as db:
            self.ensure_schema(db)
            yield db

    # ── 查询 ──────────────────────────────────────────

    def _receipts(self, db: sqlite3.Connection, where: str = "", params: tuple = ()) -> list[dict]:
        sql = "SELECT * FROM vessel_gap_receipts"
        if where:
            sql += f" WHERE {where}"
        sql += " ORDER BY id"
        cursor = db.execute(sql, params)
        columns = [column[0] for column in cursor.description]
        return [dict(zip(columns, row)) for row in cursor.fetchall()]

    def get_receipt(self, receipt_id: int, db: sqlite3.Connection | None = None) -> dict | None:
        owns = db is None
        if owns:
            db = store.connect()
        try:
            cursor = db.execute(
                "SELECT * FROM vessel_gap_receipts WHERE id=?", (receipt_id,)
            )
            row = cursor.fetchone()
            return dict(zip((column[0] for column in cursor.description), row)) if row else None
        finally:
            if owns:
                db.close()

    def list_receipts(
        self,
        *,
        dispatch_id: int | None = None,
        station: str | None = None,
        state: str | None = None,
        shift: str | None = None,
        include_resolved: bool = True,
    ) -> list[dict]:
        self.ensure_schema()
        with store.connect() as db:
            rows = self._receipts(db)
        if dispatch_id is not None:
            rows = [row for row in rows if row["dispatch_id"] == dispatch_id]
        if station:
            rows = [row for row in rows if station.casefold() in (row["station"] or "").casefold()]
        if state:
            rows = [row for row in rows if row["state"] == state]
        if shift:
            rows = [row for row in rows if row["shift"] == shift]
        if not include_resolved:
            rows = [row for row in rows if row["state"] in WAITING_STATES]
        return rows

    def queue(
        self,
        shift: str | None = None,
        station: str | None = None,
        only_shift: bool = False,
    ) -> list[dict]:
        """仍等船的回执；新值守员回到手机先看这里。

        默认不按班次藏单：换班的人也要看到别的班还等船的任务，
        每张回执用 still_current_shift 标明是否归本班。only_shift 时才只看本班。
        """
        receipts = self.list_receipts(station=station, include_resolved=False)
        result = []
        for receipt in receipts:
            dispatch = store.find("dispatch", receipt["dispatch_id"])
            item = {
                **self.present(
                    receipt,
                    dispatch=dispatch,
                    current_shift=shift,
                    current_window=(dispatch or {}).get("执行时段", ""),
                ),
                "dispatch": dispatch,
            }
            if only_shift and shift and receipt["shift"] != shift:
                continue
            result.append(item)
        # 本班在前，其次按申请先后。
        result.sort(key=lambda item: (not item["still_current_shift"], item["id"]))
        return result

    # ── 凭据展示 ──────────────────────────────────────

    @staticmethod
    def _window(receipt_or_text: dict | str) -> tuple[datetime, datetime] | None:
        if isinstance(receipt_or_text, dict):
            start = receipt_or_text.get("window_start")
            end = receipt_or_text.get("window_end")
            if start and end:
                try:
                    return datetime.fromisoformat(start), datetime.fromisoformat(end)
                except ValueError:
                    return None
            return time_window.parse_window(receipt_or_text.get("window_text", ""))
        return time_window.parse_window(receipt_or_text)

    def present(
        self,
        receipt: dict,
        *,
        dispatch: dict | None = None,
        current_shift: str | None = None,
        current_window: str | None = None,
    ) -> dict:
        dispatch = dispatch or store.find("dispatch", receipt["dispatch_id"])
        dispatch_window_text = (dispatch or {}).get("执行时段", "")
        dispatch_window = time_window.parse_window(dispatch_window_text, base_date=_today)
        receipt_window = self._window(receipt)
        still_current = None
        if current_shift is not None:
            still_current = bool(receipt.get("shift")) and receipt["shift"] == current_shift
        changed = None
        if current_window is not None:
            other = time_window.parse_window(current_window, base_date=_today)
            # 任一时段解析不了就不下"已改班"的结论，避免误报。
            if receipt_window and other:
                changed = receipt_window != other
        return {
            **receipt,
            "window_display": time_window.format_window(receipt_window)
            or receipt.get("window_text", ""),
            "dispatch_window_text": dispatch_window_text,
            "dispatch_window_display": time_window.format_window(dispatch_window)
            or dispatch_window_text,
            "window_changed": changed,
            "still_current_shift": still_current,
            "still_waiting": receipt["state"] in WAITING_STATES,
        }

    # ── 可用性核对 ────────────────────────────────────

    def _read_vessels(self) -> list[dict]:
        if _read_failure_reason:
            raise RuntimeError(_read_failure_reason)
        rows = store.rows("vehicle")
        if not isinstance(rows, list):
            raise RuntimeError("船艇数据格式异常")
        return rows

    def _read_commitments(self, db: sqlite3.Connection | None = None) -> list[dict]:
        if _read_failure_reason:
            raise RuntimeError(_read_failure_reason)
        if db is None:
            return vessel_ledger.all_records()
        cursor = db.execute("SELECT * FROM vessel_commitments ORDER BY id")
        columns = [column[0] for column in cursor.description]
        return [dict(zip(columns, row)) for row in cursor.fetchall()]

    @staticmethod
    def _commitment_window(row: dict) -> tuple[datetime, datetime] | None:
        if row.get("window_start") and row.get("window_end"):
            try:
                return (
                    datetime.fromisoformat(row["window_start"]),
                    datetime.fromisoformat(row["window_end"]),
                )
            except ValueError:
                return None
        return None

    def _vessel_free(
        self,
        vessel: dict,
        window: tuple[datetime, datetime],
        commitments: list[dict],
        dispatch_id: int,
    ) -> tuple[bool, str, dict | None]:
        vessel_id = int(vessel.get("id", 0))
        if vessel.get("status") != "已确认":
            return False, f"登记状态为{vessel.get('status') or '未知'}", None
        if vessel.get("abnormal"):
            return False, f"异常记录：{vessel.get('备注说明') or '需先处置'}", None

        state = vessel.get("出航状态") or "在港"
        task_window = time_window.parse_window(vessel.get("任务时段", ""))
        returned_at = time_window.parse_datetime_text(vessel.get("回航时间", ""))
        # 实际回航晚于时段开始，就赶不上这次出发；迟到回航不能按"已回港"直接算可用。
        # 带日期的回航时间也不能挡住之后某天的正常时段。
        if returned_at is not None and window[0] <= returned_at:
            late = "迟到回航" if state in ("出航", "回航中") else "回航晚于时段"
            return (
                False,
                f"{late}：实际回航{returned_at:%Y-%m-%d %H:%M}晚于时段开始{window[0]:%Y-%m-%d %H:%M}",
                None,
            )
        if state in ("出航", "回航中"):
            if task_window and time_window.overlaps(task_window, window):
                return (
                    False,
                    f"出航中：任务时段{time_window.format_window(task_window)}与本时段重叠",
                    None,
                )
            if not task_window:
                return False, "出航中且回航时间未知，不能视为可用", None

        for commitment in commitments:
            if commitment.get("commit_type") != ACTIVE_COMMITMENT:
                continue
            if int(commitment.get("vessel_id") or 0) != vessel_id:
                continue
            if int(commitment.get("dispatch_id") or 0) == int(dispatch_id):
                continue
            committed = self._commitment_window(commitment)
            if time_window.overlaps(committed, window):
                holder = store.find("dispatch", int(commitment["dispatch_id"]))
                holder_text = (
                    f"任务 {commitment['dispatch_id']}《{holder.get('任务内容', '')}》"
                    if holder
                    else f"任务 {commitment['dispatch_id']}"
                )
                return (
                    False,
                    f"已被{holder_text}正式承诺于"
                    f"{time_window.format_window(committed) or commitment.get('window_start')}",
                    commitment,
                )
        return True, "", None

    def preview(
        self,
        dispatch_id: int,
        window_text: str | None = None,
        *,
        station: str = "",
        db: sqlite3.Connection | None = None,
    ) -> dict:
        """只核对不承诺。任何读取异常都返回读取失败，不返回无可用船。"""
        dispatch = store.find("dispatch", dispatch_id)
        raw_window = window_text if window_text is not None else (dispatch or {}).get("执行时段", "")
        window = time_window.parse_window(raw_window, base_date=_today)
        if dispatch is None:
            return self._preview_error("暂时没有结果", f"任务 {dispatch_id} 不存在或已归档", raw_window)
        if window is None:
            return self._preview_error(
                "暂时没有结果",
                f"执行时段「{raw_window or '空'}」无法解析，不能据此判断无船，请先补全时段",
                raw_window,
            )
        try:
            vessels = self._read_vessels()
            commitments = self._read_commitments(db)
        except Exception as exc:  # noqa: BLE001 - 数据源异常必须单独成态
            return self._preview_error(
                "读取失败",
                f"船艇可用性读取失败：{exc}；这不代表该时段没有船",
                raw_window,
                window=window,
            )

        candidates: list[dict] = []
        unavailable: list[dict] = []
        for vessel in sorted(vessels, key=lambda item: int(item.get("id", 0))):
            free, reason, conflict = self._vessel_free(vessel, window, commitments, dispatch_id)
            card = {
                "vessel_id": int(vessel.get("id", 0)),
                "船艇编号": vessel.get("船艇编号", ""),
                "船艇类型": vessel.get("船艇类型", ""),
                "负责人": vessel.get("负责人", ""),
                "出航状态": vessel.get("出航状态") or "在港",
            }
            if free:
                candidates.append(card)
            else:
                unavailable.append({**card, "reason": reason})
        return {
            "state": "待确认船号" if candidates else "无可用船",
            "reason": (
                f"{time_window.format_window(window)} 有 {len(candidates)} 艘可承诺，"
                "请核对船号后办理分配"
                if candidates
                else f"{time_window.format_window(window)} 逐艘核对后确实没有可用船"
            ),
            "window_text": raw_window,
            "window_start": window[0].isoformat(timespec="minutes"),
            "window_end": window[1].isoformat(timespec="minutes"),
            "window_display": time_window.format_window(window),
            "station": station,
            "candidates": candidates,
            "unavailable": unavailable,
            "checked_at": datetime.now().isoformat(timespec="seconds"),
        }

    @staticmethod
    def _preview_error(
        state: str,
        reason: str,
        raw_window: str,
        window: tuple[datetime, datetime] | None = None,
    ) -> dict:
        return {
            "state": state,
            "reason": reason,
            "window_text": raw_window,
            "window_start": window[0].isoformat(timespec="minutes") if window else None,
            "window_end": window[1].isoformat(timespec="minutes") if window else None,
            "window_display": time_window.format_window(window) or raw_window,
            "candidates": [],
            "unavailable": [],
            "checked_at": datetime.now().isoformat(timespec="seconds"),
        }

    # ── 回执办理 ──────────────────────────────────────

    def create_receipt(
        self,
        *,
        dispatch_id: int,
        station: str = "",
        window_text: str | None = None,
        operator: str = "",
        shift: str = "",
    ) -> tuple[dict | None, str]:
        if store.find("dispatch", dispatch_id) is None:
            return None, f"任务 {dispatch_id} 不存在或已归档"
        with self._edit() as db:
            self.ensure_schema(db)
            dispatch = store.find("dispatch", dispatch_id)
            raw_window = window_text if window_text is not None else (dispatch or {}).get("执行时段", "")
            existing = self._open_for_dispatch(db, dispatch_id, raw_window, shift)
            if existing is not None:
                return (
                    existing,
                    f"任务 {dispatch_id} 已有待办回执 {existing['receipt_no']}，状态：{existing['state']}",
                )
            window = time_window.parse_window(raw_window, base_date=_today)
            now = datetime.now().isoformat(timespec="seconds")
            cursor = db.execute(
                "INSERT INTO vessel_gap_receipts "
                "(receipt_no, dispatch_id, station, window_text, window_start, window_end, "
                "state, reason, operator, shift, attempt_count, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    "",
                    dispatch_id,
                    station,
                    raw_window,
                    window[0].isoformat(timespec="minutes") if window else None,
                    window[1].isoformat(timespec="minutes") if window else None,
                    "暂时没有结果",
                    "回执已生成，船艇可用性尚未核对，暂不能确认有没有船",
                    operator,
                    shift,
                    0,
                    now,
                    now,
                ),
            )
            receipt_id = int(cursor.lastrowid)
            receipt_no = f"GAP-{receipt_id:04d}"
            db.execute(
                "UPDATE vessel_gap_receipts SET receipt_no=? WHERE id=?",
                (receipt_no, receipt_id),
            )
            receipt = self.get_receipt(receipt_id, db=db)
        return receipt, f"船艇缺口回执 {receipt_no} 已生成，状态：暂时没有结果"

    def check(self, receipt_id: int) -> tuple[dict | None, str]:
        """重新核对回执；已落实船艇的回执不会被降级。"""
        with self._edit() as db:
            self.ensure_schema(db)
            receipt = self.get_receipt(receipt_id, db=db)
            if receipt is None:
                return None, f"回执 {receipt_id} 不存在"
            if receipt["state"] in RESOLVED_STATES:
                return receipt, f"回执 {receipt['receipt_no']} 已是{receipt['state']}，无需重复核对"
            preview = self.preview(
                receipt["dispatch_id"], receipt["window_text"], station=receipt["station"], db=db
            )
            now = datetime.now().isoformat(timespec="seconds")
            state = preview["state"]
            reason = preview["reason"]
            if state == "待确认船号":
                reason = (
                    f"{preview['window_display']} 读到 {len(preview['candidates'])} 艘可用船，"
                    "暂未选定船号，仍需值守员确认"
                )
            db.execute(
                "UPDATE vessel_gap_receipts SET state=?, reason=?, attempt_count=attempt_count+1, "
                "last_attempt_at=?, updated_at=? WHERE id=?",
                (state, reason, now, now, receipt_id),
            )
            updated = self.get_receipt(receipt_id, db=db)
        return updated, f"回执 {updated['receipt_no']}：{updated['state']}，{updated['reason']}"

    def assign(
        self,
        receipt_id: int,
        *,
        vessel_id: int | None = None,
        vessel_no: str | None = None,
        operator: str = "",
        shift: str = "",
    ) -> tuple[dict | None, str, bool]:
        """正式承诺一艘船。返回 (回执, 说明, 是否成功)。

        整个过程在一笔写事务里完成，重叠时段并发提交时只有一个任务能取得船号。
        """
        with self._edit() as db:
            self.ensure_schema(db)
            receipt = self.get_receipt(receipt_id, db=db)
            if receipt is None:
                return None, f"回执 {receipt_id} 不存在", False
            if receipt["state"] == "已落实船艇":
                return (
                    receipt,
                    f"回执 {receipt['receipt_no']} 已承诺给 {receipt['vessel_no']}，"
                    f"时段 {receipt['accepted_window_start']} 至 {receipt['accepted_window_end']}",
                    False,
                )
            if receipt["state"] in RESOLVED_STATES:
                return receipt, f"回执 {receipt['receipt_no']} 已{receipt['state']}，不能分配", False

            window = self._window(receipt)
            if window is None:
                return receipt, "执行时段无法解析，请先补全时段再分配船艇", False

            try:
                vessels = self._read_vessels()
                commitments = self._read_commitments(db)
            except Exception as exc:  # noqa: BLE001
                now = datetime.now().isoformat(timespec="seconds")
                reason = f"船艇读取失败：{exc}；本次未分配，不代表该时段无船"
                db.execute(
                    "UPDATE vessel_gap_receipts SET state=?, reason=?, attempt_count=attempt_count+1, "
                    "last_attempt_at=?, updated_at=? WHERE id=?",
                    ("读取失败", reason, now, now, receipt_id),
                )
                return self.get_receipt(receipt_id, db=db), reason, False

            vessel = self._resolve_vessel(vessels, vessel_id=vessel_id, vessel_no=vessel_no)
            if vessel is None:
                reason = "需要明确唯一船号；同名或空号不能直接按位置分配"
                now = datetime.now().isoformat(timespec="seconds")
                db.execute(
                    "UPDATE vessel_gap_receipts SET state=?, reason=?, updated_at=? WHERE id=?",
                    ("待确认船号", reason, now, receipt_id),
                )
                return self.get_receipt(receipt_id, db=db), reason, False

            # 同一任务在同一时段只保留一个正式承诺；改到不重叠的新时段才可另配船。
            for commitment in commitments:
                if commitment.get("commit_type") != ACTIVE_COMMITMENT:
                    continue
                if int(commitment.get("dispatch_id") or 0) != int(receipt["dispatch_id"]):
                    continue
                if time_window.overlaps(self._commitment_window(commitment), window):
                    return (
                        receipt,
                        f"任务 {receipt['dispatch_id']} 已在本时段承诺"
                        f" {commitment['vessel_no']}（{time_window.format_window(self._commitment_window(commitment))}），"
                        "不能重复承诺",
                        False,
                    )

            free, reason, conflict = self._vessel_free(
                vessel, window, commitments, receipt["dispatch_id"]
            )
            now = datetime.now().isoformat(timespec="seconds")
            if not free:
                state = "船号冲突" if conflict else "无可用船"
                db.execute(
                    "UPDATE vessel_gap_receipts SET state=?, reason=?, vessel_id=?, vessel_no=?, "
                    "attempt_count=attempt_count+1, last_attempt_at=?, updated_at=? WHERE id=?",
                    (state, reason, int(vessel["id"]), vessel.get("船艇编号", ""), now, now, receipt_id),
                )
                return self.get_receipt(receipt_id, db=db), reason, False

            vessel_id_value = int(vessel["id"])
            vessel_no_value = str(vessel.get("船艇编号", ""))
            window_start = window[0].isoformat(timespec="minutes")
            window_end = window[1].isoformat(timespec="minutes")
            vessel_ledger.ledger.record(
                dispatch_id=receipt["dispatch_id"],
                commit_type=ACTIVE_COMMITMENT,
                vessel_id=vessel_id_value,
                vessel_no=vessel_no_value,
                window=window,
                original_window=receipt["window_text"],
                boat_state=vessel.get("出航状态") or "在港",
                operator=operator or receipt.get("operator", ""),
                note=f"回执 {receipt['receipt_no']} 分配",
                db=db,
            )
            db.execute(
                "UPDATE vessel_gap_receipts SET state=?, reason=?, vessel_id=?, vessel_no=?, "
                "accepted_window_start=?, accepted_window_end=?, attempt_count=attempt_count+1, "
                "last_attempt_at=?, updated_at=? WHERE id=?",
                (
                    "已落实船艇",
                    f"已于 {now} 承诺 {vessel_no_value}，时段 {window_start} 至 {window_end}",
                    vessel_id_value,
                    vessel_no_value,
                    window_start,
                    window_end,
                    now,
                    now,
                    receipt_id,
                ),
            )
            updated = self.get_receipt(receipt_id, db=db)
        return (
            updated,
            f"任务 {updated['dispatch_id']} 取得船号 {updated['vessel_no']}，"
            f"承诺时段 {window_start} 至 {window_end}",
            True,
        )

    @staticmethod
    def _resolve_vessel(
        vessels: list[dict], *, vessel_id: int | None, vessel_no: str | None
    ) -> dict | None:
        if vessel_id is not None:
            return next((item for item in vessels if int(item.get("id", 0)) == int(vessel_id)), None)
        number = str(vessel_no or "").strip()
        if not number:
            return None
        matches = [item for item in vessels if str(item.get("船艇编号", "")).strip() == number]
        # 同名船号不唯一时不猜位置，交回值守员确认。
        return matches[0] if len(matches) == 1 else None

    def close_for_dispatch(self, dispatch_id: int, reason: str) -> int:
        """任务撤回/退回时，未办结的回执一并退回，避免继续留在等船队列里。"""
        with self._edit() as db:
            self.ensure_schema(db)
            now = datetime.now().isoformat(timespec="seconds")
            placeholders = ",".join("?" for _ in WAITING_STATES)
            cursor = db.execute(
                "UPDATE vessel_gap_receipts SET state='已退回', reason=?, updated_at=? "
                f"WHERE dispatch_id=? AND state IN ({placeholders})",
                (reason, now, dispatch_id, *WAITING_STATES),
            )
            return cursor.rowcount

    def _open_for_dispatch(
        self, db: sqlite3.Connection, dispatch_id: int, window_text: str, shift: str
    ) -> dict | None:
        placeholders = ",".join("?" for _ in WAITING_STATES)
        cursor = db.execute(
            "SELECT * FROM vessel_gap_receipts WHERE dispatch_id=? AND window_text=? AND shift=? "
            f"AND state IN ({placeholders}) ORDER BY id DESC LIMIT 1",
            (dispatch_id, window_text, shift, *WAITING_STATES),
        )
        row = cursor.fetchone()
        return dict(zip((column[0] for column in cursor.description), row)) if row else None

    # ── 任务派发侧回查 ────────────────────────────────

    def dispatch_gaps(
        self,
        dispatch_id: int,
        *,
        current_shift: str | None = None,
        current_window: str | None = None,
    ) -> dict | None:
        dispatch = store.find("dispatch", dispatch_id)
        if dispatch is None:
            return None
        if current_shift is None:
            current_shift = str(dispatch.get("值守班次") or "") or None
        dispatch_window_text = current_window if current_window is not None else dispatch.get("执行时段", "")
        dispatch_window = time_window.parse_window(dispatch_window_text, base_date=_today)
        receipts = self.list_receipts(dispatch_id=dispatch_id)
        presented = []
        for receipt in receipts:
            item = self.present(
                receipt,
                dispatch=dispatch,
                current_shift=current_shift,
                current_window=dispatch_window_text,
            )
            preview = self.preview(dispatch_id, receipt["window_text"], station=receipt["station"])
            item["availability"] = preview
            item["gap_still_open"] = (
                receipt["state"] in WAITING_STATES
                and preview["state"] in ("无可用船", "待确认船号", "读取失败")
            )
            presented.append(item)
        commitments = [
            row
            for row in vessel_ledger.for_dispatch(dispatch_id)
            if row["commit_type"] == ACTIVE_COMMITMENT
        ]
        for commitment in commitments:
            try:
                commitment["window_display"] = time_window.format_window(
                    (
                        datetime.fromisoformat(commitment["window_start"]),
                        datetime.fromisoformat(commitment["window_end"]),
                    )
                )
            except (TypeError, ValueError):
                commitment["window_display"] = commitment.get("original_window", "")
        return {
            "dispatch": dispatch,
            "current_window_text": dispatch_window_text,
            "current_window_display": time_window.format_window(dispatch_window)
            or dispatch_window_text,
            "current_window_changed": bool(
                dispatch_window
                and receipts
                and any(
                    self._window(item)
                    and dispatch_window != self._window(item)
                    for item in receipts
                )
            ),
            "current_shift": current_shift,
            "receipts": presented,
            "commitments": commitments,
            "still_waiting": any(item["still_waiting"] for item in presented),
            "accepted_vessel_no": next(
                (item["vessel_no"] for item in presented if item["state"] == "已落实船艇"), ""
            ),
            "accepted_vessels": [
                {
                    "vessel_no": item["vessel_no"],
                    "window_start": item["accepted_window_start"],
                    "window_end": item["accepted_window_end"],
                    "receipt_no": item["receipt_no"],
                    "window_changed": item["window_changed"],
                }
                for item in presented
                if item["state"] == "已落实船艇" and item["vessel_no"]
            ],
        }


service = VesselGapService()
