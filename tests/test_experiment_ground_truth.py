from __future__ import annotations

import copy
import json

import pytest

from quickcut.experiment_ground_truth import (
    audit, canonical_hash, freeze, main, validate_frozen, validate_inputs,
)
from quickcut.retrieval_eval import evaluate, main as evaluation_main, validate_dataset


def strict_inputs():
    """仅供边界测试的合成声明，不能用于正式实验。"""
    manifest = {
        "kind": "AssetManifest", "fixtures_only": False, "schema_version": "0.1.0",
        "document_id": "test-manifest", "revision": 1, "project_id": "test",
        "assets": [{"asset_id": "asset", "duration_us": 114000, "origin": "external",
                    "content_hash": "sha256:" + "1" * 64}],
        "segments": [{"segment_id": f"s{i}", "asset_id": "asset",
                      "source_range_us": {"begin": i * 1000, "end": (i + 1) * 1000},
                      "quality": {"usable": True}, "keyframes": [{"uri": f"{i}-{j}.jpg"} for j in range(5)]}
                     for i in range(114)],
    }
    queries = {"experiment_id": "QC-MF-001", "version": "test-v1",
               "manifest_sha256": canonical_hash(manifest),
               "candidate_segment_ids": [s["segment_id"] for s in manifest["segments"]],
               "queries": [{"query_id": f"q{i}", "semantic_text": f"测试查询{i}", "split": "test",
                            "category": "scene" if i < 20 else "action"} for i in range(40)]}
    binding = {"manifest_sha256": canonical_hash(manifest), "queries_sha256": canonical_hash(queries),
               "query_version": queries["version"]}
    annotations, declarations = [], []
    for person in ("A-test", "B-test"):
        metadata = {"annotator_id": person, "source_id": f"source-{person}", "collection_id": f"collection-{person}",
                    "human_verified": True, "independent_blind_annotation": True, "assisted": False,
                    "saw_other_labels": False, "saw_retrieval_results": False,
                    "annotation_mode": "independent_human", "annotation_status": "complete"}
        annotation = {"binding": copy.deepcopy(binding), "metadata": metadata,
                      "records": [{**q, "query_version": "test-v1", "status": "supported",
                                   "labels": {sid: sid == "s0" for sid in queries["candidate_segment_ids"]}}
                                  for q in queries["queries"]]}
        annotations.append(annotation)
        declarations.append({**metadata, "binding": copy.deepcopy(binding), "signed_by": person,
                             "signed_at": "2026-12-12T00:00:00Z", "source_sha256": canonical_hash(annotation)})
    adjudication = {"binding": copy.deepcopy(binding),
                    "annotation_sha256": [canonical_hash(a) for a in annotations],
                    "declaration_sha256": [canonical_hash(d) for d in declarations],
                    "records": [{**r, "human_confirmed": True, "decision_source": "human",
                                 "adjudicator_id": "C-test", "reason": "测试人工确认记录",
                                 "decided_at": "2026-12-12T00:00:00Z",
                                 **({"temporal_ground_truth": [{"asset_id": "asset", "start_us": 0, "end_us": 1000}]}
                                    if r["category"] == "action" else {})}
                                for r in copy.deepcopy(annotations[0]["records"])]}
    return {"manifest": manifest, "queries": queries, "annotations": annotations,
            "declarations": declarations, "adjudication": adjudication}


def rebind(inputs):
    binding = {"manifest_sha256": canonical_hash(inputs["manifest"]),
               "queries_sha256": canonical_hash(inputs["queries"]),
               "query_version": inputs["queries"]["version"]}
    for annotation, declaration in zip(inputs["annotations"], inputs["declarations"]):
        annotation["binding"] = copy.deepcopy(binding)
        declaration["binding"] = copy.deepcopy(binding)
        declaration["source_sha256"] = canonical_hash(annotation)
    inputs["adjudication"]["binding"] = copy.deepcopy(binding)
    inputs["adjudication"]["annotation_sha256"] = [canonical_hash(a) for a in inputs["annotations"]]
    inputs["adjudication"]["declaration_sha256"] = [canonical_hash(d) for d in inputs["declarations"]]


