"""Workout logging, bodyweight check-in, and single-user analytics routes."""

import json
import sqlite3
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from backend.analytics import get_block_charts, get_block_dashboard, get_weekly_recap
from backend.auth import get_current_user, require_block_owner, utc_now_iso
from backend.db import get_conn
from backend.plans import compute_sets_summary
from backend.schemas import (
    BodyweightLogRequest,
    WorkoutLogCreateRequest,
    WorkoutLogUpdateRequest,
)

router = APIRouter(prefix="/api", tags=["logs"])


def _resolve_log_metrics(
    working_weight: Optional[float],
    one_rm: Optional[float],
    sets_list: Optional[List[Dict[str, Any]]],
) -> Dict[str, Any]:
    sets_clean = sets_list or []
    top_from_sets, est_1rm, vol = compute_sets_summary(sets_clean)
    final_working = working_weight if working_weight is not None else top_from_sets
    if final_working is None and one_rm is None and not sets_clean:
        raise HTTPException(
            status_code=400,
            detail="Provide working_weight, one_rm, or at least one set",
        )
    return {
        "working_weight": final_working,
        "one_rm": one_rm,
        "estimated_1rm": est_1rm,
        "sets_json": json.dumps(sets_clean),
        "total_volume": vol,
    }


def _check_is_pr(
    conn: sqlite3.Connection,
    block_id: int,
    user_id: int,
    block_exercise_id: int,
    log_date: str,
    working_weight: Optional[float],
    one_rm: Optional[float],
    estimated_1rm: Optional[float],
    exclude_log_id: Optional[int] = None,
) -> int:
    query = """
        SELECT working_weight, one_rm, estimated_1rm
        FROM workout_logs
        WHERE block_id = ? AND user_id = ? AND block_exercise_id = ?
    """
    params: List[Any] = [block_id, user_id, block_exercise_id]
    if exclude_log_id is not None:
        query += " AND (log_date < ? OR (log_date = ? AND id < ?))"
        params.extend([log_date, log_date, exclude_log_id])
    else:
        query += " AND log_date <= ?"
        params.append(log_date)

    prior = conn.execute(query, params).fetchall()
    if not prior:
        return 0

    best_ww = max((float(r["working_weight"]) for r in prior if r["working_weight"] is not None), default=None)
    best_1rm_vals = [
        float(r["one_rm"] or r["estimated_1rm"])
        for r in prior
        if (r["one_rm"] is not None or r["estimated_1rm"] is not None)
    ]
    best_1rm = max(best_1rm_vals, default=None)

    if working_weight is not None and best_ww is not None and working_weight > best_ww:
        return 1
    cur_1rm = one_rm if one_rm is not None else estimated_1rm
    if cur_1rm is not None and best_1rm is not None and cur_1rm > best_1rm:
        return 1
    return 0


def _recompute_exercise_pr_flags(
    conn: sqlite3.Connection,
    block_id: int,
    user_id: int,
    block_exercise_id: int,
) -> None:
    rows = conn.execute(
        """
        SELECT id, working_weight, one_rm, estimated_1rm, is_pr
        FROM workout_logs
        WHERE block_id = ? AND user_id = ? AND block_exercise_id = ?
        ORDER BY log_date ASC, id ASC
        """,
        (block_id, user_id, block_exercise_id),
    ).fetchall()
    best_ww: Optional[float] = None
    best_1rm: Optional[float] = None
    for idx, r in enumerate(rows):
        ww = float(r["working_weight"]) if r["working_weight"] is not None else None
        cur_1rm = (
            float(r["one_rm"])
            if r["one_rm"] is not None
            else (float(r["estimated_1rm"]) if r["estimated_1rm"] is not None else None)
        )
        if idx == 0:
            is_pr = 0
        else:
            is_pr = 1 if (
                (ww is not None and best_ww is not None and ww > best_ww)
                or (cur_1rm is not None and best_1rm is not None and cur_1rm > best_1rm)
            ) else 0
        if ww is not None:
            best_ww = ww if best_ww is None else max(best_ww, ww)
        if cur_1rm is not None:
            best_1rm = cur_1rm if best_1rm is None else max(best_1rm, cur_1rm)
        if int(r["is_pr"] or 0) != is_pr:
            conn.execute("UPDATE workout_logs SET is_pr = ? WHERE id = ?", (is_pr, r["id"]))


