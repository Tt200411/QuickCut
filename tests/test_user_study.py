"""仅使用 synthetic 单元测试数据；不得作为真实参与者或实验效果证据。"""
import csv
import io
import json

import pytest

from quickcut.user_study import analyze, main


B_HEADER = ("participant_id,editing_experience,task_id,query_id,blind_condition,presentation_order,"
            "seconds_to_ready,displayed_shots,retained_shots,replaced_shots,retrimmed_shots,"
            "relevance_1_to_5,coherence_1_to_5,confidence_1_to_5,notes")


def pair(participant="synthetic-p1", task="synthetic-t1", sequence="XY", delta=-20):
    base = {"participant_id": participant, "task_id": task, "task_category": "action",
            "query_id": "synthetic-q1", "seconds_to_ready": "100", "displayed_shots": "5",
            "retained_shots": "3", "replaced_shots": "1", "retrimmed_shots": "1",
            "confidence_1_to_5": "3", "relevance_1_to_5": "4", "coherence_1_to_5": "2",
            "adjustment_seconds": "20", "data_origin": "synthetic"}
    return [{**base, "blind_condition": code, "presentation_order": str(sequence.index(code) + 1),
             "seconds_to_ready": str(100 + delta if code == "X" else 100)} for code in "XY"]


def test_legacy_nulls_are_not_confidence_substitutes():
    rows = pair()
    for row in rows:
        for key in ("relevance_1_to_5", "coherence_1_to_5", "adjustment_seconds", "query_id"):
            del row[key]
    report = analyze(rows, optimized_code="X")
    assert report["paired_results"][0]["confidence_delta"] == 0
    for key in ("relevance_1_to_5", "coherence_1_to_5", "adjustment_seconds"):
        assert report["conditions"]["X"]["mean_" + key] is None
        assert report["paired_delta_optimized_minus_baseline"][key] == {
            "mean": None, "median": None, "n": 0, "missing": 1}
        assert report["observations"][0][key] is None
    assert report["participant_requirement"]["participants"][0]["verified"] is None
    assert report["data_origin_counts"] == {"synthetic": 2}


def test_exact_attachment_b_header_without_category_or_decision_notes():
    stream = io.StringIO()
    writer = csv.DictWriter(stream, fieldnames=B_HEADER.split(","), extrasaction="ignore")
    writer.writeheader()
    for row in pair():
        writer.writerow({**row, "notes": "synthetic review note", "editing_experience": "self-reported"})
    report = analyze(list(csv.DictReader(io.StringIO(stream.getvalue()))), optimized_code="X")
    assert report["paired_results"][0]["baseline_decision_notes"] == "synthetic review note"
    assert report["paired_results"][0]["task_category"] is None
    assert "unknown" in report["by_task_category"]
    assert report["conditions"]["X"]["mean_relevance_1_to_5"] == 4
    assert report["conditions"]["X"]["mean_coherence_1_to_5"] == 2
    assert not report["participant_requirement"]["all_experience_verified"]


def test_primary_summaries_weight_participants_not_tasks():
    rows = pair(task="t1", delta=-60) + pair(task="t2", sequence="YX", delta=-60)
    rows += pair(participant="synthetic-p2", delta=20)
    report = analyze(rows, optimized_code="X")
    assert report["paired_delta_optimized_minus_baseline"]["seconds_to_ready"]["mean"] == -20
    assert report["paired_delta_optimized_minus_baseline"]["seconds_to_ready"]["n"] == 2
    assert report["conditions"]["X"]["mean_seconds_to_ready"] == 80
    assert report["by_task_category"]["action"]["X"]["mean_seconds_to_ready"] == 80
    assert len(report["paired_results"]) == 3
    assert len(report["participant_paired_results"]) == 2


def test_primary_retention_averages_tasks_within_people_not_shot_totals():
    rows = pair(task="t1") + pair(task="t2", sequence="YX") + pair(participant="synthetic-p2")
    rows[0].update(displayed_shots="100", retained_shots="100", replaced_shots="0")
    rows[2].update(retained_shots="1", retrimmed_shots="0")
    rows[4].update(retained_shots="2")
    report = analyze(rows, optimized_code="X")
    assert report["conditions"]["X"]["retention_rate"] == pytest.approx(0.5)