def local_freeze_inputs(tmp_path, monkeypatch):
    """仅在 tmp 中验证冻结机制；模型加载桩不提供真实实验有效性。"""
    import hashlib
    from quickcut.experiment_ground_truth import LATENCY_SCOPE, RUN_ORDER
    inputs = strict_inputs()
    manifest = inputs["manifest"]
    source = tmp_path / "synthetic-source.bin"
    source.write_bytes(b"synthetic unit test source; not real experiment media")
    checkpoint = tmp_path / "synthetic-checkpoint.bin"
    checkpoint.write_bytes(b"synthetic unit test checkpoint; never a real model")
    manifest["assets"][0].update(uri=source.name, duration_us=342_000_000,
                                content_hash="sha256:" + hashlib.sha256(source.read_bytes()).hexdigest())
    for i, segment in enumerate(manifest["segments"]):
        segment["source_range_us"] = {"begin": i * 3_000_000, "end": (i + 1) * 3_000_000}
        for j, frame in enumerate(segment["keyframes"]):
            frame["source_time_us"] = i * 3_000_000 + j * 500_000
            (tmp_path / frame["uri"]).write_bytes(b"P6\n1 1\n255\n" + bytes([i, j, 100]))
    inputs["queries"].update(manifest_sha256=canonical_hash(manifest), query_language="zh")
    rebind(inputs)
    protocol = {"status": "preregistered", "experiment_id": "QC-MF-001", "encoder": "openclip",
                "baseline_frame_count": 1, "multi_frame_count": 5, "aggregation": "max", "window_us": 3_000_000,
                "candidate_policy": "all_114_manifest_candidates", "allowed_origins": ["external", "user"],
                "repeats": 1, "query_language": "zh", "top_k": 5, "latency_scope": LATENCY_SCOPE,
                "run_order": RUN_ORDER, "repeat_summary": "all_query_repeat_trials",
                "terminal_window_exceptions": [], "model_root": str(tmp_path),
                "model": {"name": "synthetic-test", "pretrained": str(checkpoint),
                          "checkpoint_sha256": "sha256:" + hashlib.sha256(checkpoint.read_bytes()).hexdigest(),
                          "text_model": None, "revision": None, "tokenizer_id": "openclip:synthetic-test",
                          "tokenizer_class": "synthetic.TestTokenizer"}}
    monkeypatch.setattr("quickcut.experiment_ground_truth.load_formal_encoder",
                        lambda protocol: (None, {"synthetic_unit_test_only": True}))
    return inputs, protocol


def test_complete_agreement_covers_4560_pairs():
    inputs = strict_inputs()
    dataset = validate_inputs(**inputs)
    assert dataset["human_verified"] is True
    stats = dataset["agreement"]["by_category"]
    assert stats["overall"]["candidate_query_pairs"] == 114 * 40
    assert stats["scene"]["candidate_query_pairs"] == stats["action"]["candidate_query_pairs"] == 114 * 20
    assert stats["overall"]["binary_agreement"] == stats["overall"]["cohen_kappa"] == 1
    assert len(dataset["agreement"]["per_query"]) == 40
    assert len(validate_dataset(dataset, inputs["manifest"])) == 40


def test_disagreement_is_not_automatically_unioned():
    inputs = strict_inputs()
    b = inputs["annotations"][1]["records"][0]
    b["labels"]["s0"], b["labels"]["s1"] = False, True
    rebind(inputs)
    dataset = validate_inputs(**inputs)
    assert dataset["queries"][0]["relevant_segment_ids"] == ["s0"]
    stats = dataset["agreement"]
    assert stats["per_query"]["q0"]["jaccard"] == 0
    assert stats["per_query"]["q0"]["exact_match"] is False
    assert stats["by_category"]["overall"]["binary_agreement"] == pytest.approx(4558 / 4560)
    p = 1 / 114
    expected = p * p + (1 - p) ** 2
    assert stats["by_category"]["overall"]["cohen_kappa"] == pytest.approx((4558 / 4560 - expected) / (1 - expected))
    inputs["adjudication"]["records"] = []
    assert audit(**inputs)["status"] == "blocked"


def test_explicit_unsupported_and_degenerate_kappa():
    inputs = strict_inputs()
    for document in [*inputs["annotations"], inputs["adjudication"]]:
        for row in document["records"]:
            row["labels"] = dict.fromkeys(row["labels"], False)
            row["status"] = "unsupported"
            if row["category"] == "action":
                row["temporal_ground_truth"] = []
    rebind(inputs)
    dataset = validate_inputs(**inputs)
    stats = dataset["agreement"]["by_category"]["overall"]
    assert stats["cohen_kappa"] is None
    assert stats["binary_agreement"] == stats["mean_jaccard"] == 1
    assert all(q["relevant_segment_ids"] == [] for q in validate_dataset(dataset, inputs["manifest"]))


