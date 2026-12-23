"""Unit tests for PairLift progression math and target evaluation."""

from backend.plans import (
    actual_tested_one_rm,
    clamped_day_index,
    compute_bodyweight_day_target,
    compute_exercise_day_target,
    compute_normalized_progress,
    compute_sets_summary,
    count_valid_sets,
    epley_1rm,
    evaluate_bodyweight_against_target,
    evaluate_lift_against_target,
    mround,
    pick_top_set,
    suggested_working_weight,
)


def test_mround_half_up_matches_excel():
    # Excel MROUND rounds half away from zero rather than Python banker's rounding
    assert mround(22.5, 2.5) == 22.5
    assert mround(3.75, 2.5) == 5.0
    assert mround(6.25, 2.5) == 7.5
    assert mround(68.35, 0.1) == 68.4
    assert mround(68.25, 0.1) == 68.3


def test_linear_matches_norman_and_romy_spreadsheets():
    # Norman Bench: 50 -> 100 over 98 days, 2.5 kg increments
    assert compute_exercise_day_target("linear", 1, 98, 50.0, 100.0, 2.5)["target"] == 50.0
    assert compute_exercise_day_target("linear", 14, 98, 50.0, 100.0, 2.5)["target"] == 57.5
    assert compute_exercise_day_target("linear", 18, 98, 50.0, 100.0, 2.5)["target"] == 60.0
    assert compute_exercise_day_target("linear", 98, 98, 50.0, 100.0, 2.5)["target"] == 100.0

    # Romy Bench: 30 -> 60 over 98 days, 2.5 kg increments
    assert compute_exercise_day_target("linear", 1, 98, 30.0, 60.0, 2.5)["target"] == 30.0
    assert compute_exercise_day_target("linear", 6, 98, 30.0, 60.0, 2.5)["target"] == 32.5
    assert compute_exercise_day_target("linear", 14, 98, 30.0, 60.0, 2.5)["target"] == 35.0
    assert compute_exercise_day_target("linear", 98, 98, 30.0, 60.0, 2.5)["target"] == 60.0

    # Bodyweight: 68.4 -> 66.0 over 98 days, 0.1 kg increments
    assert compute_bodyweight_day_target(1, 98, 68.4, 66.0) == 68.4
    assert compute_bodyweight_day_target(4, 98, 68.4, 66.0) == 68.3
    assert compute_bodyweight_day_target(98, 98, 68.4, 66.0) == 66.0


def test_531_waves_and_cycle_progression():
    cfg = {"training_max": 100.0, "cycle_increment": 5.0}
    w1 = compute_exercise_day_target("531", 1, 98, 80.0, 120.0, 2.5, cfg)
    assert w1["target"] == 85.0
    assert "65×5 · 75×5 · 85×5+" == w1["prescription"]
    assert "Cycle 1 · 5s Week" == w1["phase"]

    w2 = compute_exercise_day_target("531", 8, 98, 80.0, 120.0, 2.5, cfg)
    assert w2["target"] == 90.0
    assert "Cycle 1 · 3s Week" == w2["phase"]

    w3 = compute_exercise_day_target("531", 15, 98, 80.0, 120.0, 2.5, cfg)
    assert w3["target"] == 95.0
    assert "Cycle 1 · 5/3/1 Week" == w3["phase"]

    w4 = compute_exercise_day_target("531", 22, 98, 80.0, 120.0, 2.5, cfg)
    assert w4["target"] == 60.0
    assert "Deload" in w4["phase"]

    # Cycle 2 Week 1 (day 29): TM increases from 100 -> 105; 85% = 89.25 -> 90.0
    c2_w1 = compute_exercise_day_target("531", 29, 98, 80.0, 120.0, 2.5, cfg)
    assert c2_w1["secondary_target"] == 105.0
    assert c2_w1["target"] == 90.0


def test_1rm_everyday_gzclp_and_custom():
    bulg = compute_exercise_day_target(
        "1rm_everyday",
        1,
        98,
        100.0,
        120.0,
        2.5,
        {"daily_min_start": 85.0, "daily_min_goal": 105.0},
    )
    assert bulg["target"] == 85.0
    assert bulg["secondary_target"] == 105.0 or bulg["secondary_target"] == 100.0
    assert bulg["secondary_target"] == 100.0

    bulg_end = compute_exercise_day_target(
        "1rm_everyday",
        98,
        98,
        100.0,
        120.0,
        2.5,
        {"daily_min_start": 85.0, "daily_min_goal": 105.0},
    )
    assert bulg_end["target"] == 105.0
    assert bulg_end["secondary_target"] == 120.0

    gz = compute_exercise_day_target(
        "gzclp", 15, 98, 60.0, 90.0, 2.5, {"weekly_increment": 2.5, "rep_scheme": "5×3+"}
    )
    assert gz["target"] == 65.0
    assert gz["prescription"] == "5×3+ @ 65 kg"

    cust = compute_exercise_day_target(
        "custom", 8, 98, 50.0, 80.0, 2.5, {"weekly_targets": [50, 55, 60]}
    )
    assert cust["target"] == 55.0


