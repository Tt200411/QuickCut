# QuickCut 单帧与多帧检索实验

本实验在相同的镜头窗口、素材、查询和视觉模型上，对比当前单张中点帧与均匀采样的多帧检索。再用小规模盲测观察检索改善是否减少粗剪的人工调整。

## 建立共同索引

先安装模型和素材处理依赖，并为每个三秒镜头生成五帧索引：

```bash
pip install -e '.[ml,ingest]'
python -m quickcut.ingest /path/to/video-01.mp4 /path/to/video-02.mp4 \
  --project-root outputs/retrieval-experiment/index \
  --window 3 --keyframes-per-segment 5
```

两个实验组共享该清单和镜头边界。单帧组从五帧中选时间中点，多帧组使用均匀分布的五帧。描述与 ASR 分数在本实验评测中关闭，用来单独测视觉图文检索的变化。

## 准备评测集

复制 `examples/retrieval_experiment/queries.template.json`。准备 30–50 条自然语言查询，覆盖场景和动作。看过原始视频后，预先标注每条查询对应的**全部**相关 `segment_id`；同一动作可有多个片段。查询和正确片段应在跑模型前确定。训练/开发素材与最终测试素材按原始视频分开；命令行评测器只接受 `split: "test"`。

场景查询例如“从车窗看到的岩石海滩”。动作查询例如“把一瓶果汁放进购物篮”。如果动作只出现一部分，按预先写好的标注规则决定是否算命中，并记录时间边界不确定的案例。`source_video_ids` 使用资产清单中的原视频 `content_hash`，`relevant_segment_ids` 填写所有正确片段。

## 运行 A/B

```bash
python -m quickcut.retrieval_eval \
  --manifest outputs/retrieval-experiment/index/asset-manifest.json \
  --queries examples/retrieval_experiment/queries.json \
  --project-root outputs/retrieval-experiment/index \
  --encoder openclip --multi-frame-count 5 --aggregation max --repeats 3 \
  --output outputs/retrieval-experiment/report.json
```

报告含 Top-1 命中率、Hit@5、平均和中位查询耗时，并分别列出场景类和动作类结果。正式查询计时前会先加载模型并建立该评测查询池的图像特征缓存；`feature_warmup_ms` 单独记录这次特征编码成本。查询耗时不含 FFmpeg 抽帧和首次模型下载。默认使用多帧最大分数聚合，可在开发集上另试 `--aggregation mean`；不要依据最终测试集成绩挑选聚合方式。

评测器不生成虚构查询、标签或成绩。若测试集中任何可用镜头少于指定帧数、素材不是正式清单，或模型执行报错，评测器会明确失败，避免把缺失数据算成命中或漏检。

## 用户盲测

邀请 3–5 位有剪辑经验的同学。所有人使用相同原始素材与指令，分别查看基线和多帧粗剪。用 X/Y 代替方案名称，将对应关系另行保管，并在参与者/任务间交替先后顺序。每看完一个版本，记录镜头保留、替换、重新裁切的数量和原因，以及从看完到愿意继续精剪的秒数。可再记录 1–5 的继续精剪信心评分。

每位参与者、每条任务、每种盲码各填 `examples/retrieval_experiment/user-study-sessions.template.csv` 一行。完成后根据单独保管的映射运行：

```bash
python -m quickcut.user_study \
  --input outputs/retrieval-experiment/user-study-sessions.csv \
  --optimized-code Y \
  --output outputs/retrieval-experiment/user-study-summary.json
```

汇总包含镜头保留比例、替换/裁切数量、准备时间和成对差值。样本很小，应作为描述性证据报告参与者数和反馈，不推断统计显著性。