def test_missing_rating_pair_never_uses_an_unpaired_rating():
    rows = pair(task="t1") + pair(task="t2", sequence="YX")
    rows[0]["relevance_1_to_5"] = "5"
    rows[1]["relevance_1_to_5"] = ""
    rows[2]["relevance_1_to_5"] = "2"
    rows[3]["relevance_1_to_5"] = "4"
    report = analyze(rows, optimized_code="X")
    assert report["paired_results"][0]["relevance_1_to_5_delta"] is None
    assert report["participant_paired_results"][0]["available_pairs"]["relevance_1_to_5"] == 1
    assert report["paired_delta_optimized_minus_baseline"]["relevance_1_to_5"]["mean"] == -2


def test_all_pairs_xy_warn_even_with_locally_valid_order():
    report = analyze(pair() + pair("synthetic-p2") + pair("synthetic-p3"), optimized_code="X")
    assert report["order_counts"]["overall"] == {"XY": 3, "YX": 0, "paired_tasks": 3,
                                                   "approximately_balanced": False}
    assert any("counterbalance: overall" in warning for warning in report["warnings"])
    assert report["participant_requirement"]["count_in_range"]


def test_global_balance_cannot_hide_per_person_imbalance():
    report = analyze(pair(task="t1") + pair(task="t2")
                     + pair("synthetic-p2", "t1", "YX") + pair("synthetic-p2", "t2", "YX"),
                     optimized_code="X")
    assert report["order_counts"]["overall"]["approximately_balanced"]
    assert any("participant synthetic-p1" in warning for warning in report["warnings"])
    assert report["order_counts"]["by_task"]["t1"]["approximately_balanced"]


@pytest.mark.parametrize("count,expected", [(1, False), (2, False), (3, True), (4, True), (5, True), (6, False)])
def test_actual_unique_participant_count_and_verified_experience(count, expected):
    rows = []
    for index in range(count):
        for row in pair(f"synthetic-p{index}"):
            row.update(editing_experience="synthetic experienced-editor profile",
                       editing_experience_verified="true", experience_verification_evidence="synthetic screening fixture")
            rows.append(row)
    report = analyze(rows, optimized_code="X")
    requirement = report["participant_requirement"]
    assert requirement["actual"] == count
    assert requirement["count_in_range"] is expected
    assert requirement["experience_verified_count"] == count
    assert requirement["all_experience_verified"]
    assert report["data_origin_counts"] == {"synthetic": count * 2}


@pytest.mark.parametrize("updates,match", [
    ({"editing_experience_verified": "true"}, "requires description and evidence"),
    ({"editing_experience_verified": "yes"}, "true/false"),
    ({"task_category": "guessed"}, "task_category"),
    ({"blind_condition": "A"}, "blind_condition"),
    ({"participant_id": ""}, "participant_id"),
    ({"presentation_order": "1.0"}, "presentation_order"),
    ({"retained_shots": "5", "replaced_shots": "1"}, "mutually exclusive"),
    ({"retrimmed_shots": "4"}, "subset"),
    ({"displayed_shots": "0"}, "displayed_shots"),
    ({"replaced_shots": "6"}, "mutually exclusive"),
    ({"notes": "one", "decision_notes": "two"}, "conflict"),
    ({"data_origin": "plan"}, "data_origin"),
])
def test_validation(updates, match):
    rows = pair()
    rows[0].update(updates)
    with pytest.raises(ValueError, match=match):
        analyze(rows, optimized_code="X")


@pytest.mark.parametrize("field", ["seconds_to_ready", "displayed_shots", "retained_shots", "replaced_shots",
                                    "retrimmed_shots", "relevance_1_to_5", "coherence_1_to_5",
                                    "confidence_1_to_5", "adjustment_seconds"])
@pytest.mark.parametrize("value", ["nan", "Infinity", "-Infinity", "-1", "1e10000", "no-number"])
def test_rejects_nonfinite_negative_and_nonnumeric(field, value):
    rows = pair()
    rows[0][field] = value
    with pytest.raises(ValueError):
        analyze(rows, optimized_code="X")


