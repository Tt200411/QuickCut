# QuickCut retrieval and rough-cut experiment

This package compares QuickCut's current one-midpoint-frame retrieval with uniformly sampled multi-frame retrieval on the same shot windows, queries, model, and source manifest. It also provides a paired blind-review worksheet for checking whether retrieval gains make a rough cut easier to continue editing.

## 1. Prepare one shared index

Use the same originals and fixed three-second windows throughout the comparison. Five frames per window provides the baseline midpoint plus four additional observations:

```bash
pip install -e '.[ml,ingest]'
python -m quickcut.ingest /path/to/video-01.mp4 /path/to/video-02.mp4 \
  --project-root outputs/retrieval-experiment/index \
  --window 3 --keyframes-per-segment 5
```

For external B-roll, add those sources with `--external /path/to/broll-01.mp4`. The ingestion stage records frame timestamps in the AssetManifest and caches the requested frame count independently. The one-frame arm selects the temporal midpoint from this same five-frame index, so both arms use identical shot boundaries.

## 2. Build the held-out query set

Copy `queries.template.json` and replace its examples. Use 30–50 queries, including scene descriptions and actions that require temporal evidence. Before looking at experiment scores, review every source video and label **all** segments in which the requested scene or action is visibly present. A query can have several `relevant_segment_ids`; a hit at rank 1 or rank 5 counts if any labeled segment appears there.

`source_video_ids` must contain the `content_hash` values of the original videos that contain the labeled positives. Keep train/development and final test videos disjoint by original video. This runner accepts `split: "test"` only. `allowed_origins` should include every positive source origin. Use the segment IDs and content hashes in the generated `asset-manifest.json`.

Scene queries describe a visual state (for example, “a rocky beach seen through a car window”). Action queries require an event or change (for example, “a person places a juice bottle into a shopping basket”). Record uncertain boundaries in a separate annotation note; do not label a partial action as complete unless the study definition says it counts.

## 3. Run the paired retrieval comparison

```bash
python -m quickcut.retrieval_eval \
  --manifest outputs/retrieval-experiment/index/asset-manifest.json \
  --queries examples/retrieval_experiment/queries.json \
  --project-root outputs/retrieval-experiment/index \
  --encoder openclip --multi-frame-count 5 --aggregation max --repeats 3 \
  --output outputs/retrieval-experiment/report.json
```

The evaluator warms the model and the image-feature cache before timing query runs. Reported query latency therefore reflects retrieval against indexed image features; `feature_warmup_ms` separately records the first feature-encoding pass for the evaluation query pool. FFmpeg frame extraction and model download time are outside query latency. The evaluation suppresses transcript, segment-description, and external B-roll tag scores so it isolates image-text retrieval. The report contains Top-1 accuracy, Hit@5, mean and median query latency, results for scene and action queries separately, per-query predictions, and the paired multi-frame minus single-frame deltas.

The default aggregation is the maximum text-image score across sampled frames. This tests whether any sampled moment supports the query. `--aggregation mean` is available as a second, explicitly named setting; do not choose between these using the held-out test results. Run it on a development set if you want to compare aggregation rules.

The evaluator refuses fixture manifests, missing positive labels, cross-video query labels with incorrect source hashes, model errors, and indexes with too few frames. It does not invent queries, labels, or performance results. A production OpenCLIP run requires the model setup described in the QuickCut README.

## 4. Run the paired user review

Recruit 3–5 classmates who have edited video before. Use the same source material and prompt for each participant. Render the baseline and multi-frame rough cuts, label them X/Y, and keep the mapping in a separate facilitator key. Counterbalance which code appears first for each participant/task. Do not show model settings or retrieval metrics until the review is complete.

For each rough cut, record the number of displayed shots, shots kept, shots replaced, and shots retrimmed. Ask the participant to point out each decision and explain why in `decision_notes`. Time from the end of playback until the participant says the draft is ready for continued fine editing. Ask for confidence from 1–5. Keep notes free of names or other identifying details.

Fill one row per participant, task, and blind condition in `user-study-sessions.template.csv`. Both conditions for a participant/task must be present and have presentation orders 1 and 2.

```bash
python -m quickcut.user_study \
  --input outputs/retrieval-experiment/user-study-sessions.csv \
  --optimized-code Y \
  --output outputs/retrieval-experiment/user-study-summary.json
```

The summary reports overall retention rate, replacement and retrim counts, time to ready, confidence, and paired optimized-minus-baseline differences. It is descriptive evidence from a small sample; present participant comments and the sample size alongside it, and do not claim statistical significance.