def test_epley_sets_summary_and_evaluations():
    assert epley_1rm(100.0, 1) == 100.0
    assert epley_1rm(60.0, 5) == 70.0  # 60 * (1 + 5/30) = 70.0

    top_w, est, vol = compute_sets_summary(
        [{"weight": 50, "reps": 5}, {"weight": 60, "reps": 6}]
    )
    assert top_w == 60.0
    assert est == 72.0  # 60 * 1.2 = 72.0
    assert vol == 610.0

    ev_beat = evaluate_lift_against_target(62.5, None, None, {"target": 60.0}, "working_weight")
    assert ev_beat["status"] == "beat"
    assert ev_beat["delta"] == 2.5
    assert ev_beat["hit"] is True

    ev_miss = evaluate_lift_against_target(57.5, None, None, {"target": 60.0}, "working_weight")
    assert ev_miss["status"] == "missed"
    assert ev_miss["delta"] == -2.5
    assert ev_miss["hit"] is False

    ev_1rm = evaluate_lift_against_target(80.0, 105.0, 95.0, {"target": 100.0}, "one_rm")
    assert ev_1rm["status"] == "beat"
    assert ev_1rm["actual_value"] == 105.0

    assert compute_normalized_progress(75.0, 50.0, 100.0) == 50.0
    assert clamped_day_index("2026-11-01", "2026-11-14", 98) == 14

    bw_cut_ok = evaluate_bodyweight_against_target(67.2, 67.0, 68.4, 66.0)
    assert bw_cut_ok["on_track"] is True
    bw_cut_bad = evaluate_bodyweight_against_target(68.0, 67.0, 68.4, 66.0)
    assert bw_cut_bad["on_track"] is False


def test_working_weight_target_does_not_fallback_to_1rm():
    from backend.plans import evaluate_lift_against_target

    t_info = {"target": 35.0, "secondary_target": None, "prescription": "Target 35 kg", "phase": "Week 2"}
    ev = evaluate_lift_against_target(
        actual_working=None,
        actual_1rm=85.0,
        est_1rm=None,
        target_info=t_info,
        target_metric="working_weight",
    )
    assert ev["actual_value"] is None
    assert ev["delta"] is None
    assert ev["hit"] is None
    assert ev["status"] == "1rm_only"

    ev_1rm = evaluate_lift_against_target(
        actual_working=50.0,
        actual_1rm=None,
        est_1rm=None,
        target_info={"target": 80.0},
        target_metric="one_rm",
    )
    assert ev_1rm["actual_value"] is None
    assert ev_1rm["hit"] is None
    assert ev_1rm["status"] == "unlogged"


def test_epley_rpe_adjusted_cases():
    # blank RPE keeps legacy behaviour
    assert epley_1rm(100.0, 1) == 100.0
    assert epley_1rm(60.0, 5) == 70.0
    assert epley_1rm(60.0, 5, None) == 70.0
    # RPE 10 -> 0 RIR (identical to blank)
    assert epley_1rm(100.0, 1, 10) == 100.0
    assert epley_1rm(60.0, 5, 10) == 70.0
    assert epley_1rm(65.0, 10, 10) == 86.5
    # RPE 9.5 -> 0.5 RIR; 90 * (1 + 2.5/30) = 97.5
    assert epley_1rm(90.0, 2, 9.5) == 97.5
    # RPE 9 / 8 / 7 / 6 -> 1 / 2 / 3 / 4 RIR
    assert epley_1rm(90.0, 2, 9) == 99.0
    assert epley_1rm(65.0, 10, 9) == 89.0
    assert epley_1rm(120.0, 3, 8) == 140.0
    assert epley_1rm(100.0, 1, 8) == 110.0
    assert epley_1rm(100.0, 5, 7) == 126.5  # 100 * (1 + 8/30) = 126.67
    assert epley_1rm(100.0, 5, 6) == 130.0
    # warm-up cap: RIR never exceeds 4, so RPE < 6 behaves like RPE 6
    assert epley_1rm(100.0, 5, 4) == 130.0
    assert epley_1rm(100.0, 5, 1) == 130.0
    # invalid / out-of-range RPE is ignored
    assert epley_1rm(60.0, 5, 0) == 70.0
    assert epley_1rm(60.0, 5, 11) == 70.0
    assert epley_1rm(60.0, 5, float("nan")) == 70.0
    # numeric strings (as typed into the RPE input) work
    assert epley_1rm(90.0, 2, "10") == 96.0
    assert epley_1rm(90.0, 2, "") == 96.0
    # invalid weight/reps
    assert epley_1rm(0, 5, 8) == 0.0
    assert epley_1rm(100.0, 0, 8) == 0.0
    assert epley_1rm(-5, 5) == 0.0
    assert epley_1rm(float("inf"), 5) == 0.0


