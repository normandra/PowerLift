"""End-to-end API integration tests for single-user PairLift workflows & legacy DB migration."""

import sqlite3
from fastapi.testclient import TestClient

from backend.db import init_db
from backend.main import app


def _make_client(tmp_path, monkeypatch, filename="test_pairlift.db"):
    db_file = tmp_path / filename
    monkeypatch.setenv("PAIRLIFT_DB", str(db_file))
    init_db()
    return TestClient(app)


def test_single_user_lifecycle_and_isolation(tmp_path, monkeypatch):
    db_file = tmp_path / "test_single.db"
    monkeypatch.setenv("PAIRLIFT_DB", str(db_file))
    init_db()

    client_a = TestClient(app)
    client_b = TestClient(app)

    # 1. Register user A and user B
    r_a = client_a.post(
        "/api/auth/register",
        json={"username": "norman", "display_name": "Norman", "password": "secret"},
    )
    assert r_a.status_code == 201

    r_b = client_b.post(
        "/api/auth/register",
        json={"username": "other", "display_name": "Other", "password": "secret"},
    )
    assert r_b.status_code == 201

    # 2. User A creates a 14-week block defaulting to Big 3 + bodyweight
    blk_res = client_a.post(
        "/api/blocks",
        json={
            "name": "Winter Block",
            "start_date": "2026-11-01",
            "duration_weeks": 14,
            "track_bodyweight": True,
            "weekly_session_goal": 3,
        },
    )
    assert blk_res.status_code == 201
    blk_data = blk_res.json()
    block_id = blk_data["block"]["id"]
    ex_names = [e["name"] for e in blk_data["exercises"]]
    assert ex_names == ["Squat", "Bench", "Deadlift"]
    ex_by_name = {e["name"]: e["id"] for e in blk_data["exercises"]}

    # User B cannot access User A's block
    assert client_b.get(f"/api/blocks/{block_id}").status_code == 403
    assert client_b.get(f"/api/blocks/{block_id}/dashboard").status_code == 403
    assert client_b.delete(f"/api/blocks/{block_id}").status_code == 403

    # 3. User A configures Linear plan on Bench/Squat and 5/3/1 on Deadlift
    plan_res = client_a.put(
        f"/api/blocks/{block_id}/my-plan",
        json={
            "plan_type": "linear",
            "bodyweight_start": 68.4,
            "bodyweight_goal": 66.0,
            "targets": [
                {"block_exercise_id": ex_by_name["Squat"], "start_weight": 60, "goal_weight": 120, "increment": 2.5},
                {"block_exercise_id": ex_by_name["Bench"], "start_weight": 50, "goal_weight": 100, "increment": 2.5},
                {
                    "block_exercise_id": ex_by_name["Deadlift"],
                    "plan_type": "531",
                    "start_weight": 80,
                    "goal_weight": 160,
                    "increment": 2.5,
                    "config": {"training_max": 120, "cycle_increment": 5},
                },
            ],
        },
    )
    assert plan_res.status_code == 200
    assert plan_res.json()["plan"]["plan_type"] == "linear"

    # Plan preview
    prev = client_a.post(
        f"/api/blocks/{block_id}/plan-preview",
        json={"plan_type": "linear", "start_weight": 50, "goal_weight": 100, "increment": 2.5},
    )
    assert prev.status_code == 200
    assert prev.json()["day_1"]["target"] == 50.0
    assert prev.json()["final"]["target"] == 100.0

    # 4. Log quick working weight + sets×reps + PR detection
    log_1 = client_a.post(
        f"/api/blocks/{block_id}/logs",
        json={
            "block_exercise_id": ex_by_name["Bench"],
            "log_date": "2026-11-01",
            "working_weight": 50.0,
            "one_rm": 75.0,
            "notes": "Day 1 opener",
        },
    )
    assert log_1.status_code == 201
    assert log_1.json()["is_pr"] == 0
    log_1_id = log_1.json()["id"]

    log_2 = client_a.post(
        f"/api/blocks/{block_id}/logs",
        json={
            "block_exercise_id": ex_by_name["Bench"],
            "log_date": "2026-11-10",
            "sets": [
                {"weight": 50.0, "reps": 5},
                {"weight": 57.5, "reps": 6},
            ],
            "notes": "Beat Week 2 target!",
        },
    )
    assert log_2.status_code == 201
    l2 = log_2.json()
    assert l2["is_pr"] == 1
    assert l2["working_weight"] == 57.5
    assert l2["estimated_1rm"] == 69.0  # 57.5 * 1.2 = 69.0
    assert l2["total_volume"] == 50 * 5 + 57.5 * 6

    # Edit and delete ownership checks
    assert client_b.delete(f"/api/logs/{log_1_id}").status_code == 403
    patch_res = client_a.patch(f"/api/logs/{log_1_id}", json={"notes": "Updated opener"})
    assert patch_res.status_code == 200
    assert patch_res.json()["notes"] == "Updated opener"

    # Bodyweight check-in
    bw = client_a.post(
        f"/api/blocks/{block_id}/bodyweight",
        json={"log_date": "2026-11-11", "weight": 68.1},
    )
    assert bw.status_code == 200

    # 5. Verify dashboard, weekly, charts
    dash = client_a.get(f"/api/blocks/{block_id}/dashboard?ref_date=2026-11-12").json()
    assert dash["stats"]["sessions_logged"] == 2
    assert dash["stats"]["streak_weeks"] == 2
    assert dash["stats"]["total_prs"] == 1
    assert len(dash["recent_logs"]) == 2

    wk2 = client_a.get(f"/api/blocks/{block_id}/weekly?week=2&ref_date=2026-11-12").json()
    assert wk2["week_number"] == 2
    assert wk2["targets_hit"] == 1
    assert len(wk2["prs"]) == 1

    charts = client_a.get(f"/api/blocks/{block_id}/charts?ref_date=2026-11-12").json()
    bench_chart = next(e for e in charts["exercises"] if e["name"] == "Bench")
    assert len(bench_chart["target_series"]) == 98
    assert len(bench_chart["actual_points"]) == 2
    assert charts["bodyweight"]["enabled"] is True
    assert len(charts["bodyweight"]["actual_points"]) == 1

    # Archive block
    arch = client_a.patch(f"/api/blocks/{block_id}", json={"status": "archived"})
    assert arch.status_code == 200
    assert arch.json()["block"]["status"] == "archived"

    # Delete log
    assert client_a.delete(f"/api/logs/{log_1_id}").status_code == 200


