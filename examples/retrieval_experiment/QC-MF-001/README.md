# QC-MF-001: 单帧与五帧检索对照实验

本目录保存可随 GitHub 代码复用的实验方案、七段原视频的输入清单、40 条候选查询和双人标注表。原片已由仓库的 Git LFS 管理。真实索引、标注结果、模型输出和图表保存在 `outputs/experiments/QC-MF-001/`；每次正式运行使用新的编号（`R01`、`R02`……）。

目前只有实验设置和未标注的候选查询，没有准确率或用户测试成绩。40 条候选查询中的动作描述必须看过完整视频后核验；素材不存在的事件应在冻结测试集前替换，并在变更记录中说明。五帧图文评分覆盖更多时刻，但不验证动作先后顺序。

## 1. 环境与原视频

从仓库根执行，要求 Python 3.10+、FFmpeg 和 ffprobe：

```bash
git lfs pull --include='materials/A-countryside/media/**'
python -m pip install -e '.[ml,ingest,experiments]'
ffmpeg -version
ffprobe -version
```

七段独立视频由 `sources.json` 指定；不含与原片重复的无声 720p 派生版本。来源、许可证、大小和 SHA-256 保存在 `materials/A-countryside/`。模型权重会按 OpenCLIP 配置获取；中文提示词应使用适合中文的模型配置，或在标注前统一确定英文查询。默认 `MobileCLIP-S2/datacompdr` 的查询语言及局限应在报告中记录。

## 2. 生成共享索引与标注图

```bash
python -m quickcut.ingest \
  --sources examples/retrieval_experiment/QC-MF-001/sources.json \
  --project-root outputs/experiments/QC-MF-001/index \
  --window 3 --keyframes-per-segment 5

python -m quickcut.contact_sheets \
  --manifest outputs/experiments/QC-MF-001/index/asset-manifest.json \
  --project-root outputs/experiments/QC-MF-001/index \
  --sources examples/retrieval_experiment/QC-MF-001/sources.json \
  --output-dir outputs/experiments/QC-MF-001/annotation/contact-sheets
```

两个实验组共享候选窗口和原始帧。A 取中点，B 对五帧逐帧打分后取 max。短结尾窗口如果因解码帧数不足而无法提供五张不同帧，会同时从 A/B 中排除并记录 ID；错误配置导致整段视频只抽到一帧时，必须重新索引。检查 `index/.quickcut/run-report.json`：代理转码错误与关键帧错误应分别记录，不能把 `partial` 写成完整成功。

## 3. 双人标注并冻结测试集

```bash
mkdir -p outputs/experiments/QC-MF-001/annotation
cp examples/retrieval_experiment/QC-MF-001/annotation/query-annotation-sheet.csv \
  outputs/experiments/QC-MF-001/annotation/
```

两位同学分别在 CSV 的 `annotator_1_segment_ids` 与 `annotator_2_segment_ids` 填写所有正确片段 ID，以分号分隔。用 contact sheets 对照完整原视频，依照 [标注规则](annotation/annotation-policy.md) 裁决分歧。相关片段可能来自多段视频。场景 20 条、动作 20 条；查询文本、所有正例和排除规则应在查看模型排名前冻结。

```bash
python -m quickcut.annotation \
  --manifest outputs/experiments/QC-MF-001/index/asset-manifest.json \
  --annotations outputs/experiments/QC-MF-001/annotation/query-annotation-sheet.csv \
  --dataset-id QC-MF-001-heldout-v1 \
  --output outputs/experiments/QC-MF-001/queries.json
```

评测器要求 `annotation_status: "human_verified"`。标注工具会检查每个片段 ID、两人意见和裁决；该状态表示输入记录通过检查，不能代替实际人工复核。

## 4. 运行与图表

```bash
mkdir -p outputs/experiments/QC-MF-001/runs/R01
python -m quickcut.retrieval_eval \
  --manifest outputs/experiments/QC-MF-001/index/asset-manifest.json \
  --queries outputs/experiments/QC-MF-001/queries.json \
  --project-root outputs/experiments/QC-MF-001/index \
  --encoder openclip --multi-frame-count 5 --aggregation max --repeats 5 \
  --output outputs/experiments/QC-MF-001/runs/R01/retrieval-evaluation.json

python -m quickcut.retrieval_report \
  --evaluation outputs/experiments/QC-MF-001/runs/R01/retrieval-evaluation.json \
  --output-dir outputs/experiments/QC-MF-001/runs/R01/report
```

输出包括原始 JSON、总体与场景/动作分类 Top-1/Hit@5 图、延迟分布图、成对命中变化图、CSV 数据表和 Markdown 报告。每张图同时保存 PNG、SVG 和 PDF，可直接用于技术报告或矢量编辑。正式计时排除模型加载和预热；预热时间与输入/实现指纹保留在原始结果中。

`protocol.json` 固定了五帧 max 聚合。若改用三帧或 mean 聚合，应使用新的运行编号，并保留新的协议版本。七段乡间视频属于小规模预实验；结果不能支持跨场景泛化或复杂动作顺序识别的结论。多个查询共享视频，报告按共享原视频的查询组计算 bootstrap 区间；只有一个组时区间不可估计。

## 5. 粗剪用户测试

邀请 3–5 位有剪辑经验的同学，用同一素材和指令盲看 X/Y 两版粗剪。交替展示顺序，并单独保管盲码与方案的对应表。记录保留、替换、重新裁切、调整到可继续精剪的秒数、评分和理由：

```bash
cp examples/retrieval_experiment/QC-MF-001/user-study-sessions.template.csv \
  outputs/experiments/QC-MF-001/user-study-sessions.csv
# 完成记录后，按实际对应关系设置 --optimized-code。
python -m quickcut.user_study \
  --input outputs/experiments/QC-MF-001/user-study-sessions.csv \
  --optimized-code Y \
  --output outputs/experiments/QC-MF-001/runs/R01/user-study-summary.json
python -m quickcut.retrieval_report \
  --evaluation outputs/experiments/QC-MF-001/runs/R01/retrieval-evaluation.json \
  --user-study outputs/experiments/QC-MF-001/runs/R01/user-study-summary.json \
  --output-dir outputs/experiments/QC-MF-001/runs/R01/report
```

小样本用户测试只做描述性报告，并附参与者数、任务数和原始反馈。替换与重新裁切的镜头可以重叠，其相加值是操作次数，不是不同镜头数。
