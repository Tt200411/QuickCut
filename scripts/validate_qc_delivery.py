"""独立回读ZIP、逐成员hash、匿名工程和真实评分；不调用生成器。"""
import argparse
import hashlib
import json
import math
from pathlib import Path, PurePosixPath
import stat
import tempfile
import zipfile


def digest(data):
    return hashlib.sha256(data).hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("archives", type=Path, nargs="+")
    args = parser.parse_args()
    for archive in args.archives:
        report = {"archive": archive.name, "sha256": digest(archive.read_bytes()), "size_bytes": archive.stat().st_size}
        with zipfile.ZipFile(archive) as z:
            assert z.testzip() is None
            names = z.namelist()
            assert len(names) == len(set(names))
            for info in z.infolist():
                p = PurePosixPath(info.filename)
                assert not p.is_absolute() and ".." not in p.parts and "\\" not in info.filename
                assert not stat.S_ISLNK(info.external_attr >> 16)
                assert p.suffix.lower() != ".zip"
            manifest = json.loads(z.read("MANIFEST.json"))
            assert set(names) == {"MANIFEST.json"} | {r["path"] for r in manifest["files"]}
            for row in manifest["files"]:
                data = z.read(row["path"])
                assert len(data) == row["size_bytes"] and digest(data) == row["sha256"]
                if PurePosixPath(row["path"]).suffix in {".json", ".jsonl", ".py", ".md", ".txt", ".log", ".csv", ".patch", ".xml"}:
                    assert (b"/" + b"Users/") not in data and (b"/" + b"home/") not in data, row["path"]
            participant = "participant" in archive.stem
            editors = [n for n in names if n.endswith("/editor/export-manifest.json")]
            assert len(editors) == 6
            for n in editors:
                base = str(PurePosixPath(n).parent) + "/"
                project = json.loads(z.read(n))
                assert project["validation"]["editor_import"] == "not_run"
                for f in project["files"]:
                    data = z.read(base + f["uri"])
                    assert digest(data) == f["content_hash"].removeprefix("sha256:")
                    assert len(data) == f["size_bytes"]
                native = json.loads(z.read(base + "draft/draft_info.json"))
                assert native["name"].startswith("Task")
                for item in native["materials"]["videos"]:
                    assert base + item["path"] in names
                timeline = json.loads(z.read(base + "inputs/timeline.json"))
                tracks = {t["kind"]: t for t in timeline["tracks"]}
                assert 5_000_000 <= timeline["duration_us"] <= 15_000_000
                cursor = 0
                for clip in tracks["video"]["clips"]:
                    target, source = clip["timeline_range_us"], clip["source_range_us"]
                    assert target["begin"] == cursor and source["end"] > source["begin"] >= 0
                    assert target["end"] - target["begin"] == source["end"] - source["begin"]
                    cursor = target["end"]
                assert cursor == timeline["duration_us"]
            if participant:
                assert all("reviewer-only" not in n and "source/" not in n for n in names)
                for n in names:
                    if PurePosixPath(n).suffix in {".json", ".md", ".txt", ".srt"}:
                        data = z.read(n).lower()
                        for term in (b"frame_count", b"single_frame", b"multi_frame", b"blind-mapping", b"clip_cosine", b"nllb", b"arm-1", b"arm-5"):
                            assert term not in data, (n, term)
            else:
                results = json.loads(z.read("reviewer-only/sixclip/results.json"))
                assert results["success"] == results["attempted"] == results["planned"] == 6
                for row in results["rows"]:
                    prefix = f"reviewer-only/sixclip/{row['task']}/{row['variant']}/"
                    features = json.loads(z.read(prefix + "score-features.json"))
                    text = features["text_embedding"]
                    scores = []
                    for f in features["frames"]:
                        image = f["image_embedding"]
                        score = sum(a*b for a,b in zip(text,image)) / math.sqrt(sum(a*a for a in text)*sum(b*b for b in image))
                        assert abs(score-f["cosine"]) < 1e-7
                        scores.append(score)
                    assert len(scores) == 8 and abs(sum(scores)/8-row["clip_cosine_mean"]) < 1e-7
                    assert digest(z.read(f"participant/anonymous/{row['task']}/{row['variant']}/video.mp4")) == row["sha256"]
            report.update(passed=True, crc="passed", member_hashes="passed", path_safety="passed", no_nested_zip=True,
                personal_path_scan="passed", members=len(names), editable_packages=6,
                anonymous_scan="passed" if participant else "仅参与者子包独立检查", score_recompute=not participant,
                gui_import="not_run")
        target = Path(str(archive) + ".validation.json")
        target.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
