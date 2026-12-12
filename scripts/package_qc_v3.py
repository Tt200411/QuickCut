"""白名单生成当前交接包；原始实验目录只读，脱敏副本单独留hash。"""
import argparse
import difflib
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import zipfile
import xml.etree.ElementTree as ET


def sha(data):
    return hashlib.sha256(data).hexdigest()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--experiment", type=Path, required=True)
    p.add_argument("--repository", type=Path, required=True)
    args = p.parse_args()
    e, r = args.experiment.resolve(), args.repository.resolve()
    run = e / "runs/c-sixclip-complete-20261212"
    retrieval = e / "runs/c-retrieval-complete-20261212"
    data = json.loads((run / "results.json").read_text())
    assert data["success"] == 6
    tests = ET.parse(run / "tests.xml").getroot().find("testsuite")
    assert tests is not None and int(tests.attrib["failures"]) == int(tests.attrib["errors"]) == 0
    metrics = json.loads((retrieval / "reference-metrics.json").read_text())
    stage = e / "delivery-v3"
    stage.mkdir(exist_ok=False)
    provenance = {}
    replacements = [(str(e), "${EXPERIMENT}"), (str(r), "${REPOSITORY}"),
                    (str(Path.home()), "${HOME}")]
    def scrub(text):
        for original, replacement in replacements:
            text = text.replace(original, replacement)
        text = re.sub(r"/(?:Users|home)/[^/\s\"']+", "${HOME}", text)
        return text
    text_extensions = {".json", ".jsonl", ".md", ".txt", ".csv", ".py", ".log", ".xml", ".patch", ".toml", ".sha256", ".svg"}
    def put(relative, content):
        path = stage / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode() if isinstance(content, str) else content)
    def copy(source, relative):
        raw = source.read_bytes()
        transformed = scrub(raw.decode()).encode() if source.suffix in text_extensions else raw
        put(relative, transformed)
        provenance[relative] = {"source": scrub(str(source)), "source_sha256": sha(raw), "sanitized": raw != transformed}
    for source in sorted((run / "anonymous").rglob("*")):
        if source.is_file():
            copy(source, "participant/anonymous/" + source.relative_to(run / "anonymous").as_posix())
    copy(run / "participant-instructions.md", "participant/README.md")
    copy(run / "study-protocol.md", "study/protocol.md")
    copy(run / "real-study-template.json", "study/real-study-templates/session.json")
    put("study/real-study-templates/events.json", json.dumps({"status": "not_run", "records": [],
        "event_fields": ["participant_id", "task", "variant", "elapsed_seconds", "operation", "initial_clip_id", "old_range_us", "new_range_us", "reason"]}, ensure_ascii=False, indent=2))
    put("study/real-study-status.json", json.dumps({"real_participants": 0, "real_sessions": 0, "mock_included": False,
        "schedule_status": "planned_only", "gui_import_status": "not_run"}, ensure_ascii=False, indent=2))
    for source in sorted((run / "reviewer-only").rglob("*")):
        if source.is_file() and source.name not in {"index-1.json", "index-5.json"}:
            copy(source, "reviewer-only/sixclip/" + source.relative_to(run / "reviewer-only").as_posix())
    for name in ("results.json", "fixed-config.json", "execution.log", "tests.xml", "tests.log", "source-audit.json"):
        copy(run / name, "reviewer-only/sixclip/" + name)
    failed_attempt = run / "attempt-01-contract-error"
    for name in ("results.json", "fixed-config.json", "execution.log", "tests.log"):
        copy(failed_attempt / name, "reviewer-only/history/attempt-01-contract-error/" + name)
    initial = json.loads((failed_attempt / "results.json").read_text())
    put("reviewer-only/sixclip/attempt-history.json", json.dumps({
        "attempt_01": {"success": 0, "errors": 6, "wall_seconds": initial["total_wall_seconds"],
            "reason": "空旁白包mode=none不满足现有生产合同；改为measure且明确零assets/cues，无TTS"},
        "attempt_02": {"success": data["success"], "errors": data["errors"], "wall_seconds": data["total_wall_seconds"]},
        "compute_wall_seconds_sum": initial["total_wall_seconds"] + data["total_wall_seconds"],
        "test_environment_recovery": "模型环境无pytest，使用已有default环境pytest；不是测试失败或跳过"}, ensure_ascii=False, indent=2))
    # 不携带图片缓存或模型特征缓存；逐帧评分特征属于原始审计数据。
    for source in sorted(retrieval.iterdir()):
        if source.is_file() and source.suffix in text_extensions | {".png"} and source.name != "embedding-cache.json":
            copy(source, "reviewer-only/retrieval/" + source.name)
    for name in ("model-recovery.json", "image-text-smoke.json", "media-manifest.json", "media-tools.json"):
        copy(e / "runtime" / name, "reviewer-only/runtime/" + name)
    source_files = [f for f in (r / "quickcut").rglob("*") if f.is_file() and f.suffix in {".py", ".json", ".txt", ".html"}]
    source_files += [f for f in (r / "tests").glob("*.py")]
    source_files += [r / "scripts" / n for n in ("qc_mf_sixclip.py", "qc_mf_runtime.py", "qc_mf_end_to_end.py", "validate_qc_delivery.py", "package_qc_v3.py", "install_jianying_draft.py", "export_project.py")]
    source_files += [r / "pyproject.toml"]
    for f in source_files:
        copy(f, "reviewer-only/source/" + f.relative_to(r).as_posix())
    put("reviewer-only/source/README.md", "# 当前源码快照\n\n安装器可直接运行，无需模型。真实推理需另配NLLB权重、tokenizer和ffmpeg/ffprobe。包不含模型、缓存或环境。\n")
    prior = subprocess.run(["git", "-C", str(r), "diff", "--binary"], check=True, capture_output=True).stdout.decode()
    put("reviewer-only/code-changes/preexisting-working-tree.patch", scrub(prior))
    new_files = ["scripts/qc_mf_sixclip.py", "tests/test_qc_mf_sixclip.py", "scripts/validate_qc_delivery.py", "scripts/package_qc_v3.py"]
    patch = ""
    for name in new_files:
        lines = (r / name).read_text().splitlines(keepends=True)
        patch += "".join(difflib.unified_diff([], lines, fromfile="/dev/null", tofile="b/" + name))
    put("reviewer-only/code-changes/this-session.patch", scrub(patch))
    put("reviewer-only/code-changes/changes.json", json.dumps({"this_session_added": new_files,
        "production_modules_modified_this_session": [], "preexisting_diff": "既有工作区差异，不冒称本轮修改",
        "git_commit_or_push": False, "original_annotations_changed": False,
        "tests": tests.attrib}, ensure_ascii=False, indent=2))
    body = ["# QuickCut C 当前交付 v3 — 2026-12-12", "",
        "**short-source preliminary / REFERENCE-LABEL PRELIMINARY；非正式冻结。NLLB-CLIP替代MobileCLIP-S2仍为proposal。**", "",
        "## 真实40查询检索（原目录保持不变）", "",
        "40查询×114候选×2臂，9120排名、570图像编码、0失败；独立8项产物复算通过。", "",
        "|分组|单帧Top1|五帧Top1|单帧Hit@5|五帧Hit@5|", "|---|---:|---:|---:|---:|"]
    for group in ("overall", "scene", "action"):
        a,b = metrics["arms"]["1"][group], metrics["arms"]["5"][group]
        body.append(f"|{group} (n={a['denominator']})|{a['top1']:.1%}|{b['top1']:.1%}|{a['hit5']:.1%}|{b['hit5']:.1%}|")
    body += ["", "动作严格tIoU仅6条完整合法参考：Top1均值0.083333/0.111111，Top5最佳均值0.194444/0.333333。24条无效参考区间涉及14条动作query；未裁剪、未伪造。8条query漂移仍待人工认定。",
        "热模型+图片特征缓存且重新编码文本，120次/臂：中位数33.336/33.173ms，P95 39.676/35.145ms；不是端到端制片耗时。", "",
        "## 本轮六片实际完成", "", "同一条113.381秒授权原片，正式约5分钟条件未达成，未拼接或循环伪造。中文任务在运行前固定，不使用GT选镜。固定deterministic、ASR none、无滤镜、静音、1280×720/30fps；无TTS，不冒称完整旁白。生产basic会追加`10 seconds`，不是40query的无扩写协议。", "",
        "|任务|检索帧数|成功|时长秒|辅助cosine mean|逐片墙钟秒|fallback|", "|---|---:|---|---:|---:|---:|---|"]
    for row in sorted(data["rows"], key=lambda x:(x["task"], x["frame_count"])):
        body.append(f"|{row['task']}|{row['frame_count']}|是|{row['duration_seconds']:.3f}|{row['clip_cosine_mean']:.8f}|{row['total_seconds']:.3f}|{row['selection_fallback'] or '无'}|")
    body += ["", f"planned/attempted/success/error = 6/6/6/0；总运行墙钟{data['total_wall_seconds']:.3f}秒；模型加载{data['model_load_seconds']:.3f}秒；两臂索引分别{data['index_seconds']['1']:.3f}/{data['index_seconds']['5']:.3f}秒。逐片墙钟不含共享模型加载和每臂一次的索引，完整阶段数据见results.json。运行期间并发执行回归测试，耗时不作为严格无竞争性能基准。",
        f"首轮6次均在渲染前因空旁白包mode字段错误失败，真实计算墙钟{initial['total_wall_seconds']:.3f}秒；已保留history。仅修正合同适配，不改指令或选镜，两轮计算墙钟合计{initial['total_wall_seconds'] + data['total_wall_seconds']:.3f}秒（不含人工排错等待）。",
        "每片8个均匀分箱中点，真实成片解码并用NLLB编码，逐帧cosine取算术平均，48帧原始分数/向量/hash可复算。与检索共享编码器，不是独立质量验证；不据此宣称多帧提高真人质量。", "",
        "六片ffprobe、严格全片解码、SHA256通过。6套QuickCut EditTimeline及实际剪映工程已生成，媒体hash、完整解码、timeline合同、包文件及中性相对媒体引用均验证。**导出与结构验证通过，未进行GUI导入验证**；打开、编辑、保存、重开兼容性尚未证实。",
        "传输草稿含中性相对路径；A须使用生产install_jianying_draft重建本机绝对路径再打开。每工程包含21,554,223字节完整授权源片，共六份，避免共享外部路径导致离线；不需要另找原素材。仅copy timeline.json不足以加载媒体。", "",
        "## 测试、代码与交付边界", "",
        f"本轮必要测试：{tests.attrib['tests']}项，failures={tests.attrib['failures']}，errors={tests.attrib['errors']}，skipped={tests.attrib['skipped']}。新增真实六片runner、适配器测试、打包器和独立验证器；未修改生产模块、原标注或旧40query目录，未commit/push。",
        "team包含reviewer-only（映射、raw CSV/JSON、实际命令、配置、模型身份、测试、源码补丁与hash）以及participant子目录。participant ZIP仅匿名视频、匿名工程、任务说明、许可和逐文件清单，不含条件映射或成绩。不得把team包交给参与者。",
        "最新ZIP校验结果为同目录*.zip.validation.json；独立回读CRC、逐成员hash、路径安全、无ZIP嵌套、个人路径扫描、工程及48帧分数复算。包内文本是脱敏共享副本，原始hash和副本hash并存；历史hash仅用于原始证据，不拿它验证脱敏文件。未收入模型/缓存/密钥/旧Office或旧mock。",
        "study/protocol.md提供三任务操作、统一完成条件、计时、保留/替换/重裁定义、评分和4人XY/YX安排。A组织、B记录；安排仅为计划，真人参与者=0、sessions=0，模板全空。", "",
        "## 真正未完成", "", "约5分钟同源正式条件；NLLB协议认定与冻结；独立双人GT、24无效区间及8query漂移裁决；剪映GUI打开/编辑/保存/重开；4位真人实际执行及数据；完整旁白链路和最终论文整合。以上均未由mock替代。"]
    overview = "\n".join(body) + "\n"
    (e / "C-current-overview-20261212.md").write_text(overview)
    put("C-current-overview-20261212.md", overview)
    status = {"date": "2026-12-12", "formal_evaluation": False, "protocol_formally_frozen": False,
        "model_protocol": "NLLB-CLIP proposal", "retrieval": {"queries": 40, "rankings": 9120, "success": True, "reference_metrics": metrics["arms"]},
        "sixclip": {k:data[k] for k in ("scope", "planned", "attempted", "success", "errors", "total_wall_seconds")},
        "editor_structure": "passed", "editor_gui": "not_run", "real_participants": 0, "real_sessions": 0,
        "formal_five_minute_source": False, "tests": tests.attrib}
    (e / "current-status-v3.json").write_text(json.dumps(status, ensure_ascii=False, indent=2) + "\n")
    put("current-status-v3.json", json.dumps(status, ensure_ascii=False, indent=2))
    put("README.md", "# QuickCut C 当前共享包 v3\n\n**短源预实验，非正式冻结。NLLB-CLIP协议仍为proposal，参考标签结果不是独立GT。**\n\n先读C-current-overview-20261212.md。team包含揭盲证据，不能交给参与者；只发送独立participant ZIP。安装与测试见study/protocol.md。源码和条件相关脚本只在reviewer-only/source。每工程携带完整授权原片，移动后使用安装器，GUI验证未执行。\n\n模型、缓存、环境和旧文档不打包；真实运行命令中的个人路径替换为${EXPERIMENT}/${REPOSITORY}/${HOME}，复现前自行配置。原始hash与脱敏副本hash见清单；旧hash文件不适用于脱敏副本。真实参与者为0，不含mock。\n")
    commands = """# 可复核命令

所有命令从team解压根目录执行；先配置所需Python环境与ffmpeg/ffprobe。

```sh
python reviewer-only/source/scripts/install_jianying_draft.py participant/anonymous/Task01/X/editor --name P01-Task01-X
PYTHONPATH=reviewer-only/source python -m pytest -q reviewer-only/source/tests/test_qc_mf_sixclip.py reviewer-only/source/tests/test_core_multiframe.py reviewer-only/source/tests/test_export.py reviewer-only/source/tests/test_retrieval_eval.py
python reviewer-only/source/scripts/validate_qc_delivery.py ../QC-MF-001-C-progress-v3.zip ../QC-MF-001-C-participant-v3.zip
python reviewer-only/source/scripts/qc_mf_sixclip.py --experiment "$EXPERIMENT" --output "$NEW_OUTPUT"
```

最后一条仅用于新运行：必须另行取得模型与完整实验runtime配置，修复脱敏路径；不要覆盖本次结果。实际ffmpeg/ffprobe命令、返回码和耗时在reviewer-only/sixclip/commands.json。当前包可核验视频/工程/原始分数，不承诺不配置环境即重跑模型。
"""
    put("commands.md", commands)
    protocol = stage / "study/protocol.md"
    protocol.write_text(protocol.read_text().replace("python source/scripts/", "python reviewer-only/source/scripts/"))
    # 图由真实分数生成，不引入额外结果。
    bars = []
    for i, row in enumerate(sorted(data["rows"], key=lambda x:(x["task"], x["frame_count"]))):
        y = 50 + i*45
        bars.append(f'<text x="20" y="{y+16}">{row["task"]} / {row["frame_count"]} frame</text><rect x="175" y="{y}" width="{max(0,row["clip_cosine_mean"])*900}" height="22" fill="{"#316b9b" if row["frame_count"]==1 else "#bc6a35"}"/><text x="530" y="{y+16}">{row["clip_cosine_mean"]:.6f}</text>')
    put("reviewer-only/sixclip/clip-comparison.svg", '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 680 360"><rect width="680" height="360" fill="white"/><g font-family="sans-serif" font-size="14" fill="#222"><text x="20" y="25">Shared-encoder cosine mean; short-source preliminary</text>'+''.join(bars)+'</g></svg>')
    def archive(directory, output, prefix=""):
        records = []
        with zipfile.ZipFile(output, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            for file in sorted(directory.rglob("*")):
                if file.is_file():
                    name = file.relative_to(directory).as_posix()
                    content = file.read_bytes()
                    record = {"path": name, "size_bytes": len(content), "sha256": sha(content)}
                    if prefix != "participant/":
                        record.update(provenance.get(prefix + name, {}))
                    records.append(record)
                    z.writestr(name, content)
            z.writestr("MANIFEST.json", json.dumps({"files": records, "note": "逐成员hash，清单自身由ZIP整体hash验证"}, ensure_ascii=False, indent=2))
        return {"name": output.name, "size_bytes": output.stat().st_size, "sha256": sha(output.read_bytes()), "members": len(records)+1}
    participant = archive(stage / "participant", e.parent / "QC-MF-001-C-participant-v3.zip", "participant/")
    team = archive(stage, e.parent / "QC-MF-001-C-progress-v3.zip")
    (e / "delivery-v3-archives.json").write_text(json.dumps({"team":team, "participant":participant}, ensure_ascii=False, indent=2))
    print(json.dumps({"team":team, "participant":participant}, ensure_ascii=False))


if __name__ == "__main__":
    main()
