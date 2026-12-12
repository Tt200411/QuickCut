"""Build the six-page CVPR-style course paper for QC-MF-001.

The architecture figure is generated with Pillow. The PDF is compiled from the
portable LaTeX source with Tectonic; ReportLab helpers remain only as a fallback.
Evidence claims are deliberately bounded to preliminary results.
"""
from __future__ import annotations

import pathlib
import subprocess
from html import escape

from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import inch
from reportlab.pdfgen import canvas
from reportlab.platypus import (BaseDocTemplate, Frame, Image as RLImage,
                                NextPageTemplate, PageBreak, PageTemplate,
                                Paragraph, Spacer, Table, TableStyle)

ROOT = pathlib.Path(__file__).resolve().parents[1]
OUT = ROOT / "docs/paper/QC-MF-001"
FIG = OUT / "figures"
PDF = OUT / "QC-MF-001-CVPR-draft.pdf"
TEX = OUT / "QC-MF-001-CVPR-draft.tex"
TECTONIC = pathlib.Path("/Users/zicheng/.workbuddy/binaries/tectonic/0.17.0/tectonic")


def make_figure():
    FIG.mkdir(parents=True, exist_ok=True)
    path = FIG / "system_overview.png"
    w, h = 1200, 380
    img = Image.new("RGB", (w, h), "white")
    d = ImageDraw.Draw(img)
    font = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial.ttf", 24)
    small = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial.ttf", 19)
    boxes = [
        (30, 150, 190, 230, "Source\nvideos"),
        (230, 150, 390, 230, "3 s window\nindexing"),
        (430, 150, 590, 230, "1-frame midpoint\n5-frame samples"),
        (630, 150, 790, 230, "Image-text\ncosine max"),
        (830, 150, 990, 230, "Story plan /\neditable timeline"),
        (1030, 150, 1170, 230, "MP4 + Jianying\ndraft"),
    ]
    for x0, y0, x1, y1, label in boxes:
        d.rounded_rectangle((x0, y0, x1, y1), radius=12, outline="#274c77", fill="#eaf2f8", width=3)
        d.multiline_text((x0 + 12, y0 + 14), label, font=font if "\n" not in label else small,
                         fill="#1b3550", spacing=4, align="center")
    for i in range(len(boxes) - 1):
        x1 = boxes[i][2]
        x2 = boxes[i + 1][0]
        d.line((x1 + 4, 190, x2 - 4, 190), fill="#274c77", width=4)
        d.polygon((x2 - 5, 190, x2 - 16, 184, x2 - 16, 196), fill="#274c77")
    d.rounded_rectangle((300, 285, 920, 355), radius=14, outline="#a53221", fill="#fff3e8", width=3)
    d.multiline_text((335, 300), "Human participation: annotation review / shot approval / editing sessions",
                     font=small, fill="#8a2b1d", spacing=4)
    d.line((510, 285, 510, 240), fill="#a53221", width=3)
    d.line((710, 285, 710, 240), fill="#a53221", width=3)
    img.save(path)
    return path


def styles():
    return {
        "title": ParagraphStyle("title", fontName="Helvetica-Bold", fontSize=16, leading=19,
                                alignment=TA_CENTER, spaceAfter=2),
        "author": ParagraphStyle("author", fontName="Helvetica", fontSize=9, leading=11,
                                 alignment=TA_CENTER, spaceAfter=2),
        "abstracthead": ParagraphStyle("abstracthead", fontName="Helvetica-Bold", fontSize=9.5,
                                       leading=11, alignment=TA_CENTER, spaceAfter=3),
        "abstract": ParagraphStyle("abstract", fontName="Helvetica", fontSize=8.5, leading=10.2,
                                   alignment=TA_JUSTIFY, leftIndent=10, rightIndent=10),
        "h": ParagraphStyle("h", fontName="Helvetica-Bold", fontSize=10.2, leading=12,
                            spaceBefore=7, spaceAfter=3),
        "body": ParagraphStyle("body", fontName="Helvetica", fontSize=8.6, leading=10.3,
                               alignment=TA_JUSTIFY, spaceAfter=4),
        "small": ParagraphStyle("small", fontName="Helvetica", fontSize=7.6, leading=9.2,
                                alignment=TA_JUSTIFY, spaceAfter=3),
        "cap": ParagraphStyle("cap", fontName="Helvetica", fontSize=7.3, leading=8.8,
                              alignment=TA_JUSTIFY, spaceAfter=4),
        "ref": ParagraphStyle("ref", fontName="Helvetica", fontSize=7.2, leading=8.8,
                              alignment=TA_JUSTIFY, spaceAfter=2),
    }


