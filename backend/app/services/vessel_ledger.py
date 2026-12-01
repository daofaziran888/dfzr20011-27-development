"""船艇承诺台账：记录任务与船艇在某个时段上的正式承诺。

承诺一旦建立就带着提交时的时段快照；任务之后改班只更新任务自身的执行时段，
不会改写已经发出的承诺，因此改班后仍能回查此前申请与船号。
"""
from __future__ import annotations

from datetime import datetime
import sqlite3

from app.store import store

COMMIT_TYPES = ("正式承诺", "退回", "撤销", "回航同步")


def _rows(db: sqlite3.Connection, sql: str, params: tuple = ()) -> list[dict]:
    cursor = db.execute(sql, params)
    columns = [column[0] for column in cursor.description]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


class VesselCommitmentLedger:
    def ensure_schema(self, db: sqlite3.Connection) -> None:
        db.execute(
            "CREATE TABLE IF NOT EXISTS vessel_commitments ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "dispatch_id INTEGER NOT NULL, "
            "vessel_id INTEGER, "
            "vessel_no TEXT, "
            "commit_type TEXT NOT NULL, "
            "window_start TEXT, "
            "window_end TEXT, "
            "original_window TEXT, "
            "boat_state TEXT, "
            "operator TEXT, "
            "note TEXT, "
            "created_at TEXT NOT NULL)"
        )

    def ensure(self) -> None:
        active = store._active_db()
        if active is not None:
            self.ensure_schema(active)
            return
        with store.connect() as db:
            self.ensure_schema(db)
            db.commit()

    def record(
        self,
        *,
        dispatch_id: int,
        commit_type: str,
        vessel_id: int | None = None,
        vessel_no: str = "",
        window: tuple[datetime, datetime] | None = None,
        original_window: str = "",
        boat_state: str = "",
        operator: str = "",
        note: str = "",
        db: sqlite3.Connection | None = None,
    ) -> dict:
        if db is None:
            active = store._active_db()
            if active is not None:
                db = active
            else:
                with store.connect() as own:
                    self.ensure_schema(own)
                    result = self.record(
                        dispatch_id=dispatch_id,
                        commit_type=commit_type,
                        vessel_id=vessel_id,
                        vessel_no=vessel_no,
                        window=window,
                        original_window=original_window,
                        boat_state=boat_state,
                        operator=operator,
                        note=note,
                        db=own,
                    )
                    own.commit()
                    return result
        self.ensure_schema(db)
        cursor = db.execute(
            "INSERT INTO vessel_commitments "
            "(dispatch_id, vessel_id, vessel_no, commit_type, window_start, window_end, "
            "original_window, boat_state, operator, note, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                dispatch_id,
                vessel_id,
                vessel_no,
                commit_type,
                window[0].isoformat(timespec="minutes") if window else None,
                window[1].isoformat(timespec="minutes") if window else None,
                original_window,
                boat_state,
                operator,
                note,
                datetime.now().isoformat(timespec="seconds"),
            ),
        )
        return {
            "id": int(cursor.lastrowid),
            "dispatch_id": dispatch_id,
            "vessel_id": vessel_id,
            "vessel_no": vessel_no,
            "commit_type": commit_type,
            "window_start": window[0].isoformat(timespec="minutes") if window else None,
            "window_end": window[1].isoformat(timespec="minutes") if window else None,
            "original_window": original_window,
            "boat_state": boat_state,
            "operator": operator,
            "note": note,
        }


ledger = VesselCommitmentLedger()


def ensure_schema() -> None:
    ledger.ensure()


def record(*args, **kwargs) -> dict:
    return ledger.record(*args, **kwargs)


def for_dispatch(dispatch_id: int) -> list[dict]:
    ledger.ensure()
    with store.connect() as db:
        return _rows(
            db,
            "SELECT * FROM vessel_commitments WHERE dispatch_id=? ORDER BY id",
            (dispatch_id,),
        )


def for_vessel(vessel_id: int) -> list[dict]:
    ledger.ensure()
    with store.connect() as db:
        return _rows(
            db,
            "SELECT * FROM vessel_commitments WHERE vessel_id=? ORDER BY id",
            (vessel_id,),
        )


def all_records() -> list[dict]:
    ledger.ensure()
    with store.connect() as db:
        return _rows(db, "SELECT * FROM vessel_commitments ORDER BY id")
