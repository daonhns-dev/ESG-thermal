"""Compare E0 and E0+E3 on complete frames from the validation inputs."""

import argparse
import json
import random
from datetime import datetime
from functools import partial
from pathlib import Path
from unittest.mock import patch

import numpy as np

import compare_methods
from aggregate_14_pairs import candidate_key
from compare_e0_e3 import track_key
from e3_review import context_strip, open_frames, read, track_id, write_json, write_png
from e3_rules import matches
from ego_motion import load_run, select_distinct
from heatpipe_service.analysis.io import ATT_HEADER_SIZE, att_frame_count, read_att_header, read_atg
from heatpipe_service.jobs import batch


def audit(att):
    header = read_att_header(att)
    records = read_atg(att.with_suffix(".atg"))
    size = att.stat().st_size
    count, tail = divmod(size - ATT_HEADER_SIZE, header.frame_bytes)
    if not count or not records:
        raise ValueError(f"No complete frames or ATG records: {att}")
    frames = open_frames(att, count)
    empty = extreme = high_bit_frames = 0
    h, w = header.height, header.width
    for offset in range(0, count, 64):
        chunk = frames[offset:offset + 64]
        empty += int(np.count_nonzero(~chunk.any(axis=(1, 2))))
        high_bit_frames += int(np.count_nonzero((chunk >= 32768).any(axis=(1, 2))))
        extreme += int(np.count_nonzero((chunk[:, h//2:, w//3:2*w//3] >= 32768).any(axis=(1, 2))))
    samples = {i: (np.percentile(frames[i], [1, 50, 99]) / 100).tolist()
               for i in (0, count // 4, count // 2, 3 * count // 4, count - 1)}
    signed = {i: (np.percentile(frames[i].view("<i2"), [1, 50, 99]) / 100).tolist()
              for i in samples}
    negative_samples = {}
    for index in samples:
        frame = frames[index].view("<i2")
        negative = frame[frame < 0]
        if negative.size:
            negative_samples[index] = {"fraction": negative.size / frame.size,
                                       "min_c": float(negative.min()) / 100,
                                       "max_c": float(negative.max()) / 100}
    try:
        filename_time = datetime.strptime(att.stem, "%Y%m%d_%H%M%S")
        time_delta = (datetime.fromisoformat(records[0].timestamp) - filename_time).total_seconds()
    except ValueError:
        time_delta = None
    return {"att_bytes": size, "dimensions": [w, h], "frame_bytes": header.frame_bytes,
            "full_frames": count, "trailing_bytes": tail, "empty_frames": empty,
            "strict_att_frame_count_would_fail": bool(tail),
            "high_bit_frames": high_bit_frames, "high_bit_roi_frames": extreme, "atg_records": len(records),
            "atg_records_per_complete_att_frame": len(records) / count,
            "filename_to_atg_start_seconds": time_delta, "atg_gps_link_used": False,
            "first_atg_timestamp": records[0].timestamp, "last_atg_timestamp": records[-1].timestamp,
            "sampled_unsigned_c_p01_p50_p99": samples, "sampled_signed_c_p01_p50_p99": signed,
            "sampled_negative_codes_as_signed": negative_samples}


def run_baseline(att, output, audit_result, options=()):
    def complete_frames(path, header=None):
        if Path(path).resolve() != att:
            return att_frame_count(path, header)
        if att.stat().st_size != audit_result["att_bytes"]:
            raise ValueError(f"Input changed after audit: {att}")
        return audit_result["full_frames"]

    original_materialize = batch._materialize_candidate

    def materialize_without_atg(request, header, records, *args, **kwargs):
        return original_materialize(request, header, [], *args, **kwargs)

    with patch.object(batch, "att_frame_count", complete_frames), \
            patch.object(batch, "_materialize_candidate", materialize_without_atg):
        status = compare_methods.main(["--att", str(att), "--atg", str(att.with_suffix(".atg")),
                                       "--output", str(output), "--device", "cpu", "--fast-percentile", *options])
    if status:
        raise RuntimeError(f"E0 failed: {att}")


def compare(att, output, signed=False):
    tracks, _, frames = load_run(output / "e0")
    start, end = frames["start"], frames["end_exclusive"]
    e0 = batch._select_tracks_across_frames(tracks, start, end, 50)
    original = read(output / "e0/analysis_result.json")
    if [track_key(row) for row in e0] != [candidate_key(row) for row in original["candidates"]]:
        raise ValueError(f"Saved E0 does not match replay: {att}")
    blocked = {}
    e3, skips = select_distinct(tracks, start, end, 50, match=partial(matches, representative_radius=6),
                                on_skip=lambda row, kept: blocked.update({track_id(row): track_id(kept)}))
    old, new = ({track_id(row): row for row in arm} for arm in (e0, e3))
    removed, added = old.keys() - new.keys(), new.keys() - old.keys()
    selected = old | new
    checks = {tid: blocked[tid] for tid in sorted(removed) if tid in blocked}
    review_ids = sorted(removed | added | set(checks.values()))
    random.Random(20261130).shuffle(review_ids)
    review = output / "reviewer"
    review.mkdir(exist_ok=True)
    raw = open_frames(att, frames["total_att_frames"])
    display = raw.view("<i2") if signed else raw
    manifest = []
    high_bit_box_counts = {}
    for name, arm in (("e0", e0), ("e0_e3", e3)):
        count = 0
        for track in arm:
            p = track["representative"]
            box = raw[track["representative_frame"], p["bbox_y0"]:p["bbox_y1"] + 1,
                      p["bbox_x0"]:p["bbox_x1"] + 1]
            count += bool((box >= 32768).any())
        high_bit_box_counts[name] = count
    for number, tid in enumerate(review_ids, 1):
        tag = f"V{number:03}"
        write_png(review / f"{tag}.png", context_strip(display, selected[tid]))
        manifest.append({"id": tag, "track_id": tid, "e0": tid in old, "e0_e3": tid in new,
                         "frame": selected[tid]["representative_frame"], "blocked_by": checks.get(tid)})
    write_json(output / "review_mapping.json", manifest)
    by_track = {row["track_id"]: row["id"] for row in manifest}
    pair_rows = [{"pair_id": f"P{i:02d}", "removed": by_track[tid], "kept": by_track[kept],
                  "same_source": "", "removed_visible_in_kept": "", "note": ""}
                 for i, (tid, kept) in enumerate(checks.items(), 1)]
    if not (review / "labels.json").exists():
        write_json(review / "labels.json", {"reviewer_type": "", "labels": [
            {"id": r["id"], "label": "", "object_group": "", "note": ""}
            for r in manifest if r["track_id"] in removed | added], "pairs": pair_rows})
    links = "".join(f"- [{r['id']}]({r['id']}.png)\n" for r in manifest if r["track_id"] in removed | added)
    pairs = "".join(f"- {r['pair_id']} · 빠짐 [{r['removed']}]({r['removed']}.png) · "
                    f"유지 [{r['kept']}]({r['kept']}.png)\n" for r in pair_rows)
    (review / "REVIEW.md").write_text(
        "# 새 촬영 회차 후보 검토\n\n가운데 +0 박스의 열원을 봅니다. "
        "라벨은 road, vehicle, cover, other, uncertain, artifact 중 하나입니다.\n\n"
        "[입력 양식](labels.json)\n\n## 교체 후보 유형\n\n" + links
        + "\n## 직접 억제 쌍\n\n같은 열원인지, 빠진 열점이 남은 후보의 +0 이미지에 보이는지 "
        "각각 yes, no, uncertain으로 기록합니다.\n\n" + pairs, encoding="utf-8")
    return {"processed_frames": frames["processed_frame_count"], "eligible": len(tracks),
            "e0": list(old), "e0_e3": list(new), "unchanged_ids": len(old.keys() & new.keys()),
            "removed": sorted(removed), "added": sorted(added), "rule_skips": skips,
            "removed_with_selected_blocker": checks, "review_images": len(manifest),
            "selected_bbox_high_bit_counts": high_bit_box_counts, "pair_questions": len(pair_rows),
            "temperature_decode": "signed_int16" if signed else "unsigned_int16", "atg_gps_link_used": False}


def summarize_probe(output, stem, start, end):
    selections, counts = {}, {}
    for name in ("unsigned", "signed"):
        tracks, _, frames = load_run(output / name)
        if (frames["start"], frames["end_exclusive"]) != (start, end):
            raise ValueError("Decoding probe inputs differ")
        e0 = batch._select_tracks_across_frames(tracks, start, end, 50)
        e3, _ = select_distinct(tracks, start, end, 50, match=partial(matches, representative_radius=6))
        selections[name] = {"e0": {track_key(r) for r in e0}, "e0_e3": {track_key(r) for r in e3}}
        counts[name] = {"eligible": len(tracks), "e0_returned": len(e0), "e0_e3_returned": len(e3)}
    return {"file": stem, "start": start, "end_exclusive": end, "counts": counts,
            "exact_shared": {method: len(selections["unsigned"][method] & selections["signed"][method])
                             for method in ("e0", "e0_e3")}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--signed-probe", action="store_true",
                        help="Compare unsigned and signed decoding in a 256-frame window of the most affected file")
    parser.add_argument("--decode-signed", action="store_true", help="Interpret thermal samples as signed int16")
    parser.add_argument("--audit-only", action="store_true", help="Check ATT/ATG pairs without running detection")
    args = parser.parse_args()
    inputs = sorted(args.input.glob("*.att"), key=lambda att: (att.stem != "20261122_031052", att.stem))
    if not inputs:
        raise ValueError("No ATT files found")
    args.output.mkdir(parents=True, exist_ok=True)
    audits = {att.stem: audit(att) for att in inputs}
    if args.audit_only:
        write_json(args.output / "input_audit.json", audits)
        print(json.dumps(audits), flush=True)
        return
    if args.signed_probe:
        att = max(inputs, key=lambda path: audits[path.stem]["high_bit_roi_frames"]).resolve()
        data = audits[att.stem]
        center = data["full_frames"] // 2
        start, end = max(0, center - 128), min(data["full_frames"], center + 128)
        options = ["--frame-start", str(start), "--frame-end", str(end)]
        for name, extra in (("unsigned", []), ("signed", ["--decode-signed"])):
            output = args.output / name
            if not (output / "experiment_summary.json").exists():
                run_baseline(att, output, data, [*options, *extra])
        summary = summarize_probe(args.output, att.stem, start, end)
        write_json(args.output / "signed_probe.json", summary)
        print(json.dumps(summary), flush=True)
        return
    write_json(args.output / "input_audit.json", audits)
    print(json.dumps(audits), flush=True)
    results = {}
    for att in inputs:
        output = args.output / att.stem
        if not (output / "e0/experiment_summary.json").exists():
            options = ["--decode-signed"] if args.decode_signed else []
            run_baseline(att.resolve(), output / "e0", audits[att.stem], options)
        summary = read(output / "e0/experiment_summary.json")
        expected = "signed_int16_experiment" if args.decode_signed else "unsigned_int16"
        if summary["status"] != "SUCCEEDED" or summary["temperature_decode"] != expected:
            raise ValueError(f"Saved experiment does not match requested decoding: {att}")
        results[att.stem] = compare(att, output, args.decode_signed)
        write_json(args.output / "comparison.json", results)
        print(att.stem, json.dumps(results[att.stem]), flush=True)


if __name__ == "__main__":
    main()
