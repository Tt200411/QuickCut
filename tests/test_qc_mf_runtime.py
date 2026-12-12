"""仅验证预检边界与证据解析，不运行排名或网络下载。"""
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location("qc_mf_runtime", Path(__file__).resolve().parents[1] / "scripts/qc_mf_runtime.py")
runtime = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runtime)


class RuntimeTests(unittest.TestCase):
    def test_lfs_pointer_requires_exact_oid_and_size(self):
        sha = "a" * 64
        self.assertEqual(runtime.parse_pointer(f"version https://git-lfs.github.com/spec/v1\noid sha256:{sha}\nsize 123\n"), (sha, 123))
        for bad in ["not lfs", "oid sha256:123\nsize 10", "version https://git-lfs.github.com/spec/v1\noid sha256:" + sha + "\nsize -1"]:
            with self.assertRaises(ValueError):
                runtime.parse_pointer(bad)

    def test_hash_and_size_both_required(self):
        with tempfile.TemporaryDirectory() as root:
            p = Path(root) / "sample"
            p.write_bytes(b"test")
            sha = hashlib.sha256(b"test").hexdigest()
            self.assertTrue(runtime.valid(p, 4, sha))
            self.assertFalse(runtime.valid(p, 5, sha))
            self.assertFalse(runtime.valid(p, 4, "0" * 64))

    def test_pts_reports_missing_duplicate_and_reverse(self):
        result = runtime.pts_summary([{"best_effort_timestamp_time": t} for t in ["0", "0.04", "0.04", "0.03"]] + [{}])
        self.assertEqual(result["missing_timestamps"], 1)
        self.assertEqual(result["non_increasing"], 2)
        self.assertEqual(result["decoded_frames"], 5)

    def test_missing_runtime_blocks_formal_run(self):
        with tempfile.TemporaryDirectory() as root:
            result = runtime.Runtime(Path(root) / "runtime").preflight()
            self.assertFalse(result["formal_run_allowed"])
            self.assertFalse(result["ranking_executed"])
            self.assertIn("model_missing_or_unverified", result["blockers"])
            self.assertIn("media_missing_or_unverified", result["blockers"])
            self.assertIn("independent_human_ground_truth_not_frozen", result["blockers"])
            self.assertIn("no_verified_5min_original", result["blockers"])
            self.assertIn("real_user_study_data_not_verified", result["blockers"])

    def test_forged_simple_freeze_flag_cannot_unlock(self):
        with tempfile.TemporaryDirectory() as root:
            obj = runtime.Runtime(Path(root) / "runtime")
            runtime.dump(obj.root / "preregistered-proposal.json", {"formally_frozen": True})
            self.assertFalse(obj.preflight()["formal_run_allowed"])
            with patch.object(runtime.Runtime, "environment", side_effect=AssertionError("不应安装")):
                self.assertEqual(runtime.main(["formal-run", "--runtime-root", str(obj.root)]), 2)

    def test_download_budget_is_strict_and_persistent(self):
        with tempfile.TemporaryDirectory() as root:
            obj = runtime.Runtime(root)
            obj.charge(100, "测试预留")
            self.assertEqual(runtime.load(obj.root / "download-ledger.json")["charged_bytes"], 10_000_100)
            with self.assertRaises(RuntimeError):
                obj.budget(runtime.LIMIT)

    def test_decode_readiness_binds_current_unique_media_bytes(self):
        for mutation in ["none", "duplicate_history", "duplicate_source", "path", "hash", "size", "source_id", "changed_bytes", "missing", "nan_duration"]:
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as root:
                obj = runtime.Runtime(Path(root) / "runtime")
                sources, history = [], []
                for i in range(7):
                    path = obj.root / f"source-{i}.mp4"
                    path.write_bytes(f"test-{i}".encode())
                    item = {"source_key": f"S{i}", "local_path": str(path),
                            "bytes": path.stat().st_size, "sha256": runtime.digest(path)}
                    sources.append(item)
                    history.append({"source_key": item["source_key"], "path": str(path),
                                    "bytes": item["bytes"], "sha256": item["sha256"],
                                    "status": "verified", "duration_seconds": 301 if i == 0 else 10})
                if mutation == "duplicate_history":
                    history[-1] = dict(history[0])
                elif mutation == "duplicate_source":
                    sources[-1] = dict(sources[0])
                elif mutation in {"path", "hash", "size", "source_id"}:
                    key = {"path": "path", "hash": "sha256", "size": "bytes", "source_id": "source_key"}[mutation]
                    history[0][key] = 999 if mutation == "size" else "different"
                elif mutation == "changed_bytes":
                    Path(sources[0]["local_path"]).write_bytes(b"xxxxxx")
                elif mutation == "missing":
                    Path(sources[0]["local_path"]).unlink()
                elif mutation == "nan_duration":
                    history[0]["duration_seconds"] = float("nan")
                runtime.dump(obj.root / "media-manifest.json", sources)
                runtime.dump(obj.root / "media-validation.json", {"videos": history})
                with patch.object(runtime.urllib.request, "urlopen", side_effect=AssertionError("禁止网络")):
                    checks = obj.preflight()["checks"]
                self.assertEqual(checks["decoded_media"]["ready"], mutation == "none")
                self.assertEqual(checks["long_original"]["ready"], mutation == "none")
                if mutation != "none":
                    self.assertTrue(checks["decoded_media"]["reasons"])

    def test_unbound_long_history_cannot_unlock(self):
        with tempfile.TemporaryDirectory() as root:
            obj = runtime.Runtime(root)
            runtime.dump(obj.root / "media-validation.json", {"videos": [
                {"status": "verified", "duration_seconds": 999} for _ in range(7)]})
            checks = obj.preflight()["checks"]
            self.assertFalse(checks["decoded_media"]["ready"])
            self.assertFalse(checks["long_original"]["ready"])

    def test_pinned_models_are_read_without_running_setup(self):
        specs = runtime.model_specs()
        self.assertEqual(len(specs), 2)
        self.assertEqual(sum(len(s[2]) for s in specs), 7)
        self.assertEqual(specs[0][1], "f16398ba58d1d5cff27450ce2fe971b087969444")
        self.assertEqual(specs[0][2]["open_clip_pytorch_model.bin"][1], "55f4101efcb112643c0b62e650dd891dbf7f0b944a587bfd2e2c8e27663f098f")


if __name__ == "__main__":
    unittest.main()