@pytest.mark.parametrize("mutation", [
    "unknown_segment", "missing_label", "nonboolean_label", "duplicate_query", "duplicate_candidate",
    "missing_adjudication", "missing_reason", "automatic_adjudication", "missing_human",
    "assisted_B", "false_independence", "same_person", "same_source", "same_collection", "source_hash",
    "query_drift", "query_version", "manifest_drift", "unbalanced", "nan", "wrong_asset", "empty_gt",
    "missing_gt", "negative_interval", "reversed_interval", "out_of_bounds", "float_interval", "duplicate_interval",
    "pending_status", "unannotated", "adjudication_hash", "declaration_hash", "unknown_query", "segment_duplicate",
])
def test_strict_boundary_blocks_without_freeze(tmp_path, mutation):
    inputs = strict_inputs()
    ann = inputs["annotations"][0]
    row = ann["records"][0]
    decision = inputs["adjudication"]["records"][20]
    interval = decision["temporal_ground_truth"][0]
    needs_rebind = True
    if mutation == "unknown_segment":
        row["labels"]["unknown"] = True
    elif mutation == "missing_label":
        row["labels"].pop("s5")
    elif mutation == "nonboolean_label":
        row["labels"]["s5"] = 0
    elif mutation == "duplicate_query":
        ann["records"].append(copy.deepcopy(row))
    elif mutation == "duplicate_candidate":
        inputs["queries"]["candidate_segment_ids"].append("s0")
    elif mutation == "missing_adjudication":
        inputs["adjudication"]["records"].pop()
    elif mutation == "missing_reason":
        decision["reason"] = " "
    elif mutation == "automatic_adjudication":
        decision["decision_source"] = "automatic_union"
    elif mutation == "missing_human":
        decision["human_confirmed"] = False
    elif mutation in {"assisted_B", "false_independence", "pending_status"}:
        key, value = {"assisted_B": ("assisted", True), "false_independence": ("independent_blind_annotation", False),
                      "pending_status": ("annotation_status", "assisted_review_user_confirmed_pending_C_adjudication")}[mutation]
        ann["metadata"][key] = value
        inputs["declarations"][0][key] = value
    elif mutation in {"same_person", "same_source", "same_collection"}:
        key = {"same_person": "annotator_id", "same_source": "source_id", "same_collection": "collection_id"}[mutation]
        inputs["annotations"][1]["metadata"][key] = ann["metadata"][key]
        inputs["declarations"][1][key] = ann["metadata"][key]
    elif mutation == "source_hash":
        inputs["declarations"][0]["source_sha256"] = "0" * 64
        needs_rebind = False
    elif mutation == "query_drift":
        row["semantic_text"] += "漂移"
    elif mutation == "query_version":
        row["query_version"] = "v2"
    elif mutation == "manifest_drift":
        inputs["manifest"]["revision"] += 1
    elif mutation == "unbalanced":
        inputs["queries"]["queries"][0]["category"] = "action"
    elif mutation == "nan":
        interval["end_us"] = float("nan")
        needs_rebind = False
    elif mutation == "wrong_asset":
        interval["asset_id"] = "wrong"
    elif mutation == "empty_gt":
        decision["temporal_ground_truth"] = []
    elif mutation == "missing_gt":
        decision.pop("temporal_ground_truth")
    elif mutation == "negative_interval":
        interval["start_us"] = -1
    elif mutation == "reversed_interval":
        interval["start_us"] = interval["end_us"]
    elif mutation == "out_of_bounds":
        interval["end_us"] = 114001
    elif mutation == "float_interval":
        interval["end_us"] = 1.5
    elif mutation == "duplicate_interval":
        decision["temporal_ground_truth"].append(copy.deepcopy(interval))
    elif mutation == "unannotated":
        row["status"] = "unannotated"
    elif mutation in {"adjudication_hash", "declaration_hash"}:
        key = "annotation_sha256" if mutation == "adjudication_hash" else "declaration_sha256"
        inputs["adjudication"][key][0] = "bad"
        needs_rebind = False
    elif mutation == "unknown_query":
        row["query_id"] = "unknown"
    elif mutation == "segment_duplicate":
        inputs["manifest"]["segments"].append(copy.deepcopy(inputs["manifest"]["segments"][0]))
    if needs_rebind:
        rebind(inputs)
    report = audit(**inputs)
    assert report["status"] == "blocked", mutation
    assert report["human_verified"] is False
    output = tmp_path / "frozen.json"
    with pytest.raises((ValueError, TypeError, KeyError)):
        freeze(**inputs, output=output)
    assert not output.exists()