def _merge_two_log_payloads(base: Dict[str, Any], inc: Dict[str, Any]) -> Dict[str, Any]:
    """Merge an incoming workout log into a same-day base log (parity with localStore.js)."""
    base_sets = base.get("sets") if isinstance(base.get("sets"), list) else []
    inc_sets = inc.get("sets") if isinstance(inc.get("sets"), list) else []
    merged_sets = list(base_sets) + list(inc_sets)
    top_from_sets, best_1rm, vol = compute_sets_summary(merged_sets)

    ww_candidates = [
        float(v)
        for v in (base.get("working_weight"), inc.get("working_weight"), top_from_sets)
        if v is not None
    ]
    working_weight = max(ww_candidates) if ww_candidates else None

    orm_candidates = [
        float(v)
        for v in (base.get("one_rm"), inc.get("one_rm"))
        if v is not None
    ]
    one_rm = max(orm_candidates) if orm_candidates else None

    est_1rm = (
        best_1rm
        if merged_sets
        else (base.get("estimated_1rm") if base.get("estimated_1rm") is not None else inc.get("estimated_1rm"))
    )
    total_volume = vol if merged_sets else 0.0

    note_parts: List[str] = []
    for raw in (base.get("notes"), inc.get("notes")):
        clean = str(raw or "").strip()
        if clean and clean not in note_parts:
            note_parts.append(clean)

    return {
        "working_weight": working_weight,
        "one_rm": one_rm,
        "estimated_1rm": est_1rm,
        "sets": merged_sets,
        "sets_json": json.dumps(merged_sets),
        "total_volume": total_volume,
        "notes": " · ".join(note_parts),
    }


def _row_to_log_dict(row: sqlite3.Row) -> Dict[str, Any]:
    d = dict(row)
    try:
        d["sets"] = json.loads(d.get("sets_json") or "[]")
    except json.JSONDecodeError:
        d["sets"] = []
    return d