def test_demo_endpoint(tmp_path, monkeypatch):
    client = _make_client(tmp_path, monkeypatch)
    res = client.post("/api/auth/demo")
    assert res.status_code == 200
    data = res.json()
    assert data["user"]["username"] == "demo_lifter"
    assert len(data["blocks"]) == 1
    bid = data["blocks"][0]["id"]
    dash = client.get(f"/api/blocks/{bid}/dashboard").json()
    assert {c["name"] for c in dash["today_cards"]} == {"Squat", "Bench", "Deadlift"}
    assert dash["stats"]["sessions_logged"] > 0


def test_create_block_persists_initial_is_tracked_flags(tmp_path, monkeypatch):
    client = _make_client(tmp_path, monkeypatch)
    res = client.post(
        "/api/auth/register",
        json={"username": "tracker", "display_name": "Tracker", "password": "secret"},
    )
    assert res.status_code == 201
    blk = client.post(
        "/api/blocks",
        json={
            "name": "Focus Block",
            "start_date": "2026-11-01",
            "duration_weeks": 8,
            "exercises": [
                {"name": "Squat", "default_increment": 2.5, "is_tracked": True},
                {"name": "Bench", "default_increment": 2.5, "is_tracked": False},
                {"name": "Deadlift", "default_increment": 2.5},
            ],
        },
    )
    assert blk.status_code == 201
    exercises = {e["name"]: e["is_tracked"] for e in blk.json()["exercises"]}
    assert exercises == {"Squat": True, "Bench": False, "Deadlift": True}


