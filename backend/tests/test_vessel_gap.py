"""船艇缺口回执测试：无船申请、三种等待原因、重叠承诺、改班回查与迟到回航。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def reset_store(tag: str):
    db_path = tempfile.mktemp(suffix=f"_{tag}.sqlite3")
    Path(db_path).unlink(missing_ok=True)
    os.environ["WORKBENCH_DB"] = db_path
    import app.store as sm
    sm.store.path = Path(db_path)
    sm.store.__init__()
    return db_path


from app.services.dispatch import DispatchService
from app.services.vehicle import VehicleService
from app.services.vessel_gap import (
    clear_read_failure,
    service as gap,
    simulate_read_failure,
)
from app.store import store


class VesselGapBase(unittest.TestCase):
    tag = "vessel_gap"

    def setUp(self):
        self._db_path = reset_store(self.tag)
        clear_read_failure()
        self.dispatch = DispatchService()
        self.vehicle = VehicleService()
        self.first = self.make_task("滩口14时巡护A", "张巡护", "2026-12-01 14:00-16:00", "白班")
        self.second = self.make_task("滩口14时巡护B", "李监测", "2026-12-01 14:00-16:00", "白班")

    def tearDown(self):
        clear_read_failure()
        Path(self._db_path).unlink(missing_ok=True)

    def make_task(self, content, assignee, window, shift, station="淠河一号滩口"):
        task, missing = self.dispatch.create_entry(
            {
                "任务内容": content,
                "指派人员": assignee,
                "执行时段": window,
                "负责人": assignee,
                "滩口": station,
                "值守班次": shift,
            }
        )
        self.assertEqual(missing, [])
        return task

    def set_vessels(self, **changes):
        with store.edit("vehicle"):
            for vessel in store.rows("vehicle"):
                vessel.update(changes)

    def only_one_vessel(self):
        with store.edit("vehicle"):
            for vessel in store.rows("vehicle")[1:]:
                vessel["status"] = "已撤回"


class TestGapWaitingStates(VesselGapBase):
    tag = "gap_waiting"

    def test_new_receipt_is_not_a_no_vessel_verdict(self):
        receipt, message = gap.create_receipt(
            dispatch_id=self.first["id"], station="淠河一号滩口", shift="白班"
        )
        self.assertIsNotNone(receipt)
        self.assertEqual(receipt["state"], "暂时没有结果")
        self.assertIn("尚未核对", receipt["reason"])
        self.assertIn("GAP-", message)

    def test_unparsable_window_stays_pending(self):
        task = self.make_task("时段写法不完整", "张巡护", "待定", "白班")
        receipt, _ = gap.create_receipt(dispatch_id=task["id"], station="淠河一号滩口", shift="白班")
        receipt, message = gap.check(receipt["id"])
        self.assertEqual(receipt["state"], "暂时没有结果")
        self.assertIn("无法解析", message)

    def test_read_failure_is_not_no_vessel(self):
        receipt, _ = gap.create_receipt(
            dispatch_id=self.first["id"], station="淠河一号滩口", shift="白班"
        )
        simulate_read_failure("船艇数据源连接超时")
        receipt, message = gap.check(receipt["id"])
        self.assertEqual(receipt["state"], "读取失败")
        self.assertIn("不代表该时段没有船", message)
        preview = gap.preview(self.first["id"])
        self.assertEqual(preview["state"], "读取失败")
        self.assertEqual(preview["candidates"], [])

    def test_confirmed_no_vessel_is_distinct(self):
        self.only_one_vessel()
        self.set_vessels(出航状态="出航", 任务时段="2026-12-01 13:00-17:00", 回航时间="")
        receipt, _ = gap.create_receipt(
            dispatch_id=self.first["id"], station="淠河一号滩口", shift="白班"
        )
        receipt, message = gap.check(receipt["id"])
        self.assertEqual(receipt["state"], "无可用船")
        self.assertIn("逐艘核对后确实没有可用船", message)
        self.assertTrue(any(item["reason"].startswith("出航中") for item in
                            gap.preview(self.first["id"])["unavailable"]))

    def test_same_window_vessel_is_not_offered(self):
        self.set_vessels(出航状态="出航", 任务时段="2026-12-01 13:00-17:00", 回航时间="")
        preview = gap.preview(self.first["id"])
        self.assertEqual(preview["state"], "无可用船")
        self.assertTrue(all(item["vessel_id"] != 1 for item in preview["candidates"]))

    def test_adjacent_window_is_free(self):
        self.set_vessels(出航状态="出航", 任务时段="2026-12-01 16:00-18:00", 回航时间="")
        preview = gap.preview(self.first["id"])
        self.assertEqual(preview["state"], "待确认船号")
        self.assertEqual(preview["candidates"][0]["vessel_id"], 1)


class TestVesselAssignment(VesselGapBase):
    tag = "gap_assign"

    def test_duplicate_vessel_number_is_not_assigned_by_position(self):
        self.only_one_vessel()
        with store.edit("vehicle"):
            store.rows("vehicle").append(
                {
                    "id": 4, "status": "已确认", "pending": False, "abnormal": False,
                    "船艇编号": "VEHI-SP-001", "船艇类型": "巡护快艇", "巡航里程": "100km",
                    "油料余量": "80%", "登记编号": "VEHI-SP-001", "负责人": "新值守",
                    "生效版本": "v1.0", "备注说明": "同名船", "出航状态": "在港",
                    "任务时段": "", "回航时间": "",
                }
            )
        receipt, _ = gap.create_receipt(dispatch_id=self.first["id"], station="淠河一号滩口", shift="白班")
        receipt, message, ok = gap.assign(receipt["id"], vessel_no="VEHI-SP-001")
        self.assertFalse(ok)
        self.assertIn("唯一船号", message)
        receipt, message, ok = gap.assign(receipt["id"], vessel_id=1)
        self.assertTrue(ok)
        self.assertEqual(receipt["vessel_id"], 1)

    def test_dispatch_action_creates_receipt(self):
        self.set_vessels(出航状态="出航", 任务时段="2026-12-01 13:00-17:00", 回航时间="")
        entry, message = self.dispatch.run_action(self.second["id"], "派发任务")
        self.assertIsNotNone(entry)
        self.assertIn("船艇缺口回执", message)
        receipts = gap.list_receipts(dispatch_id=self.second["id"])
        self.assertEqual(len(receipts), 1)
        # 再点一次不重复开单，回到原回执继续办理。
        _, again = self.dispatch.run_action(self.second["id"], "生成船艇缺口回执")
        self.assertIn("已有待办回执", again)
        self.assertEqual(len(gap.list_receipts(dispatch_id=self.second["id"])), 1)

    def test_overlapping_requests_only_one_gets_vessel(self):
        self.only_one_vessel()
        first_receipt, _ = gap.create_receipt(dispatch_id=self.first["id"], station="淠河一号滩口", shift="白班")
        second_receipt, _ = gap.create_receipt(dispatch_id=self.second["id"], station="淠河一号滩口", shift="白班")
        gap.check(first_receipt["id"])
        gap.check(second_receipt["id"])
        _, first_message, first_ok = gap.assign(first_receipt["id"], vessel_id=1)
        _, second_message, second_ok = gap.assign(second_receipt["id"], vessel_id=1)
        self.assertTrue(first_ok)
        self.assertFalse(second_ok)
        self.assertIn("正式承诺", second_message)
        self.assertEqual(gap.get_receipt(second_receipt["id"])["state"], "船号冲突")
        self.assertEqual(gap.get_receipt(first_receipt["id"])["vessel_no"], "VEHI-SP-001")

    def test_concurrent_overlapping_assignments_have_one_winner(self):
        import threading

        self.only_one_vessel()
        first_receipt, _ = gap.create_receipt(dispatch_id=self.first["id"], station="淠河一号滩口", shift="白班")
        second_receipt, _ = gap.create_receipt(dispatch_id=self.second["id"], station="淠河一号滩口", shift="白班")
        results = {}
        failures: list[str] = []
        gap.ensure_schema()  # 先把回执表建好，线程里只跑分配本身

        def attempt(tag, receipt_id):
            try:
                results[tag] = gap.assign(receipt_id, vessel_id=1)
            except Exception as exc:  # noqa: BLE001 - 线程里的异常单独收集
                failures.append(f"{tag}: {exc}")

        threads = [
            threading.Thread(target=attempt, args=("a", first_receipt["id"])),
            threading.Thread(target=attempt, args=("b", second_receipt["id"])),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(failures, [])
        self.assertEqual(len(results), 2)
        wins = [tag for tag, result in results.items() if result[2]]
        self.assertEqual(len(wins), 1)
        loser = "b" if wins[0] == "a" else "a"
        self.assertIn("正式承诺", results[loser][1])
        # 两个任务都能查到这次申请，且只有一个任务真实取得船号。
        detail_a = gap.dispatch_gaps(self.first["id"])
        detail_b = gap.dispatch_gaps(self.second["id"])
        accepted = detail_a["accepted_vessel_no"] + detail_b["accepted_vessel_no"]
        self.assertEqual(accepted, "VEHI-SP-001")

    def test_second_task_cannot_promise_same_vessel_in_overlap(self):
        self.only_one_vessel()
        receipt, _ = gap.create_receipt(dispatch_id=self.first["id"], station="淠河一号滩口", shift="白班")
        _, _, ok = gap.assign(receipt["id"], vessel_id=1)
        self.assertTrue(ok)
        other, _ = gap.create_receipt(dispatch_id=self.second["id"], station="淠河一号滩口", shift="白班")
        other, message, ok = gap.assign(other["id"], vessel_id=1)
        self.assertFalse(ok)
        self.assertEqual(other["state"], "船号冲突")

    def test_withdraw_task_closes_open_receipt(self):
        self.set_vessels(出航状态="出航", 任务时段="2026-12-01 13:00-17:00", 回航时间="")
        receipt, _ = gap.create_receipt(dispatch_id=self.second["id"], station="淠河一号滩口", shift="白班")
        gap.check(receipt["id"])
        _, message = self.dispatch.run_action(self.second["id"], "撤回记录")
        self.assertIn("已退回", message)
        self.assertEqual(gap.get_receipt(receipt["id"])["state"], "已退回")
        self.assertEqual([item for item in gap.queue() if item["id"] == receipt["id"]], [])

    def test_non_overlapping_second_task_may_use_same_vessel(self):
        later = self.make_task("16时后巡护", "王河长", "2026-12-01 16:00-18:00", "白班")
        first_receipt, _ = gap.create_receipt(dispatch_id=self.first["id"], station="淠河一号滩口", shift="白班")
        later_receipt, _ = gap.create_receipt(dispatch_id=later["id"], station="淠河一号滩口", shift="白班")
        self.assertTrue(gap.assign(first_receipt["id"], vessel_id=1)[2])
        self.assertTrue(gap.assign(later_receipt["id"], vessel_id=1)[2])


class TestShiftChangeAndReturn(VesselGapBase):
    tag = "gap_shift"

    def test_shift_change_to_non_overlapping_window_can_add_new_vessel(self):
        receipt, _ = gap.create_receipt(dispatch_id=self.first["id"], station="淠河一号滩口", shift="白班")
        self.assertTrue(gap.assign(receipt["id"], vessel_id=1)[2])
        with store.edit("dispatch"):
            task = store.find("dispatch", self.first["id"])
            task["执行时段"] = "2026-12-01 18:00-20:00"
            task["值守班次"] = "晚班"
        with store.edit("vehicle"):
            store.find("vehicle", 2).update({"abnormal": False, "备注说明": "已补油"})
        new_receipt, message = gap.create_receipt(
            dispatch_id=self.first["id"], station="淠河一号滩口", shift="晚班"
        )
        self.assertIn("GAP-", message)
        self.assertTrue(gap.assign(new_receipt["id"], vessel_id=2)[2])
        detail = gap.dispatch_gaps(self.first["id"])
        self.assertEqual(len(detail["commitments"]), 2)
        # 原承诺仍然保留在旧时段，不会被改班覆盖。
        self.assertEqual(detail["commitments"][0]["window_display"], "2026-12-01 14:00-16:00")

    def test_shift_change_keeps_previous_receipt_and_commitment(self):
        receipt, _ = gap.create_receipt(dispatch_id=self.first["id"], station="淠河一号滩口", shift="白班")
        self.assertTrue(gap.assign(receipt["id"], vessel_id=1)[2])
        with store.edit("dispatch"):
            task = store.find("dispatch", self.first["id"])
            task["执行时段"] = "2026-12-01 15:00-17:00"
            task["值守班次"] = "晚班"
        detail = gap.dispatch_gaps(self.first["id"])
        self.assertTrue(detail["current_window_changed"])
        self.assertEqual(detail["receipts"][0]["window_text"], "2026-12-01 14:00-16:00")
        self.assertTrue(detail["receipts"][0]["window_changed"])
        self.assertFalse(detail["receipts"][0]["still_current_shift"])
        self.assertEqual(detail["accepted_vessel_no"], "VEHI-SP-001")
        self.assertEqual(detail["commitments"][0]["window_display"], "2026-12-01 14:00-16:00")
        self.assertEqual(
            [(item["vessel_no"], item["window_start"]) for item in detail["accepted_vessels"]],
            [("VEHI-SP-001", "2026-12-01T14:00")],
        )

    def test_pending_receipt_appears_in_new_shift_queue(self):
        self.set_vessels(出航状态="出航", 任务时段="2026-12-01 13:00-17:00", 回航时间="")
        receipt, _ = gap.create_receipt(dispatch_id=self.second["id"], station="淠河一号滩口", shift="晚班")
        gap.check(receipt["id"])
        queue = gap.queue(shift="晚班")
        self.assertEqual([item["receipt_no"] for item in queue], [receipt["receipt_no"]])
        self.assertTrue(queue[0]["still_current_shift"])
        # 换班的人默认也能看到别的班仍等船的单，只是标明不归本班。
        with store.edit("dispatch"):
            store.find("dispatch", self.second["id"])["执行时段"] = "2026-12-01 17:00-19:00"
        shifted = gap.queue(shift="晚班")[0]
        self.assertTrue(shifted["window_changed"])
        self.assertEqual(
            shifted["dispatch_window_display"], "2026-12-01 17:00-19:00"
        )
        other_shift = gap.queue(shift="白班")
        self.assertEqual(len(other_shift), 1)
        self.assertFalse(other_shift[0]["still_current_shift"])
        self.assertEqual(gap.queue(shift="白班", only_shift=True), [])

    def test_late_return_syncs_to_vehicle_then_gap_can_be_rechecked(self):
        self.only_one_vessel()
        receipt, _ = gap.create_receipt(dispatch_id=self.second["id"], station="淠河一号滩口", shift="白班")
        gap.check(receipt["id"])
        with store.edit("vehicle"):
            vessel = store.find("vehicle", 1)
            vessel.update(
                {
                    "出航状态": "回航中",
                    "任务时段": "2026-12-01 13:00-15:00",
                    "回航时间": "2026-12-01 15:10",
                }
            )
        before = gap.preview(self.second["id"])
        self.assertEqual(before["state"], "无可用船")
        self.assertIn("迟到回航", before["unavailable"][0]["reason"])
        self.vehicle.run_action(1, "同步回航")
        vessel = store.find("vehicle", 1)
        self.assertEqual(vessel["出航状态"], "在港")
        self.assertTrue(vessel["回航时间"])
        detail = gap.dispatch_gaps(self.second["id"])
        self.assertTrue(detail["receipts"][0]["gap_still_open"])
        self.assertEqual(
            store.get_refs_to("vehicle", 1)[-1]["ref_type"] if store.get_refs_to("vehicle", 1) else "",
            "",
        )

    def test_late_return_blocks_original_earlier_window(self):
        self.only_one_vessel()
        with store.edit("vehicle"):
            store.find("vehicle", 1).update(
                {
                    "出航状态": "回航中",
                    "任务时段": "2026-12-01 13:00-15:00",
                    "回航时间": "2026-12-01 15:10",
                }
            )
        self.vehicle.run_action(1, "同步回航")
        preview = gap.preview(self.second["id"])
        self.assertEqual(preview["state"], "无可用船")
        self.assertIn("晚于时段开始", preview["unavailable"][0]["reason"])

    def test_late_return_frees_vessel_for_task_moved_to_15(self):
        """同滩口：14 时申请被迟到回航挡住，改到 15 时的任务可以用这艘船。"""
        self.only_one_vessel()
        with store.edit("vehicle"):
            store.find("vehicle", 1).update(
                {
                    "出航状态": "回航中",
                    "任务时段": "2026-12-01 13:00-15:00",
                    "回航时间": "2026-12-01 14:10",
                }
            )
        self.vehicle.run_action(1, "同步回航")
        fourteen = gap.preview(self.first["id"], "2026-12-01 14:00-16:00")
        self.assertEqual(fourteen["state"], "无可用船")
        fifteen = gap.preview(self.second["id"], "2026-12-01 15:00-17:00")
        self.assertEqual(fifteen["state"], "待确认船号")
        receipt, _ = gap.create_receipt(
            dispatch_id=self.second["id"], window_text="2026-12-01 15:00-17:00", shift="晚班"
        )
        self.assertTrue(gap.assign(receipt["id"], vessel_id=1)[2])

    def test_late_return_does_not_block_a_later_day(self):
        self.only_one_vessel()
        with store.edit("vehicle"):
            store.find("vehicle", 1).update(
                {
                    "出航状态": "回航中",
                    "任务时段": "2026-12-01 13:00-15:00",
                    "回航时间": "2026-12-01 15:10",
                }
            )
        self.vehicle.run_action(1, "同步回航")
        later = self.make_task("次日巡护", "王河长", "2026-12-02 09:00-11:00", "白班")
        preview = gap.preview(later["id"])
        self.assertEqual(preview["state"], "待确认船号")

    def test_dispatch_view_lists_old_receipt_after_change(self):
        receipt, _ = gap.create_receipt(dispatch_id=self.first["id"], station="淠河一号滩口", shift="白班")
        gap.check(receipt["id"])
        with store.edit("dispatch"):
            store.find("dispatch", self.first["id"])["执行时段"] = "2026-12-01 15:00-17:00"
        detail = gap.dispatch_gaps(self.first["id"])
        self.assertEqual(len(detail["receipts"]), 1)
        self.assertTrue(detail["receipts"][0]["still_waiting"])


class AsgiClient:
    """不额外引入 HTTP 客户端依赖的最小 ASGI 调用器。"""

    def __init__(self, app):
        self.app = app

    def request(self, method, path, *, query=None, json_body=None):
        import asyncio
        from urllib.parse import urlencode

        raw_query = urlencode(query or {}, doseq=True).encode()
        path_part = path.split("?")[0]
        body = json.dumps(json_body).encode() if json_body is not None else b""
        messages = [{"type": "http.request", "body": body, "more_body": False}]
        sent = []

        async def receive():
            if messages:
                return messages.pop(0)
            return {"type": "http.disconnect"}

        async def send(message):
            sent.append(message)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": path_part,
            "raw_path": path_part.encode(),
            "query_string": raw_query,
            "root_path": "",
            "headers": [
                (b"host", b"testserver"),
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
            ],
            "client": ("127.0.0.1", 50000),
            "server": ("testserver", 80),
        }
        asyncio.run(self.app(scope, receive, send))
        status = next(m["status"] for m in sent if m["type"] == "http.response.start")
        payload = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
        return status, (json.loads(payload) if payload else None)

    def get(self, path, **query):
        return self.request("GET", path, query=query)

    def post(self, path, json_body=None, **query):
        return self.request("POST", path, query=query, json_body=json_body)


class TestTimeWindowParsing(unittest.TestCase):
    """执行时段写法各异，解析结果必须能支撑重叠判断。"""

    def test_common_formats(self):
        from datetime import date
        from app import time_window

        base = date(2026, 12, 1)
        equivalent = [
            "2026-12-01 14:00-16:00",
            "2026-12-01 14时-16时",
            "2026-12-01 14:00至16:00",
            "2026-12-01 14:00-2026-12-01 16:00",
            "14:00-16:00",
        ]
        parsed = [time_window.parse_window(text, base_date=base) for text in equivalent]
        self.assertTrue(all(item == parsed[0] for item in parsed))
        self.assertEqual(time_window.format_window(parsed[0]), "2026-12-01 14:00-16:00")

    def test_single_date_and_overnight(self):
        from datetime import date
        from app import time_window

        base = date(2026, 12, 1)
        all_day = time_window.parse_window("2026-12-01", base_date=base)
        self.assertEqual(
            time_window.format_window(all_day), "2026-12-01至2026-12-01"
        )
        overnight = time_window.parse_window(
            "2026-12-01 22:00-2026-12-02 02:00", base_date=base
        )
        self.assertEqual(time_window.format_window(overnight), "2026-12-01 22:00至2026-12-02 02:00")

    def test_unparsable_returns_none(self):
        from app import time_window

        for text in ("每周一次", "待定", "", None):
            self.assertIsNone(time_window.parse_window(text))


class TestGapApi(unittest.TestCase):
    tag = "gap_api"

    @classmethod
    def setUpClass(cls):
        cls._db_path = reset_store("gap_api")
        from app.main import app
        cls.client = AsgiClient(app)

    @classmethod
    def tearDownClass(cls):
        clear_read_failure()
        Path(cls._db_path).unlink(missing_ok=True)

    def test_api_flow(self):
        status, created = self.client.post(
            "/api/dispatch",
            json_body={"values": {
                "任务内容": "接口巡护", "指派人员": "张巡护",
                "执行时段": "2026-12-01 14:00-16:00", "负责人": "张巡护",
                "滩口": "淠河一号滩口", "值守班次": "白班",
            }},
        )
        self.assertEqual(status, 200)
        task_id = created["entry"]["id"]
        status, receipt = self.client.post(
            f"/api/dispatch/{task_id}/vessel-gap",
            station="淠河一号滩口", shift="白班",
        )
        self.assertEqual(status, 200)
        self.assertTrue(receipt["ok"])
        receipt_id = receipt["entry"]["id"]
        _, checked = self.client.post(f"/api/vessel-gap/{receipt_id}/check")
        self.assertEqual(checked["entry"]["state"], "待确认船号")
        _, assigned = self.client.post(
            f"/api/vessel-gap/{receipt_id}/assign", json_body={"vessel_id": 1}
        )
        self.assertTrue(assigned["ok"])
        _, detail = self.client.get(f"/api/dispatch/{task_id}/vessel-gap")
        self.assertEqual(detail["accepted_vessel_no"], "VEHI-SP-001")
        _, queue = self.client.get("/api/vessel-gap/queue")
        self.assertNotIn(receipt_id, [item["id"] for item in queue["items"]])
        _, history = self.client.get("/api/vessel-gap")
        self.assertIn(receipt_id, [item["id"] for item in history["items"]])
        _, availability = self.client.get(f"/api/dispatch/{task_id}/vessel-availability")
        self.assertIn(availability["state"], ("待确认船号", "无可用船"))
        _, vehicle_queue = self.client.get(f"/api/vehicle/1/vessel-gap-queue")
        self.assertEqual(vehicle_queue, [])

    def test_api_404s_and_read_failure_shape(self):
        status, _ = self.client.get("/api/dispatch/9999/vessel-gap")
        self.assertEqual(status, 404)
        simulate_read_failure("船艇服务不可达")
        _, availability = self.client.get("/api/dispatch/1/vessel-availability", window="2026-12-01 14:00-16:00")
        clear_read_failure()
        self.assertEqual(availability["state"], "读取失败")
        self.assertIn("不代表", availability["reason"])


if __name__ == "__main__":
    unittest.main()