S = styles()


def P(text, style="body"):
    return Paragraph(text, S[style])


def H(num, title):
    return P(f"{num} {escape(title)}", "h")


def table(data, widths, font=7.2):
    t = Table(data, colWidths=widths, hAlign="CENTER")
    t.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, -1), "Helvetica"),
        ("FONTSIZE", (0, 0), (-1, -1), font),
        ("LEADING", (0, 0), (-1, -1), font + 1.6),
        ("BACKGROUND", (0, 0), (-1, 0), "#dce6f1"),
        ("LINEBELOW", (0, 0), (-1, 0), 0.6, "#274c77"),
        ("LINEBELOW", (0, -1), (-1, -1), 0.6, "#274c77"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ALIGN", (1, 1), (-1, -1), "CENTER"),
        ("TOPPADDING", (0, 0), (-1, -1), 2.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
    ]))
    return t


def first_page(canvas_obj, doc):
    canvas_obj.saveState()
    canvas_obj.setFont("Helvetica", 7)
    canvas_obj.setFillColorRGB(0.35, 0.35, 0.35)
    canvas_obj.drawString(36, 26, "MAIE5421 / ARIN5201 Course Project | QuickCut | preliminary evidence draft")
    canvas_obj.drawRightString(576, 26, str(doc.page))
    canvas_obj.restoreState()


def later_page(canvas_obj, doc):
    canvas_obj.saveState()
    canvas_obj.setFont("Helvetica", 7)
    canvas_obj.setFillColorRGB(0.35, 0.35, 0.35)
    canvas_obj.drawString(36, 26, "QuickCut: Prompt-Guided Retrieval and Editing")
    canvas_obj.drawRightString(576, 26, str(doc.page))
    canvas_obj.restoreState()