def test_sets_summary_uses_rpe_and_keeps_tuple_shape():
    sets = [
        {"weight": 50, "reps": 6, "rpe": 4},
        {"weight": 70, "reps": 5, "rpe": 6},
        {"weight": 80, "reps": 3, "rpe": 8},
        {"weight": 90, "reps": 2, "rpe": 9},
    ]
    top_w, est, vol = compute_sets_summary(sets)
    assert top_w == 90.0
    assert est == 99.0  # max(50*1.333=66.5, 70*1.3=91, 80*1.167=93.5, 90*1.1=99)
    assert vol == 50 * 6 + 70 * 5 + 80 * 3 + 90 * 2
    assert compute_sets_summary([{"weight": 90, "reps": 2, "rpe": 10}])[1] == 96.0
    assert compute_sets_summary([{"weight": 90, "reps": 1, "rpe": 10}])[1] == 90.0
    assert compute_sets_summary([{"weight": 65, "reps": 10, "rpe": 10}])[1] == 86.5
    # blank RPE sets are unchanged
    assert compute_sets_summary([{"weight": 90, "reps": 2}])[1] == 96.0
    assert compute_sets_summary([]) == (None, None, 0.0)


def test_suggested_working_weight_and_day_target_suggestions():
    assert suggested_working_weight(100.0, 5, 2.5) == 85.0
    assert suggested_working_weight(100.0, 3, 2.5) == 90.0
    assert suggested_working_weight(120.0, 5, 2.5) == 102.5
    assert suggested_working_weight(120.0, 3, 2.5) == 110.0
    assert suggested_working_weight(70.0, 5, 2.5) == 60.0
    assert suggested_working_weight(70.0, 3, 2.5) == 62.5
    assert suggested_working_weight(101.0, 1, 2.5) == 100.0
    assert suggested_working_weight(0.0, 5) is None
    assert suggested_working_weight(100.0, 0) is None
    assert suggested_working_weight(float("nan"), 5) is None

    day_t = compute_exercise_day_target("linear", 1, 98, 100.0, 140.0, 2.5)
    assert day_t["target"] == 100.0
    assert day_t["suggested_5rep"] == 85.0
    assert day_t["suggested_3rep"] == 90.0


def test_pick_top_set_and_count_valid_sets():
    sets = [
        {"weight": 0, "reps": 5},
        {"weight": 70, "reps": 5, "rpe": 7},
        {"weight": 90, "reps": 2, "rpe": 8},
        {"weight": 90, "reps": 2, "rpe": 9},
        {"weight": 85, "reps": 0, "rpe": 8},
    ]
    assert count_valid_sets(sets) == 3
    assert pick_top_set(sets) == {"weight": 90.0, "reps": 2, "rpe": 9.0}
    assert pick_top_set([{"weight": 80, "reps": 5}, {"weight": 80, "reps": 6}]) == {
        "weight": 80.0,
        "reps": 6,
        "rpe": None,
    }
    assert count_valid_sets([]) == 0
    assert pick_top_set([]) is None


def test_actual_tested_one_rm():
    # Multi-rep sets alone do not count as a tested 1RM
    assert actual_tested_one_rm({"one_rm": None, "sets": [{"weight": 90, "reps": 3, "rpe": 9}]}) is None
    # Single-rep set counts as exact lifted weight with NO RPE boost (140x1 beats 130x1@RPE8)
    assert (
        actual_tested_one_rm(
            {
                "one_rm": None,
                "estimated_1rm": 143.0,
                "sets": [
                    {"weight": 120, "reps": 3, "rpe": 8},
                    {"weight": 130, "reps": 1, "rpe": 8},
                    {"weight": 140, "reps": 1},
                ],
            }
        )
        == 140.0
    )
    # Explicit one_rm works when no single is in sets
    assert actual_tested_one_rm({"one_rm": 110.0, "sets": [{"weight": 102.5, "reps": 3, "rpe": 8}]}) == 110.0
    # Takes max when both explicit one_rm and a 1-rep set exist
    assert actual_tested_one_rm({"one_rm": 105.0, "sets": [{"weight": 112.5, "reps": 1}]}) == 112.5
    assert actual_tested_one_rm({"one_rm": 115.0, "sets": [{"weight": 112.5, "reps": 1}]}) == 115.0
    # Blank/empty
    assert actual_tested_one_rm({"one_rm": None, "sets": []}) is None
    assert actual_tested_one_rm(None) is None
