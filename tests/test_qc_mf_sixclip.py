"""六片适配器只转换真实选镜，不修改源范围或伪造旁白。"""
import importlib.util
from pathlib import Path
from types import SimpleNamespace

SPEC = importlib.util.spec_from_file_location("qc_mf_sixclip", Path(__file__).parents[1] / "scripts/qc_mf_sixclip.py")
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def test_selected_intervals_and_order_survive_compilation():
    items = [SimpleNamespace(start=15.0, end=18.0, duration=3.0),
             SimpleNamespace(start=3.0, end=6.0, duration=3.0),
             SimpleNamespace(start=30.0, end=34.0, duration=4.0)]
    timeline, manifest, voice = MODULE.documents(SimpleNamespace(items=items), "Task01-X", "a" * 64, 113.381)
    track = next(t for t in timeline["tracks"] if t["kind"] == "video")
    assert [c["source_range_us"] for c in track["clips"]] == [
        {"begin": 15000000, "end": 18000000}, {"begin": 3000000, "end": 6000000},
        {"begin": 30000000, "end": 34000000}]
    assert timeline["duration_us"] == 10000000
    assert manifest["assets"][0]["uri"] == "source.webm"
    assert voice["assets"] == voice["cues"] == []
    assert all(not t.get("clips", t.get("cues", [])) for t in timeline["tracks"] if t["kind"] != "video")
    assert timeline["project_id"] == "Task01-X"


def test_fixed_design_covers_three_tasks_and_two_arms():
    assert len(MODULE.TASKS) == 3
    for task, prompt in MODULE.TASKS:
        assert set(MODULE.MAPPING[task]) == {"X", "Y"}
        assert set(MODULE.MAPPING[task].values()) == {1, 5}
        assert "10秒静音" in prompt