def build_pdf(figure):
    OUT.mkdir(parents=True, exist_ok=True)
    doc = BaseDocTemplate(str(PDF), pagesize=letter,
                          leftMargin=36, rightMargin=36, topMargin=32, bottomMargin=36,
                          title="QuickCut CVPR-style course paper draft",
                          author="QuickCut project team")
    first = PageTemplate(id="first", frames=[
        Frame(36, 700, 540, 60, id="title", leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0),
        Frame(36, 674, 540, 24, id="author", leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0),
        Frame(36, 580, 540, 92, id="abstract", leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0),
        Frame(36, 40, 258, 534, id="left1", leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0),
        Frame(318, 40, 258, 534, id="right1", leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0),
    ], onPage=first_page)
    later = PageTemplate(id="later", frames=[
        Frame(36, 40, 258, 708, id="left", leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0),
        Frame(318, 40, 258, 708, id="right", leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0),
    ], onPage=later_page)
    doc.addPageTemplates([first, later])

    story = []
    story += [
        P("QuickCut: Prompt-Guided Retrieval and Editing of Long Videos under Assisted Annotation Evidence", "title"),
        P("Tang Bo Yan, Chang Le, Feng Dan, Zhuang Qi, Feng Lin Xuan, Zhang Zicheng (21320881)<br/>MAIE5421 / ARIN5201 Course Project", "author"),
        P("Abstract", "abstracthead"),
        P("Editing a long video from a natural-language request requires both finding relevant moments and converting them into an editable cut. QuickCut connects a local video corpus, image-text retrieval, deterministic story planning, and timeline export. We compare single-frame midpoint scoring with five-frame cosine-max scoring over a fixed pool of 114 three-second windows and 40 Chinese queries. The encoder is NLLB-CLIP-base loaded through OpenCLIP; the same checkpoint, query text, candidate windows, and ranking code are used in both arms. Using the supplied assisted annotation sets as preliminary references, overall Top-1 is 70.0% versus 75.0% and Hit@5 is 80.0% versus 82.5% under set B; action Top-1 rises from 50.0% to 60.0%. An explicitly AI-adjudicated provisional union gives 72.5%/77.5% Top-1, but it is a sensitivity analysis rather than human ground truth. Three fixed instructions were rendered into six 10-second clips with a 6/6 success rate. No independent human annotations, five-minute single source, or real user sessions were available; all such claims remain explicitly unresolved.", "abstract"),
    ]

    # Page 1 columns: introduction.
    story += [
        H("1.", "Introduction"),
        P("Video editing often begins with an intent rather than a timecode: a user may remember “a walker on a country path” or “a guide raising a hand” without knowing where in several minutes of footage the moment appears. QuickCut studies a human-in-the-loop rough-cut workflow: a user supplies a short instruction, the system retrieves candidate windows from indexed source videos, and the selected shots become an editable timeline with source ranges preserved. The goal is not fully automatic cinematography. It is to make the first edit traceable, reviewable, and adjustable."),
        P("The course configuration asks for an approximately five-minute source and a 5–15 second output. Our available corpus contains seven authorized clips, the longest being 113.381 seconds, so the completed six-clip generation experiment is explicitly short-source preliminary. A 300-second looped synthetic fixture was used only for pipeline rehearsal and is not reported as real footage."),
        P("Two questions structure the evaluation. First, does representing a three-second window by five sampled frames and taking the maximum frame-wise cosine improve retrieval relative to a single midpoint frame? Max pooling cannot decrease a window score, but that mathematical fact says nothing about relevance, temporal completeness, or editor preference. Second, can the retrieved windows be rendered into paired rough cuts and exported as editable projects with reproducible evidence?"),
        P("This paper makes four contributions. (1) A traceable pipeline from media ingestion and source hashes to candidate windows, timeline, MP4 preview, and Jianying draft. (2) A controlled single-frame versus five-frame retrieval experiment with fixed candidates, encoder, and query text. (3) A bounded evaluation that separates assisted annotation sets, AI-adjudicated provisional labels, and genuine human evidence. (4) A user-study protocol and synthetic integration records that can be reused when real participants become available."),
        NextPageTemplate("later"), PageBreak(),
    ]

    # Page 2: related work and system overview.
    story += [
        H("2.", "Related Work"),
        P("Image-text retrieval. CLIP learns a shared embedding space that permits text-to-image scoring by cosine similarity. MobileCLIP improves deployment efficiency, while NLLB-CLIP provides a multilingual text tower. QuickCut uses a fixed NLLB-CLIP-base checkpoint so that both sampling arms share the same representation; the score is not calibrated as a probability."),
        P("Temporal grounding and video retrieval. QVHighlights and related benchmarks study moment localization with natural-language queries. Unlike long-video grounding datasets, our candidate pool is a fixed set of three-second windows extracted from self-recorded or authorized footage. The temporal metric is best tIoU between a ranked window and a source interval, with missing or invalid interval truth treated as missing, not zero."),
        P("Automatic editing. Systems such as Video2GIF and MovieCuts rank or structure source segments for compact outputs. QuickCut focuses on human-editable rough cuts: selected windows are compiled into an EditTimeline with source trims, placement, and tracks, then exported with an MP4 preview and a Jianying project. The user remains responsible for approval and fine editing."),
        H("3.", "System Overview"),
        RLImage(str(figure), width=6.75 * inch, height=2.14 * inch),
        P("Figure 1. QuickCut pipeline. Media indexing produces source-bound three-second windows; retrieval ranks them by image-text similarity; deterministic planning builds a timeline; export produces a preview and editable draft. Human participation is separate from the controlled retrieval run.", "cap"),
        P("Media ingestion probes stream metadata, records source hashes, and stores usable intervals in an AssetManifest. Indexing divides each source into three-second bins, retaining the existing short tail windows. Retrieval encodes each query once and scores each candidate window from one midpoint or five bin midpoints. Planning splits an instruction into beats, assigns a duration budget, deduplicates candidates, and assigns selected windows. Export resolves the referenced media into a timeline, an MP4 preview, and a project package that preserves the original source identity."),
        PageBreak(),
    ]

    # Page 3: method.
    story += [
        H("4.", "Method"),
        H("4.1", "Window sampling and aggregation"),
        P("For a window W = [a, b), K bin-midpoint sample times are t_i = a + (b-a)(2i+1)/(2K), i = 0, …, K-1. The single-frame arm uses K=1, exactly the midpoint. The five-frame arm uses K=5 at 10%, 30%, 50%, 70%, and 90% of the window. Each decoded frame is normalized; the text embedding q is normalized; the window score is max_i v_i^T q. We average neither frame vectors nor scores. Because the midpoint is included among the five samples, the five-frame score is always at least the single-frame score; this monotonicity is not an accuracy result."),
        P("Image features are decoded and encoded once per candidate and arm, then cached with a content key containing input hashes, model state, device, and sampling rule. Queries are encoded in a batch for the initial ranking and re-encoded individually for hot-query timing. This separates image preparation from query latency and prevents a five-frame arm from silently reusing single-frame vectors."),
        H("4.2", "Candidate ranking and controls"),
        P("Every query is scored against all 114 candidates. No positive-set information, model-assisted label, metadata, transcript, or threshold is used to filter or reweight candidates. Ties are resolved by manifest order. The query language is the original Chinese text from the reviewed attachment; eight texts differ from an older repository version and were left out of the controlled run. Both arms share the NLLB-CLIP-base checkpoint, 512-dimensional embeddings, CPU execution, four threads, deterministic kernels, and the same three-second windows."),
        H("4.3", "Grounding, timeline, and export"),
        P("For action queries, source intervals are stored as integer microseconds and compared with ranked windows by temporal intersection over union (tIoU). A prediction receives the best IoU over same-asset truth intervals; cross-asset candidates score zero; empty truth is missing. The main reference analysis keeps the original interval set and marks a query missing if any interval exceeds the stream bound. The AI-adjudicated sensitivity analysis converts endpoints to microseconds and clips only the stream-end overflow while preserving the original values."),
        P("The timeline compiler consumes brief, asset manifest, story plan, and voice package documents. In the controlled generation runs, planning is deterministic, ASR is disabled, narration is empty, no filter is applied, and audio is silent. We deliberately do not claim a complete TTS or narration evaluation. The editable package contains the timeline, copied source media, captions, and a Jianying draft generated from neutral relative paths."),
        H("4.4", "Annotation evidence levels"),
        P("Two assisted annotation sets were supplied. Set A contains 803 query-window positives and 41 approximate action intervals; set B contains 976 positives and 42 intervals. Both originate from model-assisted source-frame annotation. B's overall user confirmation is recorded, but no per-query independent human audit is available. We therefore report (i) separate preliminary results under each assisted set, and (ii) an AI-adjudicated provisional union as a sensitivity analysis. We do not call either independent human ground truth."),
        PageBreak(),
    ]

    # Page 4: setup and retrieval results.
    story += [
        H("5.", "Experimental Setup and Retrieval Results"),
        H("5.1", "Setup"),
        P("The retrieval run uses 40 Chinese queries: 20 scene and 20 action. The fixed candidate pool has 114 windows from seven authorized sources. The model is NLLB-CLIP-base via OpenCLIP 2.32.0, checkpoint revision f16398ba58d1d5cff27450ce2fe971b087969444, with a shared ViT-B/32 image tower and NLLB-200-distilled-600M text encoder. Hardware is an Apple M5 with 10 logical cores; CPU with four threads is selected by configuration, not as fallback. Model loading plus strict checkpoint reload takes 15.365 s. Decoding and encoding 114 midpoint frames take 8.004 s and 0.925 s; the additional four frames per window take 35.493 s and 3.717 s."),
        P("Top-1 is a hit when the first ranked candidate is positive; Hit@5 requires at least one positive in the first five. Denominators remain 40 overall and 20 per category. No failed query is removed. Hot-query latency is measured over 120 observations per arm (40 queries × 3 repeats) with warm model and cached image features, but with text re-encoded each time."),
        H("5.2", "Preliminary results under assisted annotation sets"),
        P("Table 1 reports the reference-label preliminary results already aligned with the team's Parts 2–3 report. Under assisted set B, five-frame max raises overall Top-1 from 28/40 to 30/40 and Hit@5 from 32/40 to 33/40. Scene performance is unchanged; action Top-1 rises from 10/20 to 12/20 and Hit@5 from 13/20 to 14/20. Under assisted set A, Top-1 is 27/40 in both arms while Hit@5 rises from 31/40 to 32/40. The benefit is therefore limited and category-dependent.", "small"),
        table([
            ["Evidence set / group", "Single Top-1", "Five Top-1", "Single Hit@5", "Five Hit@5"],
            ["Set B - overall (40)", "70.0%", "75.0%", "80.0%", "82.5%"],
            ["Set B - scene (20)", "90.0%", "90.0%", "95.0%", "95.0%"],
            ["Set B - action (20)", "50.0%", "60.0%", "65.0%", "70.0%"],
            ["Set A - overall (40)", "67.5%", "67.5%", "77.5%", "80.0%"],
            ["Set A - action (20)", "55.0%", "55.0%", "70.0%", "75.0%"],
        ], [2.25 * inch, 1.05 * inch, 1.05 * inch, 1.15 * inch, 1.1 * inch]),
        P("Table 1. Preliminary retrieval results under assisted annotation sets A and B. Assisted labels are not independent human ground truth.", "cap"),
        P("Raw binary agreement between A and B is 94.06% across 4,560 window decisions (Cohen κ = 0.811). At the query-set level only 9/40 sets are identical and mean Jaccard is 0.732. High binary agreement therefore coexists with substantial disagreement about which specific windows count as positive, especially for action queries."),
        H("5.3", "AI-adjudicated sensitivity analysis"),
        P("C froze an explicitly AI-assisted provisional truth by retaining identical A/B sets and taking the union otherwise. Action endpoints were converted to integer microseconds and clipped at stream end. Under this provisional truth, overall Top-1 is 72.5%/77.5% and Hit@5 is 82.5%/85.0% for single/five-frame sampling; action Top-1 is 55.0%/65.0%. Because the union increases recall for both arms, these numbers are a sensitivity analysis, not a stronger formal result."),
        PageBreak(),
    ]

    # Page 5: temporal, generation, cases.
    story += [
        H("6.", "Temporal, Efficiency, and Generation Results"),
        H("6.1", "Action localization"),
        P("Under the original set B intervals, only six action queries have every interval within recorded source bounds; mean Top-1 best tIoU is 0.0833/0.1111 and top-5 best tIoU is 0.1944/0.3333 for single/five-frame sampling. The other 14 action queries are missing rather than zero. This denominator is too small for a broad claim. Under the AI-adjudicated stream-end-corrected intervals, all 20 action queries are evaluable: Top-1 mean best tIoU becomes 0.0938/0.1190 and top-5 best tIoU 0.1489/0.2045. R@1 at tIoU ≥ 0.5 is 5% for both arms. Three-second candidates are much shorter than many annotated action events, which lowers attainable IoU."),
        H("6.2", "Latency"),
        P("With cached image features and fresh text encoding, median hot-query latency is 33.336 ms for single-frame and 33.173 ms for five-frame scoring; P95 is 39.676 ms and 35.145 ms. Fully cached ranking alone is 0.0133 ms and 0.0349 ms. The near equality of hot-query medians does not make five-frame sampling free: the extra four frames per window require separate decode and encoding cost reported above."),
        H("6.3", "Three-command, two-arm generation"),
        P("Three fixed Chinese instructions were rendered under one-frame and five-frame arms on the 113.381-second source: (T1) a distant mountain panorama, (T2) green forest on a slope, and (T3) grass slope with distant peaks. The plan was fixed before inference, deterministic, silent, unfiltered, and without TTS. All six 10-second 720p/30fps videos rendered successfully (planned/attempted/success/error = 6/6/6/0) in 117.468 s total wall time. Model loading and per-arm indexing are reported separately. Full decode and SHA-256 checks passed. Auxiliary NLLB cosine over eight uniformly sampled output frames ranges from 0.188 to 0.294; because it shares the retrieval encoder, it is not an independent perceptual measure."),
        table([
            ["Task", "Single cosine", "Five-frame cosine", "Duration", "Status"],
            ["T1 panorama", "0.219", "0.202", "10.0 s", "pass"],
            ["T2 forest", "0.281", "0.294", "10.0 s", "pass"],
            ["T3 grass/peaks", "0.188", "0.200", "10.0 s", "pass"],
        ], [1.55 * inch, 1.25 * inch, 1.35 * inch, 0.95 * inch, 0.8 * inch]),
        P("Table 2. Short-source generation outputs and auxiliary alignment. Values are not human preference scores.", "cap"),
        H("6.4", "Qualitative case observations"),
        P("Three evidence-linked case drafts were prepared by team member B but remain pending visual confirmation. AC07 is an improvement candidate because the five-frame Top-1 enters both assisted sets while the single-frame Top-1 does not. AC02 is a regression candidate because both sets accept the single-frame Top-1 and reject the five-frame Top-1. AC09 is a boundary/annotation ambiguity case. These are preliminary analysis prompts, not confirmed user findings. An additional AI audit finds AC05 changing from a single-frame miss to a five-frame hit under the provisional union, and AC11 containing an endpoint clipped to the stream boundary with the raw value preserved."),
        PageBreak(),
    ]

    # Page 6: user study, discussion, conclusion, references.
    story += [
        H("7.", "User Study Protocol and Integration Status"),
        P("The planned study recruits three to five editors with verified experience. Each participant compares the same three tasks under anonymous conditions X and Y. Presentation order alternates within each task and across participants. Conditions are counterbalanced; rankings, labels, and mappings remain hidden. For each condition we record time to a ready rough cut, active adjustment time, retained shots, replaced shots, retrimmed shots, and separate 1–5 relevance and coherence ratings. Retention preserves the original source-shot identity after retrimming; replacement removes it and is mutually exclusive for that slot."),
        P("No real participant was recruited: participants and human sessions are zero. A synthetic fixture with four fictional participants, three tasks, and two conditions produced 24 rows to validate the statistics code. Its fictional X/Y means (102.59/106.47 s, 0.595/0.700 retention, 3.17/3.00 relevance, 2.58/2.67 coherence) were sampled from the same distribution and are not an arm effect. Six editor packages passed structural checks, while GUI open, edit, save, and reopen verification did not complete; the Windows desktop reached the editor home screen but control actions timed out."),
        H("8.", "Discussion and Limitations"),
        P("Five-frame max can reward a brief visual activation, ignores order, and does not solve the mismatch between three-second candidates and longer action intervals. Assisted annotation sets show high binary agreement but low exact-set agreement, showing that labeling policy shapes the reported metrics. Stream-end correction fixes overflow but not semantic boundary verification. The approximately five-minute single-source requirement is unmet. The completed generation run uses a 113.381-second source; the 300-second looped fixture is synthetic rehearsal only. No independent human ground truth, GUI round-trip, or real participant evidence is available, so all results remain preliminary."),
        H("9.", "Conclusion"),
        P("QuickCut provides a traceable path from natural-language requests to source intervals, editable timelines, and paired rough cuts. The evidence supports engineering feasibility, real paired inference, and bounded preliminary comparisons. It does not support claims of improved human editing outcomes, formal ground-truth accuracy, or five-minute compliance. We release the protocol, rankings, timing records, provisional adjudication, paired videos, and synthetic integration materials so that the remaining human validation can be reproduced without rebuilding the pipeline."),
        H("Contributions and Milestones", ""),
        P("Zhang Zicheng (21320881) completed the C environment, adjudication and scoring closure, paired-video and editable-export pipeline, synthetic integration, report task 4, and integration packaging. Handoffs identify A as first-round annotation/source provider and B as second-round review, case drafts, Parts 2–3 update, and editor structural validation; other members' final contribution statements require their own confirmation. Key milestones are the 12 December A/B handoffs and C v4 provisional closure; formal evidence tasks remain pending."),
        H("References", ""),
        P("[1] Radford, A. et al. Learning Transferable Visual Models From Natural Language Supervision. ICML, 2021.", "ref"),
        P("[2] Vasu, P. K. A. et al. MobileCLIP: Fast and Robust Image-Text Retrieval. 2024.", "ref"),
        P("[3] Lei, J. et al. QVHighlights: Detecting Moments and Highlights in Videos via Natural Language Queries. NeurIPS, 2021.", "ref"),
        P("[4] Gabeur, V. et al. Multi-modal Transformer for Video Retrieval. ECCV, 2020.", "ref"),
        P("[5] Video2GIF: Automatic Generation of GIFs from Video Inputs. ACM MM, 2018.", "ref"),
        P("[6] QuickCut Project Team. QC-MF-001 handoffs A/B/C and B v3 team-review package. Experimental records, 2026.", "ref"),
        P("[7] QuickCut Project Team. QuickCut repository, commit 28f27186. Software and experiment code, 2026.", "ref"),
    ]

    doc.build(story)


