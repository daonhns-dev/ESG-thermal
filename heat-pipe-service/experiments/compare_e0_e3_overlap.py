"""Human pair check for E0/E0+E3/E1/E1+E3 by image overlap instead of exact identity.

`compare_e0_e3.py` links a human-judged candidate (defined on an E1 track) to a
method's output only when the representative frame and pixel box are identical.
E0 scores the same frames differently, so an E0 candidate that shows the same
heat source with a slightly different box or representative frame was never
linked. E0 counts there are lower bounds and not comparable with E1.

Here a selected track Y *shows* a judged track X when, at Y's representative
frame (the image a reviewer actually sees), X has a box within +/-`tol` frames
whose IoU with Y's representative box is at least `iou`. The same rule is applied
to all four methods, so E1 exact matches are reproduced (IoU 1) and any extra
links are counted the same way for every method.

Metrics, per method:
* pairs_both_shown: human same-source pairs whose two members are shown by two
  different selected tracks (one track showing both is one display, not two).
* sources: human-confirmed same-source groups (connected yes-pairs); for each,
  the number of distinct selected tracks showing any member. Extra displays
  beyond one are human-confirmed duplicates (lower bound: unjudged duplicates
  are not visible here).
* labels: human candidate labels carried to selected tracks by the same rule.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from functools import partial
from pathlib import Path

from aggregate_14_pairs import OUTPUT, directory
from compare_e0_e3 import human_judgments
from e3_review import OCTOBER, baseline as interval_selection, open_runs, read, track_id, write_json
from e3_rules import matches
from ego_motion import _box, load_run, select_distinct


def iou(a, b):
    w = min(a[2], b[2]) - max(a[0], b[0]) + 1
    h = min(a[3], b[3]) - max(a[1], b[1]) + 1
    if w <= 0 or h <= 0:
        return 0.0
    inter = w * h
    area = lambda r: (r[2] - r[0] + 1) * (r[3] - r[1] + 1)  # noqa: E731
    return inter / (area(a) + area(b) - inter)


def shows(selected, judged, *, tol, min_iou):
    """True when the representative image of `selected` contains the judged track's box."""
    frame = selected["representative_frame"]
    shown = _box(selected["representative"])
    return any(abs(f - frame) <= tol and iou(_box(p), shown) >= min_iou for f, p in judged["points"])


def method_selections(stem, tracks, frame_range, saved):
    known = {track_id(row): row for row in tracks}
    current = saved[stem]
    e0_dir = OUTPUT / "demo-20261118" / stem if stem in OCTOBER else directory(
        stem, "E0", OUTPUT / "overnight-20261116-v2")
    e0_tracks, _, e0_range = load_run(e0_dir)
    if e0_range["start"] != frame_range["start"] or e0_range["end_exclusive"] != frame_range["end_exclusive"]:
        raise ValueError(f"Frame range differs between E0 and E1: {stem}")
    e0 = interval_selection(e0_tracks, frame_range)
    e0_e3, _ = select_distinct(e0_tracks, frame_range["start"], frame_range["end_exclusive"], 50,
                               match=partial(matches, representative_radius=6))
    return {
        "e0": e0,
        "e0_e3": e0_e3,
        "e1": [known[t] for t in current["e1_track_ids"]],
        "e1_e3": [known[t] for t in current["methods"]["representative_6"]["track_ids"]],
    }, known


def source_groups(pairs):
    parent = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for _, a, b, answer in pairs:
        if answer == "yes":
            parent[find(a)] = find(b)
    groups = defaultdict(set)
    for key in list(parent):
        groups[find(key)].add(key)
    return [sorted(g) for g in groups.values()]


