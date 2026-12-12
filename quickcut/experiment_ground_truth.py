"""QC-MF-001 严格人工真值入口；不把 legacy 或辅助复核标注升级为独立标注。

JSON 合约见 validate_inputs 和测试构造器。所有 sha256 为 canonical_hash：
UTF-8、排序键、紧凑 JSON、禁止非有限数值。CLI 另外冻结原文件字节 hash。
声明只能提供可追溯证据，不能以软件证明人的实际独立性。
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import re
from importlib.metadata import version
from pathlib import Path
from typing import Any

from .temporal_metrics import validate_intervals
from .media import resolve_uri

POLICY = "QC-MF-001-independent-human-v1"
CODE_FILES = ("experiment_ground_truth.py", "temporal_metrics.py", "retrieval_eval.py", "retrieval.py", "encoder.py", "media.py")
LATENCY_SCOPE = "hot_cache_query_only; model load and feature warmup excluded"
RUN_ORDER = "baseline_then_multiframe; warmup_all_queries; repeat_outer_query_inner"


def file_identity(path: Path) -> dict:
    """流式核验实际文件，拒绝空文件和 Git LFS 指针。"""
    _require(path.is_file(), f"missing file: {path}")
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as stream:
        first = stream.read(1024)
        _require(not first.startswith(b"version https://git-lfs.github.com/spec/v1"), f"LFS pointer: {path}")
        digest.update(first)
        size += len(first)
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            size += len(block)
            digest.update(block)
    _require(size > 0, f"empty file: {path}")
    return {"size": size, "sha256": digest.hexdigest()}


def media_inventory(manifest: dict, project_root: str | Path) -> dict:
    from .media import resolve_uri
    root = Path(project_root).expanduser().resolve(strict=True)
    _require(root.is_dir(), "project root must be a directory")
    files = {}

    def inspect(uri):
        _require(_text(uri), "source/keyframe URI required")
        if uri not in files:
            files[uri] = file_identity(resolve_uri(root, uri))
        return files[uri]

    sources, frames = [], []
    for asset in manifest["assets"]:
        identity = inspect(asset.get("uri"))
        _require(asset.get("content_hash") == "sha256:" + identity["sha256"],
                 f"source content_hash does not match actual bytes: {asset['asset_id']}")
        sources.append({"asset_id": asset["asset_id"], "uri": asset["uri"], **identity})
    for segment in manifest["segments"]:
        for index, frame in enumerate(segment.get("keyframes") or []):
            frames.append({"segment_id": segment["segment_id"], "index": index,
                           "uri": frame.get("uri"), **inspect(frame.get("uri"))})
    return {"allowed_root": str(root), "sources": sources, "keyframes": frames}


def validate_protocol(protocol: dict, manifest: dict) -> None:
    _require(isinstance(protocol, dict) and protocol.get("status") == "preregistered",
             "formal freeze requires a preregistered protocol; proposal is not executable")
    fixed = {"experiment_id": "QC-MF-001", "encoder": "openclip", "multi_frame_count": 5,
             "aggregation": "max", "window_us": 3_000_000, "baseline_frame_count": 1,
             "candidate_policy": "all_114_manifest_candidates", "allowed_origins": ["external", "user"],
             "latency_scope": LATENCY_SCOPE, "run_order": RUN_ORDER,
             "repeat_summary": "all_query_repeat_trials", "top_k": 5}
    _require(all(protocol.get(key) == value for key, value in fixed.items()), "formal protocol configuration mismatch")
    _require(type(protocol.get("repeats")) is int and 1 <= protocol["repeats"] <= 20, "invalid protocol repeats")
    _require(_text(protocol.get("query_language")), "query_language required")
    model = protocol.get("model") or {}
    _require(all(_text(model.get(key)) for key in ("name", "pretrained", "checkpoint_sha256", "tokenizer_id", "tokenizer_class")),
             "model/checkpoint/tokenizer identity required")
    _require(re.fullmatch(r"sha256:[0-9a-f]{64}", model["checkpoint_sha256"]) is not None,
             "strict checkpoint SHA256 required")
    assets = {a["asset_id"]: a for a in manifest["assets"]}
    exceptions = []
    for segment in manifest["segments"]:
        span = segment["source_range_us"]
        begin, end = span["begin"], span["end"]
        duration = assets[segment["asset_id"]]["duration_us"]
        _require(type(begin) is int and type(end) is int and 0 <= begin < end <= duration
                 and begin % 3_000_000 == 0 and end == min(begin + 3_000_000, duration),
                 f"segment is not a 3sec window or terminal window: {segment['segment_id']}")
        if end - begin != 3_000_000:
            exceptions.append({"segment_id": segment["segment_id"], "begin": begin, "end": end,
                               "reason": "source_terminal_window"})
    _require(protocol.get("terminal_window_exceptions") == exceptions, "terminal window exceptions must be recorded exactly")


def model_inventory(protocol: dict) -> dict:
    model = protocol["model"]
    root = Path(protocol["model_root"]).expanduser().resolve(strict=True)
    _require(root.is_dir(), "model_root must be a directory")

    def local(value):
        _require(_text(value) and Path(value).is_absolute(), "formal model paths must be absolute local paths")
        path = Path(value).resolve(strict=True)
        _require(path.is_relative_to(root), "model path escapes allowed model_root")
        return path

    checkpoint = local(model["pretrained"])
    identity = file_identity(checkpoint)
    _require("sha256:" + identity["sha256"] == model["checkpoint_sha256"], "checkpoint bytes SHA256 mismatch")
    text_files = {}
    if model.get("text_model"):
        text_root = local(model["text_model"])
        _require(text_root.is_dir(), "text_model must be a local tokenizer/config directory")
        for path in sorted(text_root.rglob("*")):
            _require(path.resolve().is_relative_to(root), "tokenizer path escapes allowed model_root")
            if path.is_file():
                text_files[str(path.relative_to(text_root))] = file_identity(path)
        _require(bool(text_files), "empty tokenizer directory")
    _require(model["tokenizer_id"] == (model.get("text_model") or "openclip:" + model["name"]),
             "tokenizer identity must match actual text model selection")
    return {"allowed_root": str(root), "checkpoint": {"path": str(checkpoint), **identity},
            "text_files": text_files}


def encoder_identity(instance, protocol: dict) -> dict:
    from .encoder import OpenClipEncoder
    _require(type(instance) is OpenClipEncoder, "formal evaluation requires actual OpenClipEncoder, not fallback/mock")
    model = protocol["model"]
    expected = {"encoder": "openclip", "model": model["name"], "pretrained": model["pretrained"],
                "checkpoint_sha256": model["checkpoint_sha256"], "text_model": model.get("text_model"),
                "model_revision": model.get("revision"), "device": "cpu"}
    profile = instance.profile()
    _require(not profile.get("fallback_reason") and all(profile.get(k) == v for k, v in expected.items()),
             "actual encoder profile differs from frozen model protocol")
    tokenizer = instance._tokenizer
    cls = type(tokenizer).__module__ + "." + type(tokenizer).__qualname__
    _require(cls == model["tokenizer_class"], "actual tokenizer class mismatch")
    inner = getattr(tokenizer, "tokenizer", tokenizer)
    vocab = inner.get_vocab() if hasattr(inner, "get_vocab") else getattr(tokenizer, "encoder", None)
    _require(isinstance(vocab, dict) and bool(vocab), "cannot verify actual tokenizer vocabulary")
    backend = getattr(inner, "backend_tokenizer", None)
    merges = getattr(tokenizer, "bpe_ranks", {})
    tokenizer_identity = {"class": cls, "vocabulary_sha256": canonical_hash(vocab),
                          "context_length": getattr(tokenizer, "context_length", None),
                          "backend": backend.to_str() if backend is not None else None,
                          "merges": sorted([list(key), value] for key, value in merges.items()),
                          "special_tokens": str(getattr(inner, "special_tokens_map", {})),
                          "clean_fn": getattr(getattr(tokenizer, "clean_fn", None), "__name__", None)}
    identity = {"profile": profile, "tokenizer_sha256": canonical_hash(tokenizer_identity),
                "packages": {name: version(name) for name in ("open_clip_torch", "torch", "transformers", "tokenizers")}}
    binding = getattr(instance, "_formal_load_binding", None)
    if binding is not None:
        _require(loaded_state_sha256(instance._model) == binding["loaded_state_sha256"],
                 "loaded model state drift after strict checkpoint reload")
        _require(binding["checkpoint_sha256"] == model["checkpoint_sha256"], "loaded checkpoint binding mismatch")
        identity.update(binding)
    return identity


def loaded_state_sha256(model) -> str:
    """按键、dtype、shape 和原始字节流式摘要，包含参数和持久 buffer。"""
    import torch
    digest = hashlib.sha256()
    state = model.state_dict()
    _require(bool(state), "empty loaded model state")
    for key in sorted(state):
        tensor = state[key]
        _require(isinstance(tensor, torch.Tensor) and tensor.layout == torch.strided
                 and not tensor.is_quantized and tensor.device.type != "meta",
                 f"unsupported state tensor: {key}")
        tensor = tensor.detach().cpu().contiguous()
        header = json.dumps([key, str(tensor.dtype), list(tensor.shape)],
                            ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        digest.update(len(header).to_bytes(8, "big"))
        digest.update(header)
        raw = memoryview(tensor.reshape(-1).view(torch.uint8).numpy()).cast("B")
        digest.update(len(raw).to_bytes(8, "big"))
        for offset in range(0, len(raw), 1024 * 1024):
            digest.update(raw[offset:offset + 1024 * 1024])
    return digest.hexdigest()


def load_formal_encoder(protocol: dict):
    """新建生产 encoder，再严格重载已核验的本地 checkpoint。"""
    from .encoder import OpenClipEncoder
    before = model_inventory(protocol)
    model = protocol["model"]
    expected = {"QUICKCUT_CLIP_MODEL": model["name"], "QUICKCUT_CLIP_PRETRAINED": model["pretrained"],
                "QUICKCUT_CLIP_TEXT_MODEL": model.get("text_model"), "QUICKCUT_CLIP_MODEL_REVISION": model.get("revision")}
    defaults = {"QUICKCUT_CLIP_MODEL": "MobileCLIP-S2", "QUICKCUT_CLIP_PRETRAINED": "datacompdr"}
    _require(all(os.getenv(key, defaults.get(key)) == value for key, value in expected.items()),
             "actual QUICKCUT_CLIP environment differs from protocol")
    import open_clip
    checkpoint = before["checkpoint"]["path"]
    # open_clip 2.32.0 的 numpy 分支直接返回 {}，不执行 strict state_dict 检查。
    _require(Path(checkpoint).suffix not in {".npz", ".npy"},
             "numpy checkpoint loader does not provide strict missing/unexpected keys verification")
    instance = OpenClipEncoder()
    initial = encoder_identity(instance, protocol)
    try:
        incompatible = open_clip.load_checkpoint(instance._model, checkpoint, strict=True)
    except Exception as exc:
        raise ValueError(f"strict checkpoint reload failed for {checkpoint}: {type(exc).__name__}: {exc}") from exc
    _require(hasattr(incompatible, "missing_keys") and hasattr(incompatible, "unexpected_keys"),
             "open_clip.load_checkpoint did not return verifiable missing/unexpected keys")
    _require(not incompatible.missing_keys and not incompatible.unexpected_keys,
             f"strict checkpoint mismatch: missing_keys={incompatible.missing_keys}, "
             f"unexpected_keys={incompatible.unexpected_keys}")
    instance._model.eval()
    _require(encoder_identity(instance, protocol) == initial, "tokenizer/package/profile drift during strict reload")
    _require(model_inventory(protocol) == before, "model/tokenizer file drift during strict reload")
    _require(all(os.getenv(key, defaults.get(key)) == value for key, value in expected.items()),
             "environment drift during strict reload")
    instance._formal_load_binding = {
        "checkpoint_sha256": model["checkpoint_sha256"],
        "loaded_state_sha256": loaded_state_sha256(instance._model),
        "load_method": "open_clip.load_checkpoint(strict=True)",
        "missing_keys": list(incompatible.missing_keys), "unexpected_keys": list(incompatible.unexpected_keys),
    }
    identity = encoder_identity(instance, protocol)
    _require({key: identity[key] for key in initial} == initial, "tokenizer/package drift during state hashing")
    _require(model_inventory(protocol) == before, "model/tokenizer file drift during state hashing")
    return instance, identity



def canonical_hash(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def code_hashes() -> dict[str, str]:
    return {name: hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
            for name in CODE_FILES}


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _index(rows: Any, key: str, name: str) -> dict:
    _require(isinstance(rows, list), f"{name}: expected a list")
    result = {}
    for row in rows:
        _require(isinstance(row, dict) and _text(row.get(key)), f"{name}: missing {key}")
        _require(row[key] not in result, f"{name}: duplicate {key} {row[key]}")
        result[row[key]] = row
    return result


def _labels(row: dict, candidates: set[str]) -> set[str]:
    labels = row.get("labels")
    _require(isinstance(labels, dict) and set(labels) == candidates,
             "labels must explicitly cover every candidate; missing/unknown IDs are not negatives")
    _require(all(type(value) is bool for value in labels.values()), "labels must be boolean")
    positive = {key for key, value in labels.items() if value}
    _require(row.get("status") == ("supported" if positive else "unsupported"),
             "status must distinguish supported / explicitly unsupported from unannotated")
    return positive


def _binding(document: dict, expected: dict) -> None:
    _require(document.get("binding") == expected, "manifest/query version or hash binding mismatch")


def _identity(row: dict, query: dict, version: str) -> None:
    for field in ("query_id", "semantic_text", "category"):
        _require(row.get(field) == query[field], f"query drift: {field} mismatch for {query['query_id']}")
    _require(row.get("query_version") == version, "query version mismatch")


def agreement(queries: list[dict], annotations: list[dict], candidate_ids: list[str]) -> dict:
    """在完整 candidate × query 二元矩阵上计算一致性，而非仅在正例上。"""
    indexes = [_index(doc["records"], "query_id", "annotations") for doc in annotations]
    groups = {}
    per_query = {}
    for query in queries:
        qid = query["query_id"]
        a, b = ({key for key, value in index[qid]["labels"].items() if value} for index in indexes)
        union = a | b
        per_query[qid] = {"category": query["category"], "jaccard": len(a & b) / len(union) if union else 1.0,
                          "exact_match": a == b}
    for group in ("overall", "scene", "action"):
        selected = [q for q in queries if group == "overall" or q["category"] == group]
        n = len(selected) * len(candidate_ids)
        matches = pa = pb = 0
        for query in selected:
            a, b = (index[query["query_id"]]["labels"] for index in indexes)
            matches += sum(a[cid] == b[cid] for cid in candidate_ids)
            pa += sum(a.values())
            pb += sum(b.values())
        observed = matches / n if n else None
        expected = (pa * pb + (n - pa) * (n - pb)) / (n * n) if n else None
        groups[group] = {"queries": len(selected), "candidate_query_pairs": n,
                         "binary_agreement": observed,
                         "cohen_kappa": (observed - expected) / (1 - expected)
                         if expected is not None and expected != 1 else None,
                         "mean_jaccard": sum(per_query[q["query_id"]]["jaccard"] for q in selected) / len(selected)
                         if selected else None,
                         "exact_match_rate": sum(per_query[q["query_id"]]["exact_match"] for q in selected) / len(selected)
                         if selected else None}
    return {"by_category": groups, "per_query": per_query,
            "empty_empty_jaccard": 1.0, "degenerate_kappa": None}


def validate_inputs(manifest: dict, queries: dict, annotations: list[dict],
                    declarations: list[dict], adjudication: dict) -> dict:
    # canonical 化会在任何标签处理前拒绝 NaN/Infinity。
    canonical_hash([manifest, queries, annotations, declarations, adjudication])
    _require(manifest.get("kind") == "AssetManifest" and manifest.get("fixtures_only") is False,
             "requires production AssetManifest")
    _require(_text(manifest.get("document_id")) and type(manifest.get("revision")) is int
             and _text(manifest.get("schema_version")), "manifest ID/version required")
    assets = _index(manifest.get("assets"), "asset_id", "assets")
    segments = _index(manifest.get("segments"), "segment_id", "segments")
    for segment in segments.values():
        _require(segment.get("asset_id") in assets, "segment contains unknown asset ID")
    candidates = {sid for sid, segment in segments.items()
                  if (segment.get("quality") or {}).get("usable") is True
                  and len(segment.get("keyframes") or []) >= 5}
    _require(len(candidates) == 114, "QC-MF-001 requires exactly 114 eligible candidates with >=5 frames")
    supplied = queries.get("candidate_segment_ids")
    _require(isinstance(supplied, list) and len(supplied) == len(set(supplied))
             and set(supplied) == candidates, "candidate IDs must match all 114 eligible candidates exactly")
    for sid in candidates:
        segment = segments[sid]
        span = segment.get("source_range_us") or {}
        validate_intervals([{"asset_id": segment["asset_id"], "start_us": span.get("begin"),
                             "end_us": span.get("end")}], assets)
        _require(assets[segment["asset_id"]].get("origin") in {"user", "external"}, "invalid asset origin")
        _require(re.fullmatch(r"sha256:[0-9a-f]{64}", assets[segment["asset_id"]].get("content_hash", "")) is not None,
                 "asset content hash must be sha256: plus 64 lowercase hex digits")
    _require(queries.get("experiment_id") == "QC-MF-001" and _text(queries.get("version")),
             "QC-MF-001 query version required")
    _require(queries.get("manifest_sha256") == canonical_hash(manifest), "query manifest hash mismatch")
    qindex = _index(queries.get("queries"), "query_id", "queries")
    _require(len(qindex) == 40 and all(sum(q.get("category") == c for q in qindex.values()) == 20
                                     for c in ("scene", "action")), "requires balanced 20 scene / 20 action queries")
    for query in qindex.values():
        _require(_text(query.get("semantic_text")) and query.get("split") == "test", "query text/test split required")
    binding = {"manifest_sha256": canonical_hash(manifest), "queries_sha256": canonical_hash(queries),
               "query_version": queries["version"]}
    _require(isinstance(annotations, list) and isinstance(declarations, list)
             and len(annotations) == len(declarations) == 2, "exactly two independent human sources required")
    people, sources, collections = set(), set(), set()
    for annotation, declaration in zip(annotations, declarations):
        _binding(annotation, binding)
        _binding(declaration, binding)
        metadata = annotation.get("metadata", {})
        for doc in (metadata, declaration):
            _require(doc.get("human_verified") is True and doc.get("independent_blind_annotation") is True
                     and doc.get("assisted") is False and doc.get("saw_other_labels") is False
                     and doc.get("saw_retrieval_results") is False
                     and doc.get("annotation_mode") == "independent_human",
                     "independence not established: assisted/pending/non-blind evidence is blocked")
            _require(doc.get("annotation_status") == "complete", "incomplete or pending source annotation")
        for key, seen in (("annotator_id", people), ("source_id", sources), ("collection_id", collections)):
            value = declaration.get(key)
            _require(_text(value) and value == metadata.get(key) and value not in seen,
                     f"two distinct independent sources required: duplicate/mismatched {key}")
            seen.add(value)
        _require(declaration.get("source_sha256") == canonical_hash(annotation), "source hash mismatch")
        _require(_text(declaration.get("signed_by")) and declaration["signed_by"] == metadata["annotator_id"]
                 and _text(declaration.get("signed_at")), "human signed declaration required")
        records = _index(annotation.get("records"), "query_id", "annotation records")
        _require(records.keys() == qindex.keys(), "annotation missing/unknown query IDs")
        for qid, row in records.items():
            _identity(row, qindex[qid], queries["version"])
            _labels(row, candidates)
    _binding(adjudication, binding)
    _require(adjudication.get("annotation_sha256") == [canonical_hash(a) for a in annotations],
             "adjudication must bind both annotation hashes in input order")
    _require(adjudication.get("declaration_sha256") == [canonical_hash(d) for d in declarations],
             "adjudication must bind both source declaration hashes")
    records = _index(adjudication.get("records"), "query_id", "adjudication records")
    _require(records.keys() == qindex.keys(), "explicit adjudication required for all queries")
    finalized = []
    for qid, query in qindex.items():
        row = records[qid]
        _identity(row, query, queries["version"])
        _require(row.get("human_confirmed") is True and row.get("decision_source") == "human"
                 and _text(row.get("adjudicator_id")) and _text(row.get("reason"))
                 and _text(row.get("decided_at")), "human adjudicator, reason and explicit decision required")
        positives = _labels(row, candidates)
        positive_assets = {segments[sid]["asset_id"] for sid in positives}
        temporal = row.get("temporal_ground_truth")
        if query["category"] == "action":
            validate_intervals(temporal, assets)
            _require(bool(temporal) == bool(positives), "supported action requires manual temporal truth; unsupported requires []")
            _require({item["asset_id"] for item in temporal} == positive_assets,
                     "temporal ground truth asset IDs must match positive assets")
            for sid in positives:
                span = segments[sid]["source_range_us"]
                _require(any(t["asset_id"] == segments[sid]["asset_id"]
                             and max(span["begin"], t["start_us"]) < min(span["end"], t["end_us"])
                             for t in temporal), "positive segment must overlap a human action interval")
        else:
            _require(temporal in (None, []), "scene queries cannot contain action intervals")
        final = {**copy.deepcopy(query), "relevant_segment_ids": sorted(positives),
                 "label_status": row["status"],
                 "source_video_ids": sorted({assets[a]["content_hash"] for a in positive_assets}),
                 "allowed_origins": ["external", "user"]}
        if query["category"] == "action":
            final["temporal_ground_truth"] = copy.deepcopy(temporal)
        finalized.append(final)
    return {"schema_version": "1.0", "kind": "QuickCutRetrievalEvaluation", "dataset_id": "QC-MF-001",
            "annotation_status": "human_verified", "human_verified": True, "ground_truth_policy": POLICY,
            "query_version": queries["version"], "binding": binding,
            "candidate_segment_ids": sorted(candidates), "queries": finalized,
            "agreement": agreement(list(qindex.values()), annotations, sorted(candidates))}


def audit(manifest: dict, queries: dict, annotations: list[dict], declarations: list[dict],
          adjudication: dict) -> dict:
    try:
        dataset = validate_inputs(manifest, queries, annotations, declarations, adjudication)
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        return {"status": "blocked", "human_verified": False, "policy": POLICY, "errors": [str(exc)]}
    return {"status": "ready_to_freeze", "human_verified": True, "policy": POLICY,
            "agreement": dataset["agreement"], "errors": []}


def freeze(manifest: dict, queries: dict, annotations: list[dict], declarations: list[dict],
           adjudication: dict, output: str | Path, *, project_root: str | Path | None = None,
           protocol: dict | None = None, input_file_hashes: dict | None = None) -> dict:
    dataset = validate_inputs(manifest, queries, annotations, declarations, adjudication)
    _require(project_root is not None, "freeze requires --project-root")
    validate_protocol(protocol, manifest)
    _require(queries.get("query_language") == protocol["query_language"], "query language differs from protocol")
    media = media_inventory(manifest, project_root)
    model = model_inventory(protocol)
    _, actual_encoder = load_formal_encoder(protocol)
    _require(media_inventory(manifest, project_root) == media, "media drift during freeze")
    _require(model_inventory(protocol) == model, "model drift during freeze")
    evidence = {"manifest": manifest, "queries": queries, "annotations": annotations,
                "declarations": declarations, "adjudication": adjudication}
    bundle = {"kind": "QuickCutGroundTruthFreeze", "schema_version": "1.0", "policy": POLICY,
              "dataset": dataset, "evidence": evidence, "protocol": copy.deepcopy(protocol),
              "media_inventory": media, "model_inventory": model, "encoder_identity": actual_encoder,
              "hashes": {key: canonical_hash(value) for key, value in evidence.items()},
              "code_sha256": code_hashes(), "input_file_sha256": input_file_hashes or {}}
    bundle["bundle_sha256"] = canonical_hash(bundle)
    encoded = json.dumps(bundle, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    # 排他创建，不覆盖既有文件或符号链接。验证失败不生成 human_verified 工件。
    with Path(output).open("x", encoding="utf-8") as stream:
        stream.write(encoded)
    return bundle


def validate_frozen(bundle: dict, manifest: dict, project_root: str | Path | None = None) -> dict:
    _require(bundle.get("kind") == "QuickCutGroundTruthFreeze" and bundle.get("schema_version") == "1.0"
             and bundle.get("policy") == POLICY, "formal evaluation requires a strict ground-truth freeze, not legacy labels")
    unsigned = {key: value for key, value in bundle.items() if key != "bundle_sha256"}
    _require(bundle.get("bundle_sha256") == canonical_hash(unsigned), "freeze bundle hash mismatch")
    evidence = bundle["evidence"]
    _require(bundle.get("hashes") == {key: canonical_hash(value) for key, value in evidence.items()},
             "frozen evidence hash mismatch")
    _require(canonical_hash(manifest) == canonical_hash(evidence["manifest"]), "frozen manifest drift")
    _require(bundle.get("code_sha256") == code_hashes(), "frozen code hash drift; re-audit under a new freeze path")
    dataset = validate_inputs(**evidence)
    _require(bundle.get("dataset") == dataset, "frozen query/annotation dataset drift")
    _require(project_root is not None, "formal validation requires project_root")
    validate_protocol(bundle.get("protocol"), manifest)
    _require(evidence["queries"].get("query_language") == bundle["protocol"]["query_language"], "query language drift")
    _require(bundle.get("media_inventory") == media_inventory(manifest, project_root), "frozen media bytes drift")
    _require(bundle.get("model_inventory") == model_inventory(bundle["protocol"]), "frozen model bytes drift")
    _require(isinstance(bundle.get("encoder_identity"), dict) and bool(bundle["encoder_identity"]),
             "freeze lacks actual encoder identity")
    return dataset


def _read_json(path: str) -> Any:
    def unique(pairs):
        result = {}
        for key, value in pairs:
            _require(key not in result, f"duplicate JSON key: {key}")
            result[key] = value
        return result
    value = json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=unique)
    canonical_hash(value)
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="QC-MF-001 独立人工标注审计与不可覆盖冻结")
    parser.add_argument("command", choices=("audit", "freeze"))
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--queries", required=True, help="版本化原始 query 集与完整候选 ID 集 JSON")
    parser.add_argument("--annotations", nargs=2, required=True, help="两份独立人工标签 JSON")
    parser.add_argument("--declarations", nargs=2, required=True, help="对应的人工来源声明 JSON")
    parser.add_argument("--adjudication", required=True, help="逐 query 人工裁决及 action 时间区间 JSON")
    parser.add_argument("--project-root", help="freeze 必填；媒体和关键帧唯一允许根目录")
    parser.add_argument("--protocol", help="freeze 必填；预注册实验配置 JSON")
    parser.add_argument("--output", help="freeze 必填；父目录须已存在，拒绝覆盖")
    args = parser.parse_args(argv)
    try:
        paths = [args.manifest, args.queries, *args.annotations, *args.declarations, args.adjudication]
        inputs = {"manifest": _read_json(args.manifest), "queries": _read_json(args.queries),
                  "annotations": [_read_json(p) for p in args.annotations],
                  "declarations": [_read_json(p) for p in args.declarations],
                  "adjudication": _read_json(args.adjudication)}
        report = audit(**inputs)
        if args.command == "freeze" and report["status"] != "blocked":
            _require(bool(args.output) and bool(args.project_root) and bool(args.protocol),
                     "freeze requires --output, --project-root and --protocol")
            paths.append(args.protocol)
            freeze(**inputs, output=args.output, project_root=args.project_root, protocol=_read_json(args.protocol),
                   input_file_hashes={str(Path(p).resolve()):
                   hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in paths})
            report.update(status="frozen", output=args.output)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as exc:
        report = {"status": "blocked", "human_verified": False, "errors": [str(exc)]}
    print(json.dumps(report, ensure_ascii=False, allow_nan=False))
    return 2 if report["status"] == "blocked" else 0


if __name__ == "__main__":
    raise SystemExit(main())