@pytest.mark.parametrize("field", ["displayed_shots", "retained_shots", "replaced_shots", "retrimmed_shots",
                                    "relevance_1_to_5", "coherence_1_to_5", "confidence_1_to_5"])
@pytest.mark.parametrize("value", ["1.5", "1.000000000000000000001"])
def test_strict_integrality_without_float_rounding(field, value):
    rows = pair()
    rows[0][field] = value
    with pytest.raises(ValueError, match="whole number"):
        analyze(rows, optimized_code="X")


@pytest.mark.parametrize("field", ["relevance_1_to_5", "coherence_1_to_5", "confidence_1_to_5"])
@pytest.mark.parametrize("value", ["0", "6"])
def test_rating_bounds(field, value):
    rows = pair()
    rows[0][field] = value
    with pytest.raises(ValueError, match="from 1 to 5"):
        analyze(rows, optimized_code="X")


def test_duplicate_unpaired_and_pair_metadata_mismatches():
    rows = pair()
    with pytest.raises(ValueError, match="duplicate condition"):
        analyze(rows + [rows[0]], optimized_code="X")
    with pytest.raises(ValueError, match="both blind conditions"):
        analyze(rows[:1], optimized_code="X")
    for field, value, match in [("presentation_order", "1", "distinct X/Y order"),
                                ("query_id", "other", "Query ID"),
                                ("task_category", "scene", "Task category")]:
        changed = [dict(row) for row in rows]
        changed[1][field] = value
        with pytest.raises(ValueError, match=match):
            analyze(changed, optimized_code="X")


def test_conflicting_verification_is_rejected_and_false_is_not_unknown():
    rows = pair()
    rows[0].update(editing_experience="synthetic", editing_experience_verified="true",
                   experience_verification_evidence="synthetic evidence")
    rows[1]["editing_experience_verified"] = "false"
    with pytest.raises(ValueError, match="Conflicting experience"):
        analyze(rows, optimized_code="X")
    rows[0]["editing_experience_verified"] = "false"
    report = analyze(rows, optimized_code="X")
    assert report["participant_requirement"]["participants"][0]["verified"] is False


def test_reverse_mapping_reverses_deltas():
    rows = pair()
    rows[0].update(relevance_1_to_5="5", coherence_1_to_5="4", adjustment_seconds="10")
    a, b = (analyze(rows, optimized_code=code) for code in "XY")
    for metric in a["paired_delta_optimized_minus_baseline"]:
        assert a["paired_delta_optimized_minus_baseline"][metric]["mean"] == -b["paired_delta_optimized_minus_baseline"][metric]["mean"]


def test_empty_is_blocked_with_null_results():
    report = analyze([], optimized_code="X")
    assert report["status"] == "blocked"
    assert report["participants"] == report["paired_tasks"] == 0
    assert report["participant_paired_results"] == report["observations"] == []
    assert report["conditions"]["X"]["retention_rate"] is None
    assert not report["participant_requirement"]["all_experience_verified"]
    json.dumps(report, allow_nan=False)


def test_cli_attachment_header_bom_empty_and_input_unchanged(tmp_path, capsys):
    source, output = tmp_path / "attachment.csv", tmp_path / "summary.json"
    source.write_text("\ufeff" + B_HEADER + "\n", encoding="utf-8")
    original = source.read_bytes()
    assert main(["--input", str(source), "--optimized-code", "X", "--output", str(output)]) == 2
    assert source.read_bytes() == original
    assert json.loads(output.read_text())["status"] == "blocked"
    assert json.loads(capsys.readouterr().out)["status"] == "blocked"


def test_cli_rejects_duplicate_header_and_protects_input(tmp_path):
    source, output = tmp_path / "input.csv", tmp_path / "summary.json"
    source.write_text(B_HEADER + ",notes\n")
    assert main(["--input", str(source), "--optimized-code", "X", "--output", str(output)]) == 1
    assert not output.exists()
    with pytest.raises(SystemExit):
        main(["--input", str(source), "--optimized-code", "X", "--output", str(source)])