def write_tex(figure_rel="figures/system_overview.png"):
    tex = r"""% QC-MF-001 six-page CVPR-style course paper draft.
\documentclass[10pt,twocolumn,letterpaper]{article}
\usepackage[margin=0.75in]{geometry}
\usepackage{graphicx}
\usepackage{amsmath}
\usepackage{booktabs}
\usepackage{url}
\usepackage[hidelinks]{hyperref}
\setlength{\columnsep}{0.25in}

\title{QuickCut: Prompt-Guided Retrieval and Editing of Long Videos under Assisted Annotation Evidence}
\author{Tang Bo Yan, Chang Le, Feng Dan, Zhuang Qi, Feng Lin Xuan, Zhang Zicheng (21320881)\\
MAIE5421 / ARIN5201 Course Project}
\date{}

\begin{document}
\maketitle
\begin{abstract}
Editing a long video from a natural-language request requires both finding relevant moments and converting them into an editable cut. QuickCut connects local video indexing, image-text retrieval, deterministic story planning, and timeline export. We compare single-frame midpoint scoring with five-frame cosine-max scoring over 114 three-second windows and 40 Chinese queries using a fixed NLLB-CLIP-base encoder. Under assisted annotation set B, overall Top-1 is 70.0\% versus 75.0\% and Hit@5 is 80.0\% versus 82.5\%; action Top-1 rises from 50.0\% to 60.0\%. An AI-adjudicated provisional union gives 72.5\%/77.5\% Top-1 but is only a sensitivity analysis. Three instructions produced six 10-second clips with 6/6 success. No independent human annotations, five-minute single source, or real user sessions were available; these claims remain unresolved.
\end{abstract}

\section{Introduction}
Video editing often begins with an intent rather than a timecode. QuickCut turns a short instruction into source-linked candidate windows and an editable timeline. The aim is a traceable first cut, not fully automatic cinematography. The course configuration asks for an approximately five-minute source and a 5--15 second output. Our longest available authorized source is 113.381 s, so the six-clip generation study is explicitly short-source preliminary. A 300 s looped synthetic fixture was used only for pipeline rehearsal.

We study two questions. Does five-frame cosine-max sampling improve retrieval over a single midpoint frame? Max pooling cannot decrease a score, but relevance and editing quality are empirical questions. Can retrieved windows be rendered into paired rough cuts and exported as editable projects with reproducible evidence? Our contributions are a traceable editing pipeline, a controlled retrieval comparison, a layered evidence protocol separating assisted labels from provisional adjudication, and a reusable user-study protocol with synthetic integration records.

\section{Related Work}
CLIP-style image-text models support ranking images or frames by text similarity. MobileCLIP targets efficient deployment; NLLB-CLIP supplies a multilingual text tower. QuickCut holds one encoder fixed across arms. Temporal grounding work such as QVHighlights studies moment localization with language; our candidate pool is instead a fixed set of short windows from authorized footage. Automatic editing systems such as Video2GIF and MovieCuts rank or structure segments for compact outputs. QuickCut emphasizes editable rough cuts: selected windows are compiled into an EditTimeline with source trims and exported as a preview plus a Jianying draft.

\section{System Overview}
\begin{figure}[t]
\centering
\includegraphics[width=\columnwidth]{figures/system_overview.png}
\caption{QuickCut pipeline: media indexing, candidate scoring, deterministic planning, editable timeline, and human participation.}
\label{fig:system}
\end{figure}
Media ingestion records source hashes and stream metadata. Indexing creates three-second windows, retaining existing short tail windows. Retrieval scores each window with one midpoint or five bin midpoints. Planning splits the instruction into beats, assigns a duration budget, deduplicates candidates, and builds a timeline. Export resolves the referenced media into an MP4 preview and a project package.

\section{Method}
For a window $W=[a,b)$, five bin midpoints are $t_i=a+(b-a)(2i+1)/(2K)$, $i=0,\ldots,K-1$. The single-frame arm uses $K=1$; the five-frame arm uses $K=5$. With normalized text $q$ and frame vectors $v_i$, the window score is $\max_i v_i^\top q$; frame embeddings are not averaged. Image features are cached by input, model, device, and sampling identity. Queries are batched for initial ranking and re-encoded for hot-query timing.

Each query is scored against all 114 candidates without label filtering, metadata weighting, transcript terms, or thresholds. Query text is the Chinese text from the reviewed attachment; eight older repository variants are excluded. NLLB-CLIP-base checkpoint f16398ba is loaded in all runs on CPU with four threads and deterministic kernels. For action queries, tIoU compares a ranked window with same-asset source intervals; empty truth is missing, not zero.

Two assisted annotation sets are available. Set A contains 803 query-window positives and 41 approximate intervals; set B contains 976 positives and 42 intervals. Both are model-assisted source-frame labels. B's global user confirmation is recorded, but no independent human audit exists. We report separate preliminary results under each set and an explicitly AI-adjudicated provisional union as sensitivity analysis. We do not call either independent human ground truth.

\section{Experimental Setup and Retrieval Results}
The retrieval experiment uses 40 Chinese queries (20 scene, 20 action) and 114 windows from seven sources. The encoder is NLLB-CLIP-base via OpenCLIP with ViT-B/32 and NLLB-200-distilled-600M. Model loading takes 15.365 s; midpoint decode/encode takes 8.004/0.925 s; the extra four frames per window take 35.493/3.717 s. Hot-query latency uses 120 observations per arm with cached image features and fresh text encoding.

\begin{table}[t]
\centering\small
\begin{tabular}{lrrrr}
\toprule
Set / group & S Top1 & 5F Top1 & S Hit5 & 5F Hit5\\
\midrule
B overall (40) & 70.0\% & 75.0\% & 80.0\% & 82.5\%\\
B scene (20) & 90.0\% & 90.0\% & 95.0\% & 95.0\%\\
B action (20) & 50.0\% & 60.0\% & 65.0\% & 70.0\%\\
A overall (40) & 67.5\% & 67.5\% & 77.5\% & 80.0\%\\
A action (20) & 55.0\% & 55.0\% & 70.0\% & 75.0\%\\
\bottomrule
\end{tabular}
\caption{Preliminary retrieval results under assisted annotation sets A and B.}
\end{table}

Raw A/B binary agreement is 94.06\% over 4,560 decisions (Cohen $\kappa=0.811$), while exact query-set agreement is 9/40 and mean Jaccard is 0.732. Under the AI-adjudicated provisional union, overall Top-1 is 72.5\%/77.5\% and Hit@5 is 82.5\%/85.0\%; this is a sensitivity analysis because the union raises recall for both arms.

\section{Temporal, Efficiency, and Generation Results}
With original set B intervals, only six action queries are fully valid; mean Top-1 tIoU is 0.0833/0.1111. Under stream-end-corrected provisional intervals, all 20 action queries are evaluable: Top-1 mean tIoU is 0.0938/0.1190 and top-5 best tIoU is 0.1489/0.2045. Median hot-query latency is 33.336/33.173 ms; image preparation costs are reported separately.

Three fixed instructions were rendered under both arms on the 113.381 s source. All six 10 s, 720p/30fps silent clips succeeded in 117.468 s total wall time and passed full decode and hash checks. Auxiliary NLLB cosine over eight output frames ranges 0.188--0.294; it shares the retrieval encoder and is not independent quality evidence.

Three B case drafts (AC07 improvement, AC02 regression, AC09 boundary ambiguity) remain pending visual confirmation. AI audit adds AC05 and AC11 as provisional observations. None is user feedback.

\section{User Study Protocol and Integration Status}
The planned study recruits 3--5 verified editors. Participants compare three fixed tasks under anonymous X/Y with alternating order. We record time to ready cut, active adjustment time, retained/replaced/retrimmed shots, and separate 1--5 relevance and coherence ratings. No real participant was recruited. A synthetic four-participant, 24-row fixture only validates statistics code. Six editor packages passed structural checks; GUI open/edit/save/reopen was not verified because desktop controls timed out.

\section{Discussion and Conclusion}
Five-frame max can reward brief activations, ignores order, and does not resolve candidate-event granularity mismatch. Assisted sets show high binary but low exact-set agreement, so annotation policy shapes metrics. The five-minute single-source condition is unmet. QuickCut currently supports engineering feasibility, real paired inference, and bounded preliminary comparisons only; human ground truth, GUI validation, and real user sessions are required before stronger claims.

\paragraph{Contributions.}
Zhang Zicheng (21320881) completed C environment, adjudication/scoring closure, paired-video and editable-export pipeline, synthetic integration, report task 4, and packaging. Handoffs identify A as first-round annotation/source provider and B as second-round review, case drafts, Parts 2--3 update, and editor structural validation; other members' final statements require confirmation.

\section*{References}
\small
\begin{enumerate}
\item Radford et al. Learning Transferable Visual Models From Natural Language Supervision. ICML, 2021.
\item Vasu et al. MobileCLIP: Fast and Robust Image-Text Retrieval. 2024.
\item Lei et al. QVHighlights: Detecting Moments and Highlights in Videos via Natural Language Queries. NeurIPS, 2021.
\item Gabeur et al. Multi-modal Transformer for Video Retrieval. ECCV, 2020.
\item Video2GIF: Automatic Generation of GIFs from Video Inputs. ACM MM, 2018.
\item QuickCut Project Team. QC-MF-001 A/B/C and B v3 handoffs. 2026.
\item QuickCut Project Team. QuickCut repository, commit 28f27186. 2026.
\end{enumerate}
\end{document}
"""
    TEX.write_text(tex, encoding="utf-8")


def compile_with_tectonic():
    if not TECTONIC.exists():
        raise SystemExit(f"Tectonic not found at {TECTONIC}")
    result = subprocess.run(
        [str(TECTONIC), "-X", "compile", TEX.name, "--outdir", "."],
        cwd=OUT, capture_output=True, text=True,
    )
    print(result.stdout[-4000:], end="")
    if result.returncode != 0:
        raise SystemExit(result.stderr[-4000:])


def main():
    figure = make_figure()
    if not TEX.exists():
        write_tex()
    compile_with_tectonic()
    pages = len(PdfReader(str(PDF)).pages)
    print(f"PDF={PDF} pages={pages} TEX={TEX} figure={figure}")
    if pages != 6:
        raise SystemExit(f"expected 6 pages, got {pages}")


if __name__ == "__main__":
    main()
