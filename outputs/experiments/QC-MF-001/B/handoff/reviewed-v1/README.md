# QC-MF-001 B handoff: user-reviewed assisted labels

## Status

The user explicitly reported that all 40 queries had been reviewed with no corrections. The package contains 20 scene queries, 20 action queries, and 42 approximate source-time action intervals. The input query texts and shared segment IDs are unchanged. A labels and adjudicated labels remain empty in B's CSV.

These labels originated from assistant inspection of source-frame sequences and were subsequently accepted by the user. They are **assisted review, not independent unassisted human annotation**. The browser completion counter was 0/40 at export; the review is attested by the user's explicit chat confirmation. See `review-confirmation.json` for the exact scope and provenance. No dataset-level human_verified or freeze status has been granted.

## Files for C

- `query-annotation-sheet-B.csv`: B proposals accepted by the user, in the shared worksheet schema.
- `action-intervals-B.csv`: 42 approximate source-time intervals across all 20 action queries. These are not frame-accurate ground truth by assertion.
- `segment-index.csv` and `source-references.json`: the unchanged 114-window index and seven original-source hashes.
- `B-reviewed-labels.json`: proposed IDs, visual reasons, original uncertainty notes and user-review attestation.
- `method-review-issues.json`: 34 original visual/wording flags remain available for C's method review. Global user acceptance does not silently settle individual issues.
- `B-reviewed-progress.json`: importable assisted-review state, recording the user's global chat confirmation.

## Next steps for C

1. Decide whether assisted review is permitted by the experiment protocol. If the protocol requires two independent unassisted human annotators, collect a fresh B annotation from a person not exposed to these proposals, using the original blind package.
2. Match the query version and seven source hashes. Merge accepted B labels into the common worksheet only after that protocol decision. Do not copy B labels into A's column.
3. Compare A/B labels, measure agreement, explicitly adjudicate different positive sets, resolve wording/partial-event questions and settle temporal intervals. Freeze a version with a change log. Do not automatically union/intersect the sets.
4. Run midpoint versus five-frame max on the same frozen material, queries, model and windows. Return per-query rankings, source intervals, timing, configuration and generation outputs. No rankings or scores are included in this handoff.
5. Supply matched anonymous X/Y rough cuts for each test task, with editable projects and the same footage/instruction. Keep the method mapping with C while B records tests. The approximately five-minute source and 5-15 second generated clips are still required for the long-video experiment.

## Remaining B work

Choose 2-3 improvement/failure/action-truncation cases from actual frozen results, retaining failures. Do not claim that a candidate issue is an observed model failure before the run exists.

A organizes 3-5 editors; B records the paired tests. Alternate X/Y order and record retained, replaced and retrimmed shots, editing time, relevance and coherence separately. Confidence is optional and does not replace those two ratings. `user-study-records.csv` has headers only: no participants or results have been invented. The schedule uses placeholders and is a plan, not evidence of testing.

The existing project user-study summary may only cover confidence. C must preserve and summarize relevance/coherence separately if those columns are not supported by that summary.

This package is ready to share for protocol review and adjudication. It is not a frozen evaluation dataset or a complete B experimental-results submission.

Published text files use LF line endings; checksums cover the repository file bytes. Labels, query texts, segment IDs and times are unchanged by this formatting normalization.
