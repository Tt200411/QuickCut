# QC-MF-001 CVPR-style paper draft

- `QC-MF-001-CVPR-draft.pdf`: six-page two-column course paper draft. Generated locally with ReportLab because no LaTeX compiler is installed on this machine.
- `QC-MF-001-CVPR-draft.tex`: portable LaTeX source for Overleaf / CVPR template integration.
- `figures/system_overview.png`: system architecture figure.

The paper condenses Part 1, the B v3 Parts 2–3 report, and the cleaned Part 4. It reports assisted-annotation-set results as the primary preliminary evidence and the AI-adjudicated union as a separate sensitivity analysis. It does not claim independent human ground truth, a five-minute source, GUI round-trip validation, or real user sessions.

Rebuild the PDF and figure with:

```bash
python scripts/build_qc_cvpr_paper.py
```