def evaluate(selection_path, review_root, tol, min_iou):
    saved = read(selection_path)["files"]
    labels, pairs, _ = human_judgments(review_root)
    groups = source_groups(pairs)
    runs = open_runs()
    report = {"rule": {"tol_frames": tol, "min_iou": min_iou}, "files": {}}
    totals = {}
    for stem, (tracks, _, frame_range) in runs.items():
        stem_pairs = [p for p in pairs if p[1][0] == p[2][0] == stem]
        stem_labels = {k: v for k, v in labels.items() if k[0] == stem}
        stem_groups = [g for g in groups if g[0][0] == stem]
        if not (stem_pairs or stem_labels):
            continue
        selections, known = method_selections(stem, tracks, frame_range, saved)
        file_report = {}
        for method, chosen in selections.items():
            show = partial(shows, tol=tol, min_iou=min_iou)
            displays = {key: [i for i, row in enumerate(chosen) if show(row, known[key[1]])]
                        for key in {k for p in stem_pairs for k in p[1:3]} | set(stem_labels)
                        | {k for g in stem_groups for k in g}}
            pair_rows = []
            for pid, a, b, answer in stem_pairs:
                da, db = displays[a], displays[b]
                both = any(i != j for i in da for j in db)
                pair_rows.append({"pair": pid, "same_source": answer, "a_shown_by": da, "b_shown_by": db,
                                  "both_shown_separately": both})
            group_rows = []
            for g in stem_groups:
                shown_by = sorted({i for key in g for i in displays[key]})
                group_rows.append({"members": [k[1] for k in g], "displays": len(shown_by),
                                   "extra_displays": max(0, len(shown_by) - 1)})
            carried = Counter()
            conflicts = 0
            for i, _row in enumerate(chosen):
                hits = {stem_labels[k] for k in stem_labels if i in displays[k]}
                if len(hits) == 1:
                    carried[hits.pop()] += 1
                elif len(hits) > 1:
                    conflicts += 1
            file_report[method] = {
                "pairs": pair_rows,
                "same_source_pairs_both_shown": [r["pair"] for r in pair_rows
                                                 if r["same_source"] == "yes" and r["both_shown_separately"]],
                "different_source_pairs_both_shown": [r["pair"] for r in pair_rows
                                                      if r["same_source"] == "no" and r["both_shown_separately"]],
                "sources": group_rows,
                "human_labels_carried": dict(carried),
                "label_conflicts": conflicts,
            }
            t = totals.setdefault(method, {"same_source_pairs_both_shown": [],
                                           "different_source_pairs_both_shown": [],
                                           "sources_shown": 0, "extra_displays": 0,
                                           "human_labels_carried": Counter(), "label_conflicts": 0})
            t["same_source_pairs_both_shown"] += file_report[method]["same_source_pairs_both_shown"]
            t["different_source_pairs_both_shown"] += file_report[method]["different_source_pairs_both_shown"]
            t["sources_shown"] += sum(r["displays"] > 0 for r in group_rows)
            t["extra_displays"] += sum(r["extra_displays"] for r in group_rows)
            t["human_labels_carried"] += carried
            t["label_conflicts"] += conflicts
        report["files"][stem] = file_report
    for t in totals.values():
        t["human_labels_carried"] = dict(t["human_labels_carried"])
        t["same_source_pairs_both_shown"].sort()
    report["totals"] = totals
    report["source_groups"] = [[f"{k[0]}:{k[1]}" for k in g] for g in groups]
    report["human_labels_available"] = len(labels)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("selection", type=Path)
    parser.add_argument("review", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--tol", type=int, default=2, help="frames around the representative frame")
    parser.add_argument("--min-iou", type=float, default=0.3)
    parser.add_argument("--sensitivity", action="store_true", help="also run a grid of tol/IoU settings")
    args = parser.parse_args()
    report = evaluate(args.selection, args.review, args.tol, args.min_iou)
    if args.sensitivity:
        report["sensitivity"] = {}
        for tol in (0, 2, 6):
            for min_iou in (0.1, 0.3, 0.5):
                r = evaluate(args.selection, args.review, tol, min_iou)
                report["sensitivity"][f"tol{tol}_iou{min_iou}"] = {
                    m: {"pairs": len(v["same_source_pairs_both_shown"]), "extra_displays": v["extra_displays"],
                        "sources_shown": v["sources_shown"], "different_source": v["different_source_pairs_both_shown"]}
                    for m, v in r["totals"].items()}
    write_json(args.output, report)
    for method, t in report["totals"].items():
        print(f"{method:6s} pairs_both={len(t['same_source_pairs_both_shown']):2d} "
              f"{t['same_source_pairs_both_shown']} extra={t['extra_displays']} "
              f"sources_shown={t['sources_shown']} diff_src={t['different_source_pairs_both_shown']} "
              f"labels={t['human_labels_carried']} conflicts={t['label_conflicts']}")
    print("groups:", len(report["source_groups"]), [len(g) for g in report["source_groups"]])
    for name, row in report.get("sensitivity", {}).items():
        print(name, {m: (v["pairs"], v["extra_displays"]) for m, v in row.items()})


if __name__ == "__main__":
    main()