def test_freeze_integrity_overwrite_and_code_drift(tmp_path, monkeypatch):
    inputs, protocol = local_freeze_inputs(tmp_path, monkeypatch)
    path = tmp_path / "frozen.json"
    bundle = freeze(**inputs, output=path, project_root=tmp_path, protocol=protocol)
    original = path.read_bytes()
    assert validate_frozen(bundle, inputs["manifest"], tmp_path)["human_verified"] is True
    with pytest.raises(FileExistsError):
        freeze(**inputs, output=path, project_root=tmp_path, protocol=protocol)
    assert path.read_bytes() == original
    tampered = copy.deepcopy(bundle)
    tampered["dataset"]["queries"][0]["semantic_text"] += "漂移"
    with pytest.raises(ValueError, match="hash"):
        validate_frozen(tampered, inputs["manifest"], tmp_path)
    tampered["bundle_sha256"] = canonical_hash({k: v for k, v in tampered.items() if k != "bundle_sha256"})
    with pytest.raises(ValueError, match="dataset drift"):
        validate_frozen(tampered, inputs["manifest"], tmp_path)
    monkeypatch.setattr("quickcut.experiment_ground_truth.code_hashes", lambda: {})
    with pytest.raises(ValueError, match="code hash drift"):
        validate_frozen(bundle, inputs["manifest"], tmp_path)


def test_formal_rejects_legacy_before_model_load(tmp_path):
    inputs = strict_inputs()
    dataset = validate_inputs(**inputs)
    with pytest.raises(ValueError, match="formal=True"):
        evaluate(inputs["manifest"], dataset, project_root=tmp_path)
    with pytest.raises(ValueError, match="strict ground-truth freeze"):
        evaluate(inputs["manifest"], dataset, project_root=tmp_path, formal=True)


