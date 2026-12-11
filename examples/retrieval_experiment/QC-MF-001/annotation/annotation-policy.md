# Ground-truth labeling policy

Annotate against every independent source video and every eligible three-second shot window in `segment-index.csv`. A positive means the requested scene or event is visibly supported within that window. For actions, the described change must occur inside the window; a subject or object merely being present is not enough. For scene queries, the described visual state should be clear, not inferred from the video title or source metadata.

Two annotators independently list **all** positive segment IDs for every query. They should not see model predictions or each other's labels. If the exact positive sets differ, a third reviewer adjudicates and records the reason. Do not resolve disagreement by silently taking the union or intersection.

Keep a query only if at least one positive segment is confirmed. The current evaluator measures retrieval among positive queries and does not calculate abstention precision/recall for queries with no match. If none of the seven source videos contains a query, replace the query before freezing the final 40-query dataset, and record the replacement in `annotation-change-log.csv`.

The finalized dataset is created by:

```bash
python -m quickcut.annotation \
  --manifest outputs/experiments/QC-MF-001/index/asset-manifest.json \
  --annotations outputs/experiments/QC-MF-001/annotation/query-annotation-sheet.csv \
  --dataset-id QC-MF-001-heldout-v1 \
  --output outputs/experiments/QC-MF-001/queries.json
```

The finalizer checks two annotations, verifies all segment IDs, enforces the planned 20 scene / 20 action balance, requires adjudicated labels for disagreements, and attaches the source video content hashes from the manifest. The evaluator refuses a dataset unless it carries `annotation_status: "human_verified"`.