@router.post("/blocks/{block_id}/logs", status_code=201)
def create_workout_log(
    block_id: int,
    payload: WorkoutLogCreateRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    sets_dicts = [s.model_dump() for s in (payload.sets or [])]
    metrics = _resolve_log_metrics(payload.working_weight, payload.one_rm, sets_dicts)
    now = utc_now_iso()

    with get_conn() as conn:
        require_block_owner(conn, block_id, current_user["id"])
        ex = conn.execute(
            "SELECT * FROM block_exercises WHERE id = ? AND block_id = ?",
            (payload.block_exercise_id, block_id),
        ).fetchone()
        if ex is None:
            raise HTTPException(status_code=404, detail="Exercise not found in this block")

        existing_rows = conn.execute(
            """
            SELECT * FROM workout_logs
            WHERE block_id = ? AND user_id = ? AND block_exercise_id = ? AND log_date = ?
            ORDER BY created_at ASC, id ASC
            """,
            (block_id, current_user["id"], payload.block_exercise_id, payload.log_date),
        ).fetchall()

        incoming_dict = {
            "working_weight": metrics["working_weight"],
            "one_rm": metrics["one_rm"],
            "estimated_1rm": metrics["estimated_1rm"],
            "sets": sets_dicts,
            "notes": payload.notes.strip(),
        }

        if existing_rows:
            merged_flag = True
            keeper = _row_to_log_dict(existing_rows[0])
            keeper_id = keeper["id"]
            for dup in existing_rows[1:]:
                keeper.update(_merge_two_log_payloads(keeper, _row_to_log_dict(dup)))
                conn.execute("DELETE FROM workout_logs WHERE id = ?", (dup["id"],))
            merged = _merge_two_log_payloads(keeper, incoming_dict)
            conn.execute(
                """
                UPDATE workout_logs
                SET working_weight = ?, one_rm = ?, estimated_1rm = ?,
                    sets_json = ?, total_volume = ?, notes = ?
                WHERE id = ?
                """,
                (
                    merged["working_weight"],
                    merged["one_rm"],
                    merged["estimated_1rm"],
                    merged["sets_json"],
                    merged["total_volume"],
                    merged["notes"],
                    keeper_id,
                ),
            )
            log_id = keeper_id
        else:
            merged_flag = False
            cur = conn.execute(
                """
                INSERT INTO workout_logs(
                    block_id, user_id, block_exercise_id, log_date,
                    working_weight, one_rm, estimated_1rm, sets_json,
                    total_volume, is_pr, notes, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                """,
                (
                    block_id,
                    current_user["id"],
                    payload.block_exercise_id,
                    payload.log_date,
                    metrics["working_weight"],
                    metrics["one_rm"],
                    metrics["estimated_1rm"],
                    metrics["sets_json"],
                    metrics["total_volume"],
                    payload.notes.strip(),
                    now,
                ),
            )
            log_id = cur.lastrowid

        _recompute_exercise_pr_flags(
            conn, block_id, current_user["id"], payload.block_exercise_id
        )
        row = conn.execute("SELECT * FROM workout_logs WHERE id = ?", (log_id,)).fetchone()
        out = dict(row)
        out["sets"] = json.loads(out.get("sets_json") or "[]")
        out["exercise_name"] = ex["name"]
        out["merged"] = merged_flag
        return out


@router.patch("/logs/{log_id}")
def update_workout_log(
    log_id: int,
    payload: WorkoutLogUpdateRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    with get_conn() as conn:
        existing = conn.execute("SELECT * FROM workout_logs WHERE id = ?", (log_id,)).fetchone()
        if existing is None:
            raise HTTPException(status_code=404, detail="Workout log not found")
        if existing["user_id"] != current_user["id"]:
            raise HTTPException(status_code=403, detail="You can only edit your own logs")

        log_date = payload.log_date or existing["log_date"]
        notes = payload.notes.strip() if payload.notes is not None else existing["notes"]

        if payload.sets is not None:
            sets_dicts = [s.model_dump() for s in payload.sets]
        else:
            sets_dicts = json.loads(existing["sets_json"] or "[]")

        fields_set = payload.model_fields_set
        ww = (
            payload.working_weight
            if "working_weight" in fields_set
            else existing["working_weight"]
        )
        one_rm = payload.one_rm if "one_rm" in fields_set else existing["one_rm"]
        metrics = _resolve_log_metrics(ww, one_rm, sets_dicts)

        collisions = conn.execute(
            """
            SELECT * FROM workout_logs
            WHERE block_id = ? AND user_id = ? AND block_exercise_id = ?
              AND log_date = ? AND id != ?
            ORDER BY created_at ASC, id ASC
            """,
            (
                existing["block_id"],
                current_user["id"],
                existing["block_exercise_id"],
                log_date,
                log_id,
            ),
        ).fetchall()

        if collisions:
            merged_flag = True
            keeper_id = existing["id"]
            edited_dict = {
                "working_weight": metrics["working_weight"],
                "one_rm": metrics["one_rm"],
                "estimated_1rm": metrics["estimated_1rm"],
                "sets": sets_dicts,
                "notes": notes,
            }
            target_keeper = _row_to_log_dict(collisions[0])
            target_id = target_keeper["id"]
            for extra in collisions[1:]:
                target_keeper.update(_merge_two_log_payloads(target_keeper, _row_to_log_dict(extra)))
                conn.execute("DELETE FROM workout_logs WHERE id = ?", (extra["id"],))
            merged = _merge_two_log_payloads(target_keeper, edited_dict)
            conn.execute(
                """
                UPDATE workout_logs
                SET working_weight = ?, one_rm = ?, estimated_1rm = ?,
                    sets_json = ?, total_volume = ?, notes = ?
                WHERE id = ?
                """,
                (
                    merged["working_weight"],
                    merged["one_rm"],
                    merged["estimated_1rm"],
                    merged["sets_json"],
                    merged["total_volume"],
                    merged["notes"],
                    target_id,
                ),
            )
            conn.execute("DELETE FROM workout_logs WHERE id = ?", (keeper_id,))
            final_id = target_id
        else:
            merged_flag = False
            conn.execute(
                """
                UPDATE workout_logs
                SET log_date = ?, working_weight = ?, one_rm = ?, estimated_1rm = ?,
                    sets_json = ?, total_volume = ?, notes = ?
                WHERE id = ?
                """,
                (
                    log_date,
                    metrics["working_weight"],
                    metrics["one_rm"],
                    metrics["estimated_1rm"],
                    metrics["sets_json"],
                    metrics["total_volume"],
                    notes,
                    log_id,
                ),
            )
            final_id = log_id

        _recompute_exercise_pr_flags(
            conn, existing["block_id"], current_user["id"], existing["block_exercise_id"]
        )
        row = conn.execute("SELECT * FROM workout_logs WHERE id = ?", (final_id,)).fetchone()
        out = dict(row)
        out["sets"] = json.loads(out.get("sets_json") or "[]")
        out["merged"] = merged_flag
        return out


@router.delete("/logs/{log_id}")
def delete_workout_log(
    log_id: int,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    with get_conn() as conn:
        existing = conn.execute("SELECT * FROM workout_logs WHERE id = ?", (log_id,)).fetchone()
        if existing is None:
            raise HTTPException(status_code=404, detail="Workout log not found")
        if existing["user_id"] != current_user["id"]:
            raise HTTPException(status_code=403, detail="You can only delete your own logs")
        conn.execute("DELETE FROM workout_logs WHERE id = ?", (log_id,))
        _recompute_exercise_pr_flags(
            conn, existing["block_id"], current_user["id"], existing["block_exercise_id"]
        )
    return {"ok": True, "id": log_id}


@router.post("/blocks/{block_id}/bodyweight")
def upsert_bodyweight(
    block_id: int,
    payload: BodyweightLogRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    now = utc_now_iso()
    with get_conn() as conn:
        require_block_owner(conn, block_id, current_user["id"])
        conn.execute(
            """
            INSERT INTO bodyweight_logs(block_id, user_id, log_date, weight, notes, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(block_id, user_id, log_date)
            DO UPDATE SET weight = excluded.weight, notes = excluded.notes, created_at = excluded.created_at
            """,
            (block_id, current_user["id"], payload.log_date, payload.weight, payload.notes.strip(), now),
        )
        row = conn.execute(
            "SELECT * FROM bodyweight_logs WHERE block_id = ? AND user_id = ? AND log_date = ?",
            (block_id, current_user["id"], payload.log_date),
        ).fetchone()
        return dict(row)


@router.get("/blocks/{block_id}/dashboard")
def block_dashboard(
    block_id: int,
    ref_date: Optional[str] = Query(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    with get_conn() as conn:
        block = require_block_owner(conn, block_id, current_user["id"])
        return get_block_dashboard(conn, block, current_user["id"], ref_date=ref_date)


@router.get("/blocks/{block_id}/weekly")
def block_weekly(
    block_id: int,
    week: Optional[int] = Query(default=None, ge=1),
    ref_date: Optional[str] = Query(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    with get_conn() as conn:
        block = require_block_owner(conn, block_id, current_user["id"])
        return get_weekly_recap(conn, block, current_user["id"], week_num=week, ref_date=ref_date)


@router.get("/blocks/{block_id}/charts")
def block_charts(
    block_id: int,
    ref_date: Optional[str] = Query(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    with get_conn() as conn:
        block = require_block_owner(conn, block_id, current_user["id"])
        return get_block_charts(conn, block, current_user["id"], ref_date=ref_date)