def test_legacy_group_schema_migrates_cleanly(tmp_path, monkeypatch):
    db_file = tmp_path / "legacy_v0.db"
    conn = sqlite3.connect(str(db_file))
    conn.executescript(
        """
        CREATE TABLE users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE,
            display_name TEXT NOT NULL,
            avatar_color TEXT NOT NULL DEFAULT '#FF6B57',
            password_hash TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE groups (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            invite_code TEXT NOT NULL UNIQUE,
            created_by INTEGER NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE group_members (
            group_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            role TEXT NOT NULL DEFAULT 'member',
            joined_at TEXT NOT NULL,
            PRIMARY KEY (group_id, user_id)
        );
        CREATE TABLE blocks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            group_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            start_date TEXT NOT NULL,
            duration_days INTEGER NOT NULL,
            track_bodyweight INTEGER NOT NULL DEFAULT 1,
            weekly_session_goal INTEGER NOT NULL DEFAULT 3,
            status TEXT NOT NULL DEFAULT 'active',
            created_by INTEGER NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE block_exercises (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            block_id INTEGER NOT NULL REFERENCES blocks(id) ON DELETE CASCADE,
            name TEXT NOT NULL,
            slug TEXT NOT NULL,
            default_increment REAL NOT NULL DEFAULT 2.5,
            sort_order INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE reactions (id INTEGER PRIMARY KEY);
        CREATE TABLE comments (id INTEGER PRIMARY KEY);
        CREATE TABLE nudges (id INTEGER PRIMARY KEY);

        INSERT INTO users(id, username, display_name, password_hash, created_at)
        VALUES (1, 'norman', 'Norman', 'x', '2026-11-01T00:00:00Z');
        INSERT INTO groups(id, name, invite_code, created_by, created_at)
        VALUES (1, 'Legacy Group', 'PAIR-1234', 1, '2026-11-01T00:00:00Z');
        INSERT INTO blocks(id, group_id, name, start_date, duration_days, created_by, created_at)
        VALUES (10, 1, 'Legacy Block', '2026-11-01', 98, 1, '2026-11-01T00:00:00Z');
        INSERT INTO block_exercises(id, block_id, name, slug)
        VALUES (100, 10, 'Squat', 'squat');
        """
    )
    conn.commit()
    conn.close()

    monkeypatch.setenv("PAIRLIFT_DB", str(db_file))
    init_db()

    conn2 = sqlite3.connect(str(db_file))
    conn2.row_factory = sqlite3.Row
    cols = {r["name"] for r in conn2.execute("PRAGMA table_info(blocks)").fetchall()}
    assert "user_id" in cols
    assert "group_id" not in cols
    blk = conn2.execute("SELECT * FROM blocks WHERE id = 10").fetchone()
    assert blk["user_id"] == 1
    assert blk["name"] == "Legacy Block"
    ex = conn2.execute("SELECT * FROM block_exercises WHERE block_id = 10").fetchone()
    assert ex["name"] == "Squat"
    tables = {
        r["name"]
        for r in conn2.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    assert "groups" not in tables
    assert "reactions" not in tables
    assert "nudges" not in tables
    conn2.close()


def test_tracking_toggles_hide_and_restore_without_data_loss(tmp_path, monkeypatch):
    client = _make_client(tmp_path, monkeypatch, "test_toggles.db")
    assert (
        client.post(
            "/api/auth/register",
            json={"username": "toggler", "display_name": "Toggler", "password": "secret"},
        ).status_code
        == 201
    )
    blk = client.post(
        "/api/blocks",
        json={"name": "Toggle Block", "start_date": "2026-11-01", "duration_weeks": 14, "track_bodyweight": True},
    ).json()
    block_id = blk["block"]["id"]
    ex = {e["name"]: e["id"] for e in blk["exercises"]}
    assert all(e["is_tracked"] is True for e in blk["exercises"])

    client.put(
        f"/api/blocks/{block_id}/my-plan",
        json={
            "plan_type": "linear",
            "bodyweight_start": 68.4,
            "bodyweight_goal": 66.0,
            "targets": [
                {"block_exercise_id": ex["Squat"], "start_weight": 60, "goal_weight": 120, "increment": 2.5},
                {"block_exercise_id": ex["Bench"], "start_weight": 50, "goal_weight": 100, "increment": 2.5},
                {"block_exercise_id": ex["Deadlift"], "start_weight": 80, "goal_weight": 160, "increment": 2.5},
            ],
        },
    )
    for name, wt in (("Squat", 60.0), ("Bench", 40.0), ("Deadlift", 80.0)):
        assert (
            client.post(
                f"/api/blocks/{block_id}/logs",
                json={"block_exercise_id": ex[name], "log_date": "2026-11-05", "working_weight": wt},
            ).status_code
            == 201
        )
    assert client.post(f"/api/blocks/{block_id}/bodyweight", json={"log_date": "2026-11-05", "weight": 68.0}).status_code == 200

    ref = "ref_date=2026-11-06"

    def snapshot():
        dash = client.get(f"/api/blocks/{block_id}/dashboard?{ref}").json()
        wk = client.get(f"/api/blocks/{block_id}/weekly?week=1&{ref}").json()
        charts = client.get(f"/api/blocks/{block_id}/charts?{ref}").json()
        return dash, wk, charts

    dash, wk, charts = snapshot()
    assert {c["name"] for c in dash["today_cards"]} == {"Squat", "Bench", "Deadlift"}
    assert dash["stats"]["total_kg_lifted"] == 180.0
    assert dash["bodyweight_card"]["enabled"] is True
    assert charts["bodyweight"]["enabled"] is True
    baseline_total = dash["stats"]["total_kg_lifted"]

    # Pause bodyweight + Bench
    res = client.patch(
        f"/api/blocks/{block_id}",
        json={"track_bodyweight": False, "exercise_tracking": {ex["Bench"]: False}},
    )
    assert res.status_code == 200
    detail = res.json()
    assert detail["block"]["track_bodyweight"] == 0
    flags = {e["name"]: e["is_tracked"] for e in detail["exercises"]}
    assert flags == {"Squat": True, "Bench": False, "Deadlift": True}
    assert len(detail["exercises"]) == 3  # paused lift is still listed for Setup

    dash, wk, charts = snapshot()
    assert {c["name"] for c in dash["today_cards"]} == {"Squat", "Deadlift"}
    assert dash["bodyweight_card"]["enabled"] is False
    assert dash["stats"]["total_kg_lifted"] == baseline_total - 40.0
    assert {r["exercise_name"] for r in dash["recent_logs"]} == {"Squat", "Deadlift"}
    assert {e["exercise_name"] for e in wk["exercises"]} == {"Squat", "Deadlift"}
    assert {e["name"] for e in charts["exercises"]} == {"Squat", "Deadlift"}
    assert charts["bodyweight"]["enabled"] is False

    blocks = client.get("/api/blocks").json()
    assert blocks[0]["exercise_count"] == 2

    # Plan targets & plan BW survive while paused
    plan = client.get(f"/api/blocks/{block_id}").json()["plan"]
    assert plan["bodyweight_start"] == 68.4 and plan["bodyweight_goal"] == 66.0
    assert {t["block_exercise_id"] for t in plan["targets"]} == set(ex.values())

    # Resume everything
    res = client.patch(
        f"/api/blocks/{block_id}",
        json={"track_bodyweight": True, "exercise_tracking": {ex["Bench"]: True}},
    )
    assert res.status_code == 200
    assert all(e["is_tracked"] is True for e in res.json()["exercises"])

    dash, wk, charts = snapshot()
    assert {c["name"] for c in dash["today_cards"]} == {"Squat", "Bench", "Deadlift"}
    bench_card = next(c for c in dash["today_cards"] if c["name"] == "Bench")
    assert bench_card["latest_log"]["working_weight"] == 40.0
    assert bench_card["start_weight"] == 50.0 and bench_card["goal_weight"] == 100.0
    assert dash["stats"]["total_kg_lifted"] == baseline_total
    assert dash["bodyweight_card"]["enabled"] is True
    assert dash["bodyweight_card"]["latest_log"]["weight"] == 68.0
    assert len(next(e for e in charts["exercises"] if e["name"] == "Bench")["actual_points"]) == 1
    assert charts["bodyweight"]["enabled"] is True
    assert len(charts["bodyweight"]["actual_points"]) == 1
    assert client.get("/api/blocks").json()[0]["exercise_count"] == 3


def test_init_db_adds_is_tracked_to_existing_block_exercises(tmp_path, monkeypatch):
    db_file = tmp_path / "pre_tracking.db"
    conn = sqlite3.connect(str(db_file))
    conn.executescript(
        """
        CREATE TABLE block_exercises (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            block_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            slug TEXT NOT NULL,
            default_increment REAL NOT NULL DEFAULT 2.5,
            sort_order INTEGER NOT NULL DEFAULT 0
        );
        INSERT INTO block_exercises(block_id, name, slug) VALUES (1, 'Squat', 'squat');
        """
    )
    conn.commit()
    conn.close()
    monkeypatch.setenv("PAIRLIFT_DB", str(db_file))
    init_db()
    init_db()  # idempotent
    conn = sqlite3.connect(str(db_file))
    cols = {r[1] for r in conn.execute("PRAGMA table_info(block_exercises)").fetchall()}
    assert "is_tracked" in cols
    assert conn.execute("SELECT is_tracked FROM block_exercises").fetchone()[0] == 1
    conn.close()


def test_multiset_rpe_log_dashboard_e1rm(tmp_path, monkeypatch):
    db_file = tmp_path / "test_rpe.db"
    client = _make_client(tmp_path, monkeypatch, "test_rpe.db")
    assert (
        client.post(
            "/api/auth/register",
            json={"username": "lifter", "display_name": "Lifter", "password": "secret"},
        ).status_code
        == 201
    )
    blk = client.post(
        "/api/blocks",
        json={"name": "RPE Block", "start_date": "2026-11-01", "duration_weeks": 14},
    ).json()
    block_id = blk["block"]["id"]
    dl = next(e["id"] for e in blk["exercises"] if e["name"] == "Deadlift")

    res = client.post(
        f"/api/blocks/{block_id}/logs",
        json={
            "block_exercise_id": dl,
            "log_date": "2026-11-10",
            "sets": [
                {"weight": 50, "reps": 6, "rpe": 4},
                {"weight": 70, "reps": 5, "rpe": 6},
                {"weight": 80, "reps": 3, "rpe": 8},
                {"weight": 90, "reps": 2, "rpe": 9},
            ],
        },
    )
    assert res.status_code == 201
    saved = res.json()
    assert saved["working_weight"] == 90.0
    assert saved["estimated_1rm"] == 99.0

    dash = client.get(f"/api/blocks/{block_id}/dashboard?ref_date=2026-11-12").json()
    card = next(c for c in dash["today_cards"] if c["name"] == "Deadlift")
    assert card["latest_1rm"] == 99.0
    assert card["latest_1rm_is_estimated"] is True
    assert card["latest_metric_log"]["estimated_1rm"] == 99.0
    assert card["latest_metric_log"]["sets"][3]["rpe"] == 9

    # Legacy rows stored with a pre-RPE estimate are recomputed on read.
    conn = sqlite3.connect(str(db_file))
    conn.execute("UPDATE workout_logs SET estimated_1rm = 96.0")
    conn.commit()
    conn.close()
    dash = client.get(f"/api/blocks/{block_id}/dashboard?ref_date=2026-11-12").json()
    card = next(c for c in dash["today_cards"] if c["name"] == "Deadlift")
    assert card["latest_1rm"] == 99.0

    # explicit one_rm wins and is flagged as not estimated
    client.post(
        f"/api/blocks/{block_id}/logs",
        json={"block_exercise_id": dl, "log_date": "2026-11-11", "one_rm": 105.0, "working_weight": 90.0},
    )
    dash = client.get(f"/api/blocks/{block_id}/dashboard?ref_date=2026-11-12").json()
    card = next(c for c in dash["today_cards"] if c["name"] == "Deadlift")
    assert card["latest_1rm"] == 105.0
    assert card["latest_1rm_is_estimated"] is False

    charts = client.get(f"/api/blocks/{block_id}/charts?ref_date=2026-11-12").json()
    dl_chart = next(e for e in charts["exercises"] if e["name"] == "Deadlift")
    assert dl_chart["actual_points"][0]["estimated_1rm"] == 99.0
    assert dl_chart["actual_points"][0]["working_weight"] == 90.0
    assert dl_chart["actual_points"][0]["top_set"] == {"weight": 90.0, "reps": 2, "rpe": 9.0}
    assert dl_chart["actual_points"][0]["set_count"] == 4


def test_peak_pr_progress_and_log_edit_recomputes_prs(tmp_path, monkeypatch):
    client = _make_client(tmp_path, monkeypatch, "test_peak_and_edit.db")
    assert (
        client.post(
            "/api/auth/register",
            json={"username": "peaker", "display_name": "Peaker", "password": "secret"},
        ).status_code
        == 201
    )
    blk = client.post(
        "/api/blocks",
        json={"name": "Peak Block", "start_date": "2026-11-01", "duration_weeks": 14},
    ).json()
    block_id = blk["block"]["id"]
    sq = next(e["id"] for e in blk["exercises"] if e["name"] == "Squat")

    client.put(
        f"/api/blocks/{block_id}/my-plan",
        json={
            "plan_type": "linear",
            "targets": [
                {
                    "block_exercise_id": sq,
                    "target_metric": "one_rm",
                    "start_weight": 100,
                    "goal_weight": 120,
                    "increment": 2.5,
                }
            ],
        },
    )

    l1 = client.post(
        f"/api/blocks/{block_id}/logs",
        json={"block_exercise_id": sq, "log_date": "2026-11-01", "one_rm": 100.0, "notes": "Opener"},
    ).json()
    assert l1["is_pr"] == 0

    l2 = client.post(
        f"/api/blocks/{block_id}/logs",
        json={"block_exercise_id": sq, "log_date": "2026-11-10", "one_rm": 120.0, "notes": "Hit goal!"},
    ).json()
    assert l2["is_pr"] == 1

    # Lighter session after hitting 100% of goal — lift must remain marked done!
    l3 = client.post(
        f"/api/blocks/{block_id}/logs",
        json={"block_exercise_id": sq, "log_date": "2026-11-17", "one_rm": 105.0, "notes": "Deload"},
    ).json()
    assert l3["is_pr"] == 0

    dash = client.get(f"/api/blocks/{block_id}/dashboard?ref_date=2026-11-17").json()
    sq_card = next(c for c in dash["today_cards"] if c["name"] == "Squat")
    assert sq_card["best_value"] == 120.0
    assert sq_card["pct_to_goal"] == 100.0
    assert sq_card["goal_reached"] is True

    # Charts expose sets & notes for Table View editing
    charts = client.get(f"/api/blocks/{block_id}/charts?ref_date=2026-11-17").json()
    sq_chart = next(e for e in charts["exercises"] if e["name"] == "Squat")
    assert sq_chart["actual_points"][1]["notes"] == "Hit goal!"
    assert sq_chart["actual_points"][1]["sets"] == []

    # PATCH clearing explicit one_rm and providing sets recomputes e1RM & chronological PR flags
    upd = client.patch(
        f"/api/logs/{l2['id']}",
        json={
            "one_rm": None,
            "working_weight": None,
            "sets": [{"weight": 90.0, "reps": 1, "rpe": 10}],
            "notes": "Edited down",
        },
    ).json()
    assert upd["one_rm"] is None
    assert upd["estimated_1rm"] == 90.0
    assert upd["working_weight"] == 90.0
    assert upd["is_pr"] == 0

    # l3 (105 kg) is now the PR over l1 (100 kg) and l2 (90 kg), and goal_reached is now False
    charts_after = client.get(f"/api/blocks/{block_id}/charts?ref_date=2026-11-17").json()
    sq_pts = next(e for e in charts_after["exercises"] if e["name"] == "Squat")["actual_points"]
    assert [p["is_pr"] for p in sq_pts] == [False, False, True]
    dash_after = client.get(f"/api/blocks/{block_id}/dashboard?ref_date=2026-11-17").json()
    sq_card_after = next(c for c in dash_after["today_cards"] if c["name"] == "Squat")
    assert sq_card_after["best_value"] == 105.0
    assert sq_card_after["goal_reached"] is False

    # A multi-rep set with high e1RM (>= 120 kg) must NOT move the tested-1RM progress bar or mark Goal Done,
    # while latest_1rm and chart points still keep e1RM intact.
    client.post(
        f"/api/blocks/{block_id}/logs",
        json={
            "block_exercise_id": sq,
            "log_date": "2026-11-18",
            "sets": [{"weight": 105.0, "reps": 5, "rpe": 10}],  # e1RM = 122.5, no single
        },
    )
    dash_est = client.get(f"/api/blocks/{block_id}/dashboard?ref_date=2026-11-18").json()
    sq_card_est = next(c for c in dash_est["today_cards"] if c["name"] == "Squat")
    assert sq_card_est["best_value"] == 105.0
    assert sq_card_est["pct_to_goal"] == 25.0
    assert sq_card_est["goal_reached"] is False
    assert sq_card_est["latest_1rm"] == 122.5
    assert sq_card_est["latest_1rm_is_estimated"] is True
    charts_est = client.get(f"/api/blocks/{block_id}/charts?ref_date=2026-11-18").json()
    sq_pts_est = next(e for e in charts_est["exercises"] if e["name"] == "Squat")["actual_points"]
    assert sq_pts_est[-1]["metric_value"] == 122.5

    # Logging an actual 1-rep set at 120 kg DOES mark the progress bar done (100% / Goal Done)
    # and ignores RPE-boosted singles (e.g. 115x1 @ RPE 8 -> e1RM 126.5, tested 1RM 120.0).
    client.post(
        f"/api/blocks/{block_id}/logs",
        json={
            "block_exercise_id": sq,
            "log_date": "2026-11-19",
            "sets": [{"weight": 115.0, "reps": 1, "rpe": 8}, {"weight": 120.0, "reps": 1}],
        },
    )
    dash_tested = client.get(f"/api/blocks/{block_id}/dashboard?ref_date=2026-11-19").json()
    sq_card_tested = next(c for c in dash_tested["today_cards"] if c["name"] == "Squat")
    assert sq_card_tested["best_value"] == 120.0
    assert sq_card_tested["pct_to_goal"] == 100.0
    assert sq_card_tested["goal_reached"] is True


def test_same_day_logs_merge_into_single_session(tmp_path, monkeypatch):
    client = _make_client(tmp_path, monkeypatch, "test_same_day_merge.db")
    assert (
        client.post(
            "/api/auth/register",
            json={"username": "merger", "display_name": "Merger", "password": "secret"},
        ).status_code
        == 201
    )
    blk = client.post(
        "/api/blocks",
        json={"name": "Merge Block", "start_date": "2026-12-01", "duration_weeks": 14},
    ).json()
    block_id = blk["block"]["id"]
    sq = next(e["id"] for e in blk["exercises"] if e["name"] == "Squat")

    client.put(
        f"/api/blocks/{block_id}/my-plan",
        json={
            "plan_type": "linear",
            "targets": [
                {"block_exercise_id": sq, "target_metric": "one_rm", "start_weight": 90, "goal_weight": 110, "increment": 2.5}
            ],
        },
    )

    first = client.post(
        f"/api/blocks/{block_id}/logs",
        json={
            "block_exercise_id": sq,
            "log_date": "2026-12-24",
            "working_weight": 80.0,
            "one_rm": 90.0,
            "sets": [{"weight": 80.0, "reps": 5, "rpe": 7}],
            "notes": "Working set",
        },
    ).json()
    assert first["merged"] is False

    second = client.post(
        f"/api/blocks/{block_id}/logs",
        json={
            "block_exercise_id": sq,
            "log_date": "2026-12-24",
            "working_weight": 100.0,
            "sets": [{"weight": 100.0, "reps": 1, "rpe": 9}],
            "notes": "Heavy single",
        },
    ).json()
    assert second["merged"] is True
    assert second["id"] == first["id"]
    assert second["working_weight"] == 100.0
    assert second["one_rm"] == 90.0
    assert second["estimated_1rm"] == 106.5
    assert second["total_volume"] == 500.0
    assert len(second["sets"]) == 2
    assert second["notes"] == "Working set · Heavy single"

    # Dashboard sees 1 session with tested 1RM 100 kg (50% of 90 -> 110)
    dash = client.get(f"/api/blocks/{block_id}/dashboard?ref_date=2026-12-24").json()
    assert len(dash["recent_logs"]) == 1
    sq_card = next(c for c in dash["today_cards"] if c["name"] == "Squat")
    assert sq_card["best_value"] == 100.0
    assert sq_card["pct_to_goal"] == 50.0

    # Moving a different day's log onto 2026-12-24 via PATCH merges it too
    other = client.post(
        f"/api/blocks/{block_id}/logs",
        json={
            "block_exercise_id": sq,
            "log_date": "2026-12-25",
            "sets": [{"weight": 60.0, "reps": 5, "rpe": 6}],
            "notes": "Backoff",
        },
    ).json()
    moved = client.patch(f"/api/logs/{other['id']}", json={"log_date": "2026-12-24"}).json()
    assert moved["merged"] is True
    assert moved["id"] == first["id"]
    assert len(moved["sets"]) == 3
    assert moved["total_volume"] == 800.0
    assert moved["notes"] == "Working set · Heavy single · Backoff"

    charts = client.get(f"/api/blocks/{block_id}/charts?ref_date=2026-12-24").json()
    sq_pts = next(e for e in charts["exercises"] if e["name"] == "Squat")["actual_points"]
    assert len(sq_pts) == 1
    assert sq_pts[0]["set_count"] == 3