def test_cli_audit_freeze_and_formal_gate(tmp_path, capsys, monkeypatch):
    inputs, protocol = local_freeze_inputs(tmp_path, monkeypatch)
    protocol_path = tmp_path / "protocol.json"
    protocol_path.write_text(json.dumps(protocol))
    args = ["--project-root", str(tmp_path), "--protocol", str(protocol_path)]
    for key, value in inputs.items():
        if key in {"annotations", "declarations"}:
            paths = []
            for i, item in enumerate(value):
                path = tmp_path / f"{key}-{i}.json"
                path.write_text(json.dumps(item), encoding="utf-8")
                paths.append(str(path))
            args += [f"--{key}", *paths]
        else:
            path = tmp_path / f"{key}.json"
            path.write_text(json.dumps(value), encoding="utf-8")
            args += [f"--{key}", str(path)]
    assert main(["audit", *args]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "ready_to_freeze"
    output = tmp_path / "frozen.json"
    assert main(["freeze", *args, "--output", str(output)]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "frozen"
    assert len(json.loads(output.read_text())["input_file_sha256"]) == 8
    assert main(["freeze", *args, "--output", str(output)]) == 2
    capsys.readouterr()
    legacy = tmp_path / "legacy.json"
    legacy.write_text(json.dumps(validate_inputs(**inputs)))
    result_path = tmp_path / "result.json"
    assert evaluation_main(["--manifest", str(tmp_path / "manifest.json"), "--queries", str(legacy),
                            "--project-root", str(tmp_path), "--output", str(result_path)]) == 1
    assert not result_path.exists()
    assert "strict ground-truth freeze" in capsys.readouterr().out


def test_duplicate_json_keys_are_blocked(tmp_path):
    from quickcut.experiment_ground_truth import _read_json
    path = tmp_path / "duplicate.json"
    path.write_text('{"labels":{"s0":true,"s0":false}}')
    with pytest.raises(ValueError, match="duplicate JSON key"):
        _read_json(str(path))


@pytest.mark.parametrize("target", ["source", "frame", "checkpoint"])
@pytest.mark.parametrize("change", ["missing", "lfs", "same_size_drift"])
def test_frozen_actual_files_reject_drift(tmp_path, monkeypatch, target, change):
    inputs, protocol = local_freeze_inputs(tmp_path, monkeypatch)
    bundle = freeze(**inputs, output=tmp_path / "test-freeze.json", project_root=tmp_path, protocol=protocol)
    paths = {"source": tmp_path / inputs["manifest"]["assets"][0]["uri"],
             "frame": tmp_path / inputs["manifest"]["segments"][0]["keyframes"][0]["uri"],
             "checkpoint": tmp_path / "synthetic-checkpoint.bin"}
    path = paths[target]
    if change == "missing":
        path.unlink()
    elif change == "lfs":
        path.write_bytes(b"version https://git-lfs.github.com/spec/v1\noid sha256:" + b"0" * 64)
    else:
        original = path.read_bytes()
        path.write_bytes(bytes([original[0] ^ 1]) + original[1:])
    with pytest.raises((ValueError, OSError)):
        validate_frozen(bundle, inputs["manifest"], tmp_path)
    with pytest.raises((ValueError, OSError)):
        evaluate(inputs["manifest"], bundle, project_root=tmp_path, formal=True)


@pytest.mark.parametrize("encoder", ["auto", "fallback", "mobileclip"])
def test_formal_forbids_non_openclip_before_any_load(tmp_path, monkeypatch, encoder):
    monkeypatch.setattr("quickcut.retrieval_eval._evaluate_arm", lambda *a, **kw: pytest.fail("不得启动检索"))
    with pytest.raises(ValueError, match="only allows openclip"):
        evaluate({}, {}, project_root=tmp_path, formal=True, encoder=encoder)


def test_formal_freeze_propagates_specific_strict_reload_failure(tmp_path, monkeypatch):
    from quickcut.experiment_ground_truth import load_formal_encoder
    from quickcut.encoder import OpenClipEncoder
    inputs, protocol = local_freeze_inputs(tmp_path, monkeypatch)
    model = protocol["model"]
    monkeypatch.setenv("QUICKCUT_CLIP_MODEL", model["name"])
    monkeypatch.setenv("QUICKCUT_CLIP_PRETRAINED", model["pretrained"])
    monkeypatch.delenv("QUICKCUT_CLIP_TEXT_MODEL", raising=False)
    monkeypatch.delenv("QUICKCUT_CLIP_MODEL_REVISION", raising=False)

    def incompatible_init(self):
        raise ValueError("synthetic incompatible checkpoint: missing weight")

    monkeypatch.setattr(OpenClipEncoder, "__init__", incompatible_init)
    with pytest.raises(ValueError, match="missing weight"):
        load_formal_encoder(protocol)
    monkeypatch.setattr("quickcut.experiment_ground_truth.load_formal_encoder", load_formal_encoder)
    output = tmp_path / "blocked-real-loader.json"
    with pytest.raises(ValueError, match="missing weight"):
        freeze(**inputs, output=output, project_root=tmp_path, protocol=protocol)
    assert not output.exists()


def test_positives_do_not_change_mixed_origin_pool():
    inputs = strict_inputs()
    other = copy.deepcopy(inputs["manifest"]["assets"][0])
    other.update(asset_id="user-asset", origin="user", content_hash="sha256:" + "2" * 64)
    inputs["manifest"]["assets"].append(other)
    inputs["manifest"]["segments"][1]["asset_id"] = "user-asset"
    inputs["queries"]["manifest_sha256"] = canonical_hash(inputs["manifest"])
    rebind(inputs)
    before = validate_inputs(**inputs)
    decision = inputs["adjudication"]["records"][0]
    decision["labels"]["s0"], decision["labels"]["s1"] = False, True
    after = validate_inputs(**inputs)
    from quickcut.retrieval_eval import _make_request
    assert before["candidate_segment_ids"] == after["candidate_segment_ids"]
    assert _make_request(inputs["manifest"], before["queries"][0], 1) == _make_request(inputs["manifest"], after["queries"][0], 1)
    assert after["queries"][0]["allowed_origins"] == ["external", "user"]


def test_no_media_no_freeze(tmp_path, monkeypatch):
    inputs, protocol = local_freeze_inputs(tmp_path, monkeypatch)
    (tmp_path / inputs["manifest"]["assets"][0]["uri"]).unlink()
    output = tmp_path / "must-not-exist.json"
    with pytest.raises(ValueError, match="missing file"):
        freeze(**inputs, output=output, project_root=tmp_path, protocol=protocol)
    assert not output.exists()


@pytest.mark.parametrize("field,value", [("aggregation", "mean"), ("multi_frame_count", 4),
                                        ("encoder", "fallback"), ("repeats", True),
                                        ("candidate_policy", "positives_only")])
def test_protocol_drift_blocks_freeze(tmp_path, monkeypatch, field, value):
    inputs, protocol = local_freeze_inputs(tmp_path, monkeypatch)
    protocol[field] = value
    output = tmp_path / "invalid-protocol.json"
    with pytest.raises(ValueError):
        freeze(**inputs, output=output, project_root=tmp_path, protocol=protocol)
    assert not output.exists()
