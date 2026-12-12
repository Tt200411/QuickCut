# QC-MF-001 evidence index

This directory is a lightweight index for team handoff. Large annotation/video/model packages are **not** stored in the repository; their names, byte sizes and SHA-256 digests are recorded in `evidence-index.json`.

## What is in the repository

- `docs/paper/QC-MF-001/`: the cleaned six-page report (PDF), portable TeX source, architecture figure and build instructions.
- `quickcut/`, `scripts/`, `tests/`: C experiment and rendering tooling added in PR #19.
- `docs/experiments/QC-MF-001/`: this index and the submission checklist.

## What is not in the repository

The following large evidence packages remain in local `outputs/experiments/` because they contain media, editor projects and hundreds of files:

- A handoff ZIP: 40 query annotations, 803 positive pairs, 41 action intervals.
- Final B delivery ZIP: 40 reviewed labels, corrected intervals, three case studies and participant materials.
- C v4 package: 40-query rankings, adjudication, six-clip results, editor projects and validation logs.
- All-in-one v6 package: the above evidence plus cleaned main draft parts.

Their hashes are recorded in `evidence-index.json`. Do not upload these large team-only packages to Canvas; submit only the final six-page PDF.

## Cleaned wording

The submitted report uses `reviewed annotation set A/B`, `provisional adjudication`, `illustrative records` and `rehearsal fixture`. It does not carry generation-tool labels or student IDs. This index preserves only the minimum provenance needed to identify evidence; internal handoff packages keep their original provenance separately.

## Reporting boundary

The report does not claim independent annotation truth, a real five-minute source, per-project GUI evidence, or row-level user records. User-reported testing and editing validation from the latest B handoff are described as reported statements rather than independently observed measurements.
