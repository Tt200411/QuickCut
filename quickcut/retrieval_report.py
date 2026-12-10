"""Create report-ready tables, figures, and a concise summary from an evaluation run."""
from __future__ import annotations

import argparse
import csv
import json
import math
import random
import statistics
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable


BASELINE = "single_frame_baseline"
MULTI = "multi_frame"


def _save_figure(fig, output: Path) -> None:
    """Save editable vector and high-resolution raster versions side by side."""
    for suffix in ("png", "svg", "pdf"):
        target = output.with_suffix("." + suffix)
        fig.savefig(target, dpi=240, bbox_inches="tight", facecolor="white")


def _percentile(values: list[float], quantile: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    position = (len(ordered) - 1) * quantile
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    fraction = position - lower
    return ordered[lower] * (1 - fraction) + ordered[upper] * fraction


def _pair_queries(result: dict[str, Any]) -> list[dict[str, Any]]:
    if result.get("status") != "ok":
        raise ValueError("Cannot report an evaluation run with status other than 'ok'")
    arms = result.get("arms") or {}
    baseline = (arms.get(BASELINE) or {}).get("queries") or {}
    multi = (arms.get(MULTI) or {}).get("queries") or {}
    if set(baseline) != set(multi) or not baseline:
        raise ValueError("Single-frame and multi-frame arms must contain the same non-empty query set")
    rows = []
    for query_id in sorted(baseline):
        left, right = baseline[query_id], multi[query_id]
        if left.get("category") != right.get("category"):
            raise ValueError(f"Query category differs between arms for {query_id}")
        videos = left.get("source_video_ids") or right.get("source_video_ids") or []
        rows.append({
            "query_id": query_id,
            "category": left["category"],
            "source_video_ids": sorted(set(videos)),
            BASELINE: left,
            MULTI: right,
        })
    return rows


def _cluster_groups(rows: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Join queries sharing any original video into one bootstrap cluster."""
    parent: dict[str, str] = {}

    def find(value: str) -> str:
        parent.setdefault(value, value)
        while parent[value] != value:
            parent[value] = parent[parent[value]]
            value = parent[value]
        return value

    def union(left: str, right: str) -> None:
        left_root, right_root = find(left), find(right)
        if left_root != right_root:
            parent[right_root] = left_root

    query_keys: dict[str, list[str]] = {}
    for row in rows:
        keys = [f"video:{item}" for item in row["source_video_ids"]]
        if not keys:
            keys = [f"query:{row['query_id']}"]
        for key in keys:
            find(key)
        for key in keys[1:]:
            union(keys[0], key)
        query_keys[row["query_id"]] = keys
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        grouped[find(query_keys[row["query_id"]][0])].append(row)
    return list(grouped.values())


def _bootstrap_interval(
    rows: list[dict[str, Any]], value: Callable[[dict[str, Any]], float],
    *, replicates: int, seed: int,
) -> tuple[float, float, int]:
    groups = _cluster_groups(rows)
    if not rows:
        return 0.0, 0.0, 0
    if len(groups) <= 1 or replicates <= 0:
        point = statistics.fmean(value(row) for row in rows)
        return point, point, len(groups)
    rng = random.Random(seed)
    sampled_means = []
    for _ in range(replicates):
        sample = [groups[index] for index in (rng.randrange(len(groups)) for _ in groups)]
        values = [value(row) for group in sample for row in group]
        sampled_means.append(statistics.fmean(values))
    return _percentile(sampled_means, 0.025), _percentile(sampled_means, 0.975), len(groups)


def _latency(row: dict[str, Any], arm: str) -> float:
    query = row[arm]
    samples = query.get("latency_samples_ms") or []
    if samples:
        return statistics.fmean(float(value) for value in samples)
    return float(query.get("latency_ms", 0.0))


def _metrics(rows: list[dict[str, Any]], arm: str, *, replicates: int, seed: int) -> dict[str, Any]:
    if not rows:
        return {"queries": 0, "video_clusters": 0, "top1_accuracy": None,
                "hit_at_5": None, "mean_latency_ms": None, "median_latency_ms": None}
    output: dict[str, Any] = {"queries": len(rows)}
    for name, field in (("top1_accuracy", "hit_at_1"), ("hit_at_5", "hit_at_5"),
                        ("mean_latency_ms", "latency_ms")):
        selector = (lambda row, key=field: float(row[arm][key])) if field != "latency_ms" else (
            lambda row: _latency(row, arm))
        low, high, clusters = _bootstrap_interval(rows, selector, replicates=replicates, seed=seed)
        output[name] = statistics.fmean(selector(row) for row in rows)
        output[name + "_ci95"] = [low, high]
        output["video_clusters"] = clusters
    output["median_latency_ms"] = statistics.median(_latency(row, arm) for row in rows)
    return output


def _effects(rows: list[dict[str, Any]], *, replicates: int, seed: int) -> dict[str, Any]:
    output: dict[str, Any] = {}
    for name, selector in (
        ("top1_accuracy", lambda row: float(row[MULTI]["hit_at_1"]) - float(row[BASELINE]["hit_at_1"])),
        ("hit_at_5", lambda row: float(row[MULTI]["hit_at_5"]) - float(row[BASELINE]["hit_at_5"])),
        ("mean_latency_ms", lambda row: _latency(row, MULTI) - _latency(row, BASELINE)),
    ):
        if not rows:
            output[name] = {"mean": None, "ci95": [None, None], "video_clusters": 0}
            continue
        low, high, clusters = _bootstrap_interval(rows, selector, replicates=replicates, seed=seed)
        output[name] = {"mean": statistics.fmean(selector(row) for row in rows),
                        "ci95": [low, high], "video_clusters": clusters}
    return output


def build_report(result: dict[str, Any], *, replicates: int = 5000, seed: int = 20261210) -> dict[str, Any]:
    if type(replicates) is not int or not 0 <= replicates <= 100_000:
        raise ValueError("replicates must be an integer from 0 to 100000")
    paired = _pair_queries(result)
    categories = {"all": paired}
    categories.update({category: [row for row in paired if row["category"] == category]
                       for category in ("scene", "action")})
    metrics = {
        arm: {category: _metrics(rows, arm, replicates=replicates, seed=seed)
              for category, rows in categories.items()}
        for arm in (BASELINE, MULTI)
    }
    effects = {category: _effects(rows, replicates=replicates, seed=seed)
               for category, rows in categories.items()}
    return {
        "kind": "QuickCutRetrievalReport",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "dataset_id": result.get("dataset_id", "unnamed"),
        "dataset_fingerprint": result.get("dataset_fingerprint"),
        "manifest_fingerprint": result.get("manifest_fingerprint"),
        "query_count": len(paired),
        "source_video_clusters": len(_cluster_groups(paired)),
        "bootstrap": {"replicates": replicates, "seed": seed,
                      "unit": "connected components of queries sharing any original source video",
                      "interval": "percentile 95% bootstrap interval"},
        "conditions": metrics,
        "paired_effect_multi_minus_single": effects,
        "paired_queries": paired,
        "note": ("When the source-video cluster count is small, intervals are descriptive and may be wide. "
                 "Do not interpret query-level accuracy as independent-video generalization."),
    }


def _write_csv(path: Path, rows: list[dict[str, Any]], columns: list[str]) -> None:
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def _metric_rows(report: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for arm in (BASELINE, MULTI):
        for category in ("all", "scene", "action"):
            metric = report["conditions"][arm][category]
            rows.append({"condition": arm, "category": category, **metric})
    return rows


def _plot_metrics(report: dict[str, Any], output: Path) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np

    categories = ("all", "scene", "action")
    labels = ("All queries", "Scene", "Action")
    colors = ("#2563eb", "#e87520")
    arms = (BASELINE, MULTI)
    titles = (("Top-1 accuracy", "top1_accuracy"), ("Hit@5", "hit_at_5"))
    fig, axes = plt.subplots(1, 2, figsize=(9.2, 4.2), constrained_layout=True)
    x = np.arange(len(categories))
    width = 0.34
    for axis, (title, metric_name) in zip(axes, titles):
        for index, arm in enumerate(arms):
            values = [report["conditions"][arm][category][metric_name] or 0.0 for category in categories]
            intervals = [report["conditions"][arm][category].get(metric_name + "_ci95", [0.0, 0.0])
                         for category in categories]
            lower = [max(0.0, value - ci[0]) for value, ci in zip(values, intervals)]
            upper = [max(0.0, ci[1] - value) for value, ci in zip(values, intervals)]
            bars = axis.bar(x + (index - 0.5) * width, values, width,
                            label="1-frame baseline" if arm == BASELINE else "5-frame retrieval",
                            color=colors[index], edgecolor="white", linewidth=0.7,
                            yerr=[lower, upper], capsize=3,
                            error_kw={"elinewidth": 1, "capthick": 1})
            axis.bar_label(bars, labels=[f"{value:.0%}" for value in values], padding=3, fontsize=8)
        axis.set_title(title, fontsize=11, weight="semibold")
        axis.set_ylabel("Query hit rate")
        axis.set_xticks(x, labels)
        axis.set_ylim(0, 1.14)
        axis.grid(axis="y", color="#dbe2ea", linewidth=0.7)
        axis.set_axisbelow(True)
        axis.spines[["top", "right"]].set_visible(False)
    axes[0].legend(frameon=False, loc="upper left", fontsize=8)
    fig.suptitle("Retrieval quality with video-cluster bootstrap 95% intervals", fontsize=12, weight="semibold")
    _save_figure(fig, output)
    plt.close(fig)


def _plot_latency(report: dict[str, Any], output: Path) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    rows = report["paired_queries"]
    data = [[_latency(row, arm) for row in rows] for arm in (BASELINE, MULTI)]
    fig, axis = plt.subplots(figsize=(6.8, 4.3), constrained_layout=True)
    box_options = {
        "patch_artist": True,
        "showmeans": True,
        "meanline": True,
        "medianprops": {"color": "#172033", "linewidth": 1.4},
        "meanprops": {"color": "#5b6473", "linewidth": 1.2, "linestyle": "--"},
    }
    try:
        boxes = axis.boxplot(data, tick_labels=["1-frame baseline", "5-frame retrieval"], **box_options)
    except TypeError:
        boxes = axis.boxplot(data, labels=["1-frame baseline", "5-frame retrieval"], **box_options)
    for box, color in zip(boxes["boxes"], ("#bfdbfe", "#fed7aa")):
        box.set_facecolor(color)
        box.set_edgecolor("#596273")
    axis.set_ylabel("Mean warm-cache query latency (ms)")
    axis.set_title("Query latency across the paired query set", fontsize=11, weight="semibold")
    axis.grid(axis="y", color="#dbe2ea", linewidth=0.7)
    axis.set_axisbelow(True)
    axis.spines[["top", "right"]].set_visible(False)
    _save_figure(fig, output)
    plt.close(fig)


def _plot_paired_hits(report: dict[str, Any], output: Path) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np

    fig, axes = plt.subplots(1, 2, figsize=(8.2, 3.7), constrained_layout=True)
    for axis, field, title in zip(axes, ("hit_at_1", "hit_at_5"), ("Top-1 transitions", "Hit@5 transitions")):
        matrix = np.zeros((2, 2), dtype=int)
        for row in report["paired_queries"]:
            before = int(bool(row[BASELINE][field]))
            after = int(bool(row[MULTI][field]))
            matrix[before, after] += 1
        image = axis.imshow(matrix, cmap="Blues", vmin=0)
        for r in range(2):
            for c in range(2):
                axis.text(c, r, str(matrix[r, c]), ha="center", va="center",
                          fontsize=13, weight="semibold",
                          color="white" if matrix[r, c] > matrix.max() * 0.58 else "#172033")
        axis.set_xticks([0, 1], ["Miss", "Hit"])
        axis.set_yticks([0, 1], ["Miss", "Hit"])
        axis.set_xlabel("5-frame result")
        axis.set_ylabel("1-frame result")
        axis.set_title(title, fontsize=10, weight="semibold")
        axis.spines[["top", "right"]].set_visible(False)
    fig.suptitle("Paired query outcomes", fontsize=12, weight="semibold")
    _save_figure(fig, output)
    plt.close(fig)


def _plot_user_study(user_study: dict[str, Any], output: Path) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    rows = user_study.get("paired_results") or []
    if not rows:
        raise ValueError("User-study summary has no paired task rows")
    by_participant: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        by_participant[row["participant_id"]].append(row)
    participant_rows = []
    for participant, items in sorted(by_participant.items()):
        participant_rows.append({
            "participant": participant,
            "seconds": statistics.fmean(item["seconds_to_ready_delta"] for item in items),
            "retention": statistics.fmean(item["retention_rate_delta"] for item in items),
        })
    fig, axes = plt.subplots(1, 2, figsize=(8.2, 3.8), constrained_layout=True)
    metrics = (("seconds", "Seconds to ready (lower is better)", "Delta seconds"),
               ("retention", "Shot retention rate (higher is better)", "Rate difference"))
    for axis, (field, title, ylabel) in zip(axes, metrics):
        values = [row[field] for row in participant_rows]
        x = list(range(len(values)))
        axis.scatter(x, values, s=44, color="#2563eb", zorder=3)
        mean = statistics.fmean(values)
        axis.axhline(0, color="#7a8492", linewidth=1)
        axis.axhline(mean, color="#e87520", linewidth=1.5, linestyle="--", label=f"Mean {mean:+.2f}")
        axis.set_xticks(x, [row["participant"] for row in participant_rows])
        axis.set_ylabel(ylabel)
        axis.set_title(title, fontsize=10, weight="semibold")
        axis.grid(axis="y", color="#dbe2ea", linewidth=0.7)
        axis.set_axisbelow(True)
        axis.spines[["top", "right"]].set_visible(False)
        axis.legend(frameon=False, fontsize=8)
    fig.suptitle("Paired user-study differences by participant", fontsize=12, weight="semibold")
    _save_figure(fig, output)
    plt.close(fig)


def _markdown_report(result: dict[str, Any], report: dict[str, Any], user_study: dict[str, Any] | None) -> str:
    single = result["arms"][BASELINE]
    multi = result["arms"][MULTI]
    lines = [
        "# QuickCut Multi-frame Retrieval Experiment",
        "",
        f"Generated: {report['generated_at']}",
        f"Dataset: `{report['dataset_id']}`  ",
        f"Queries: {report['query_count']} across {report['source_video_clusters']} source-video clusters  ",
        f"Manifest fingerprint: `{report.get('manifest_fingerprint') or 'not recorded'}`",
        f"Encoder: `{multi.get('encoder', {}).get('model', multi.get('encoder', {}).get('encoder', 'unknown'))}`; "
        f"pretrained: `{multi.get('encoder', {}).get('pretrained', 'unknown')}`",
        f"Python/runtime: `{result.get('runtime', {}).get('python', 'not recorded')}` / "
        f"`{result.get('runtime', {}).get('platform', 'not recorded')}`",
        "",
        "## Retrieval results",
        "",
        "| Query group | Arm | Queries | Top-1 | Top-1 95% CI | Hit@5 | Hit@5 95% CI | Mean latency (ms) | Median latency (ms) |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    arm_names = {BASELINE: "1-frame baseline", MULTI: f"{multi.get('frame_count', 5)}-frame"}
    for category in ("all", "scene", "action"):
        for arm in (BASELINE, MULTI):
            m = report["conditions"][arm][category]
            if not m["queries"]:
                continue
            tci = m["top1_accuracy_ci95"]
            hci = m["hit_at_5_ci95"]
            lines.append(
                f"| {category} | {arm_names[arm]} | {m['queries']} | {m['top1_accuracy']:.1%} "
                f"| [{tci[0]:.1%}, {tci[1]:.1%}] | {m['hit_at_5']:.1%} "
                f"| [{hci[0]:.1%}, {hci[1]:.1%}] | {m['mean_latency_ms']:.2f} "
                f"| {m['median_latency_ms']:.2f} |"
            )
    lines.extend(["", "### Paired multi-frame minus single-frame effects", "",
                  "| Query group | Top-1 difference (pp) | Hit@5 difference (pp) | Mean latency difference (ms) |",
                  "| --- | ---: | ---: | ---: |"])
    for category in ("all", "scene", "action"):
        e = report["paired_effect_multi_minus_single"][category]
        if e["top1_accuracy"]["mean"] is None:
            continue
        lines.append(f"| {category} | {100*e['top1_accuracy']['mean']:+.1f} "
                     f"| {100*e['hit_at_5']['mean']:+.1f} "
                     f"| {e['mean_latency_ms']['mean']:+.2f} |")
    lines.extend([
        "",
        "![Top-1 and Hit@5 by arm](figures/retrieval-metrics.png)",
        "",
        "![Query latency distribution](figures/query-latency.png)",
        "",
        "![Paired query outcomes](figures/paired-query-outcomes.png)",
        "",
        "## Method and limits",
        "",
        f"The evaluator compared {single.get('frame_count', 1)} midpoint frame with "
        f"{multi.get('frame_count', 5)} uniformly sampled frames. Query latency excludes model load and "
        "feature-cache warm-up; that cost is recorded separately in the raw evaluation JSON. The "
        "95% intervals resample connected groups of queries that share source videos. When there are "
        "few independent source videos, the interval is descriptive and does not establish generalization.",
        "",
        "Plots use only the labeled evaluation queries. No synthetic or placeholder measurements are included.",
    ])
    if user_study:
        lines.extend([
            "",
            "## Paired rough-cut user study",
            "",
            f"Participants: {user_study.get('participants', 0)}; paired tasks: {user_study.get('paired_tasks', 0)}.",
            "",
            "![Paired participant differences](figures/user-study-paired-differences.png)",
            "",
            "The participant sample is small; report these outcomes descriptively with comments and task counts.",
        ])
    return "\n".join(lines) + "\n"


def generate_report(result: dict[str, Any], output_dir: str | Path, *,
                    user_study: dict[str, Any] | None = None,
                    bootstrap_replicates: int = 5000, seed: int = 20261210) -> dict[str, Any]:
    report = build_report(result, replicates=bootstrap_replicates, seed=seed)
    if user_study is not None:
        report["user_study"] = user_study
    output = Path(output_dir)
    figures = output / "figures"
    tables = output / "tables"
    figures.mkdir(parents=True, exist_ok=True)
    tables.mkdir(parents=True, exist_ok=True)
    try:
        import matplotlib  # noqa: F401
        import numpy  # noqa: F401
    except ImportError as exc:
        raise RuntimeError("Charts require the optional report dependencies: pip install -e '.[experiments]'") from exc
    _plot_metrics(report, figures / "retrieval-metrics.png")
    _plot_latency(report, figures / "query-latency.png")
    _plot_paired_hits(report, figures / "paired-query-outcomes.png")
    if user_study:
        _plot_user_study(user_study, figures / "user-study-paired-differences.png")

    query_rows = []
    for row in report["paired_queries"]:
        base, multi = row[BASELINE], row[MULTI]
        query_rows.append({
            "query_id": row["query_id"], "category": row["category"],
            "source_video_ids": json.dumps(row["source_video_ids"], ensure_ascii=False),
            "relevant_segment_ids": json.dumps(base.get("relevant_segment_ids", []), ensure_ascii=False),
            "baseline_top1_segment_id": base.get("top1_segment_id"),
            "baseline_hit_at_1": base.get("hit_at_1"),
            "baseline_hit_at_5": base.get("hit_at_5"),
            "baseline_latency_ms": _latency(row, BASELINE),
            "multiframe_top1_segment_id": multi.get("top1_segment_id"),
            "multiframe_hit_at_1": multi.get("hit_at_1"),
            "multiframe_hit_at_5": multi.get("hit_at_5"),
            "multiframe_latency_ms": _latency(row, MULTI),
            "top1_changed": base.get("hit_at_1") != multi.get("hit_at_1"),
            "hit_at_5_changed": base.get("hit_at_5") != multi.get("hit_at_5"),
        })
    if query_rows:
        _write_csv(tables / "per-query-results.csv", query_rows, list(query_rows[0]))
    metrics_rows = _metric_rows(report)
    _write_csv(tables / "metrics-by-arm-and-category.csv", metrics_rows, list(metrics_rows[0]))
    effect_rows = []
    for category, effect in report["paired_effect_multi_minus_single"].items():
        effect_rows.append({"category": category,
                            **{f"{name}_{key}": value for name, metric in effect.items()
                               for key, value in metric.items()}})
    _write_csv(tables / "paired-effects.csv", effect_rows, list(effect_rows[0]))
    if user_study:
        _write_csv(tables / "user-study-paired-results.csv", user_study.get("paired_results", []),
                   list(user_study.get("paired_results", [{}])[0]))
    (output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                                         encoding="utf-8")
    (output / "report.md").write_text(_markdown_report(result, report, user_study), encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Create report-ready visualizations from a QuickCut retrieval run")
    parser.add_argument("--evaluation", required=True, help="JSON produced by quickcut.retrieval_eval")
    parser.add_argument("--output-dir", required=True, help="Run folder for report, figures, and CSV tables")
    parser.add_argument("--user-study", help="Optional JSON produced by quickcut.user_study")
    parser.add_argument("--bootstrap-replicates", type=int, default=5000)
    parser.add_argument("--seed", type=int, default=20261210)
    args = parser.parse_args(argv)
    try:
        result = json.loads(Path(args.evaluation).read_text(encoding="utf-8"))
        user_study = json.loads(Path(args.user_study).read_text(encoding="utf-8")) if args.user_study else None
        report = generate_report(result, args.output_dir, user_study=user_study,
                                 bootstrap_replicates=args.bootstrap_replicates, seed=args.seed)
    except (OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
        print(json.dumps({"status": "failed", "message": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps({"status": "ok", "queries": report["query_count"],
                      "video_clusters": report["source_video_clusters"],
                      "report": str(Path(args.output_dir) / "report.md")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
