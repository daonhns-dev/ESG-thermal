"""Frozen overlap comparison, review budgets and human decision/review packages."""

from __future__ import annotations

import argparse
import csv
import random
import shutil
from collections import Counter
from functools import partial
from pathlib import Path

import numpy as np

from aggregate_14_pairs import OUTPUT, PROJECT, directory
from compare_e0_e3 import human_judgments, track_key
from compare_e0_e3_overlap import shows, source_groups
from dev_labels import load_labels
from e3_review import CLASSES, OCTOBER, context_strip, open_runs, read, track_id, write_json, write_png
from e3_rules import matches
from ego_motion import load_run, open_frames, select_distinct
from heatpipe_service.jobs.batch import _select_tracks_across_frames


REVIEW = OUTPUT / "e3-human-review-20261117"
METHODS = ("e0", "e0_e3", "e1", "e1_e3")
SHOW = partial(shows, tol=2, min_iou=0.3)
LEGACY_PROTOCOL = """# E0+E3 대 E1+E3 판독 사전 기준

8월 11개와 10월 2개는 조정용이다. E3 대표 프레임 ±6은 고정한다. 새 촬영 회차 평가 후 운영 반영을 결정한다.

차이 후보는 두 방식의 상위 50건에서 구한다. Claude의 shows(대표 프레임 ±2, IoU ≥0.3)를 사용하며 어느 방향으로라도 연결되면 차이 후보에서 제외한다. 파일별 두 집합에서 동일 개수 3~5건을 무작위로 뽑는다. 풀 크기가 3 미만이면 가능한 동일 개수만 사용하고 파일별 부족 수를 내부 기록에 남긴다. 기본 목표는 각 5건이며 난수 시드는 20261125다.

판독 단위는 트랙이다. 방법·순위·파일명을 가리고 기존 5프레임과 여섯 라벨 정의를 사용한다. 같은 물체로 판단한 트랙에는 같은 object_group 값을 기록하고, 묶음이 확인되지 않으면 빈 값으로 둔다. 기존 12건 예비 자료는 가능한 경우 이미지를 재사용한다. 무작위 본 표본에 뽑히지 않은 예비 자료는 마지막 참고 항목으로 두며 본 판정의 분모에서 제외한다.

파일별 양쪽 표본 수가 같다는 전제에서 전체 표본의 road 비율과 vehicle+uncertain 합계 비율을 비교한다. E1+E3의 road가 E0+E3 이상이고 vehicle+uncertain이 더 낮으면 E1+E3를 조정용 채택 후보로 정한다. 두 비율이 같으면 더 단순한 E0+E3를 후보로 정한다. 이외의 결과는 판단 보류로 기록한다. 파일별 건수와 사람 object_group별 집계도 함께 보고한다. 동일 물체 묶음에서 트랙 라벨이 상충하면 해당 묶음은 conflict로 기록한다. 표본이 적거나 묶음 집계가 트랙 집계와 다른 결론이면 채택 전에 추가 검토한다.

과거 road 13건은 같은 회차의 후반에 별도 재판독한다. 현재 road인 트랙만 기준 노면의 분모로 삼아 E4·E5의 원래 ID 유지 수를 다시 센다.

판독 순서는 진행 중인 372건(S01·R415 포함), 차이 후보, 과거 노면 13건이다. 372건 완료까지 E3 추가 조정을 보류한다.
"""

PROTOCOL = """# E0+E3 대 E1+E3 판독 사전 기준

8월 11개와 10월 2개는 조정 자료다. E3 대표 프레임 ±6을 고정한다. 이미 판독한 390건은 E1 점수순 51~300위의 비교 기준이며 road는 51/390건(13.1%)이었다.

> 이전 판정 문단의 “두 비율이 같으면 E0+E3를 후보로 정한다. 이외의 결과는 판단 보류로 기록한다”는 아래 ‘조합 판정’으로 대체됨.

## 상위 50건의 표본

대표 프레임 ±2, IoU ≥0.3의 기존 겹침 규칙을 사용한다. 어느 방향에서라도 대응이 있으면 각 방식의 공통 후보로 본다. 기존 차이 표본 108건을 그대로 사용한다. 파일마다 E0+E3의 공통 후보에서 4건을 무작위 추출하고(시드 20261126), 두 방식에서 공통 유형을 보여준다는 전제로 하나의 공통 road 비율을 사용한다. 겹침은 다대다일 수 있으므로 각 방식의 공통 후보 수는 각각 50에서 그 방식의 차이 후보 수를 뺀 수다.

방식과 파일명 및 순위를 가린 채 공통·차이 후보를 섞는다. 사람은 트랙별 라벨과 같은 물체로 판단한 후보의 object_group을 기록한다. 과거 노면 13건과 예비 12건은 같은 회차 후반에 판독하고 본 판정의 분모에서 제외한다.

파일별 각 방식의 상위 50건 road 비율은 (공통 후보 수 × 공통 road 표본 비율 + 차이 후보 수 × 해당 방식의 차이 road 표본 비율) / 50으로 추정한다. 차이 후보가 0이면 그 항은 0이다. 이 비율은 트랙 기준이며 51~300위의 13.1%와 기술적으로 비교한다. 20260818_003507의 추정은 참고로만 남긴다.

## 조합 판정

- 20260818_003507은 차이 후보가 없어 주 판정과 12파일 요약에서 제외한다.
- 같은 파일의 E0 차이 후보와 E1 차이 후보에 같은 object_group이 있으면 두 방식에서 해당 묶음을 통째로 제외한다. 제외한 묶음·트랙 수를 보고한다. 공란은 각각 한 물체로 취급한다. 공통 후보와 차이 후보에서 함께 나타난 묶음과 차이 트랙 수는 별도 보고하고, 그 연결 자체는 판정에 반영하지 않는다.
- 주 판정에서 road는 방식·파일별 고유 물체 수다. vehicle+uncertain은 트랙 수다. cover는 별도 트랙 수로 보고한다. 방식·파일별 원래 차이 표본 수를 분모로 유지하고, 각 수에 차이 풀 크기/표본 수를 곱해 상위 50건의 차이로 환산한다. road는 표본에서 확인한 물체의 가중 추정이며 전체 고유 물체의 직접 전수 집계와는 구분한다. 비가중 합계도 보고한다.
- 파일별 E1+E3 − E0+E3 차이를 구한 뒤, 같은 파일의 두 방식을 함께 재표본화하는 파일 부트스트랩(10,000회, 시드 20261127)으로 가중 건수 차이 합계의 90% 구간을 보고한다.
- 대표 이미지가 달라 같은 물체 묶음 안에서도 라벨이 달라질 수 있다. 상충 묶음 수, 파일, 묶음 ID, 후보 ID와 라벨을 보고한다. 기본 집계와 별도로 상충 묶음의 차이 트랙을 모두 뺀 민감도 집계를 계산한다. 파일별 원래 표본 분모, 추출 가중치, 부트스트랩 재표본은 두 집계에 동일하게 적용한다.
- E1+E3 채택은 가중 road 차이 ≥0이고 가중 vehicle+uncertain 차이의 90% 구간 상한 <0일 때다. 그 밖에는 E0+E3를 택한다. 판단 보류는 비교 12파일에서 상충 묶음 제외 전후로 채택 후보가 바뀌거나, 한 묶음에 vehicle과 road가 함께 있는 경우에만 적용한다. 조정 자료에서 정한 후보는 새 촬영 회차에서 평가한다.
"""


def all_runs():
    runs = open_runs()
    datasets = {}
    for stem, (e1, roi, frames) in runs.items():
        location = OUTPUT / "demo-20261118" / stem if stem in OCTOBER else directory(
            stem, "E0", OUTPUT / "overnight-20261116-v2")
        e0, other_roi, other_frames = load_run(location)
        if roi != other_roi or frames != other_frames:
            raise ValueError(f"Input mismatch: {stem}")
        datasets[stem] = {"e0": e0, "e1": e1, "frames": frames}
    return datasets


def select(data, limit):
    frames = data["frames"]
    result = {}
    for base in ("e0", "e1"):
        rows = data[base]
        result[base] = _select_tracks_across_frames(rows, frames["start"], frames["end_exclusive"], limit)
        result[base + "_e3"], _ = select_distinct(
            rows, frames["start"], frames["end_exclusive"], limit,
            match=partial(matches, representative_radius=6))
    return result


def overlaps(a, b):
    return SHOW(a, b) or SHOW(b, a)


def budget(args):
    args.output.mkdir(parents=True, exist_ok=True)
    labels, pairs, _ = human_judgments(REVIEW)
    groups = source_groups(pairs)
    details, table, totals = {}, [], {}
    for stem, data in all_runs().items():
        known = {track_id(r): r for r in data["e1"]}
        labeled = {tid: label for (file, tid), label in labels.items() if file == stem}
        source = [g for g in groups if g[0][0] == stem]
        details[stem] = {}
        for limit in (25, 50, 100):
            chosen = select(data, limit)
            details[stem][str(limit)] = {}
            for name, rows in chosen.items():
                other = chosen["e1_e3"] if name.startswith("e0") else chosen["e0_e3"]
                exclusive = sum(not any(overlaps(r, s) for s in other) for r in rows)
                extra, sources = 0, 0
                group_rows = []
                for group in source:
                    displayed = [i for i, row in enumerate(rows)
                                 if any(SHOW(row, known[key[1]]) for key in group)]
                    extra += max(0, len(displayed) - 1)
                    sources += bool(displayed)
                    group_rows.append({"members": group, "shown_indices": displayed})
                carried, conflicts = Counter(), 0
                for row in rows:
                    hits = {label for tid, label in labeled.items() if SHOW(row, known[tid])}
                    if len(hits) == 1:
                        carried[next(iter(hits))] += 1
                    elif len(hits) > 1:
                        conflicts += 1
                unlinked = len(rows) - carried.total() - conflicts
                result = {"selected_ids": [track_id(r) for r in rows],
                          "selected": len(rows), "exclusive_vs_other_e3": exclusive,
                          "removed_vs_e0": sum(not any(overlaps(r, s) for s in rows) for r in chosen["e0"]),
                          "added_vs_e0": sum(not any(overlaps(r, s) for s in chosen["e0"]) for r in rows),
                          "extra_displays": extra, "sources_shown": sources,
                          "labels_carried": dict(carried), "label_conflicts": conflicts,
                          "unlinked": unlinked, "groups": group_rows}
                details[stem][str(limit)][name] = result
                row = {"file": stem, "limit": limit, "method": name,
                       **{k: result[k] for k in ("selected", "removed_vs_e0", "added_vs_e0",
                                                "exclusive_vs_other_e3", "extra_displays",
                                                "sources_shown", "label_conflicts", "unlinked")},
                       "human_label_links": carried.total()}
                table.append(row)
                key = f"{limit}/{name}"
                totals.setdefault(key, Counter()).update({k: v for k, v in row.items() if isinstance(v, int) and k != "limit"})
    write_json(args.output / "budget.json", {"rule": {"tol": 2, "iou": 0.3,
               "difference": "Exclude when either direction of shows matches"},
               "totals": totals, "files": details})
    with (args.output / "budget.csv").open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(table[0]))
        writer.writeheader()
        writer.writerows(table)
    lines = ["# 25·50·100건 검토 예산 비교", "",
             "13파일 저장 트랙을 재선정했다. 중복 표시는 사람 판독 14쌍의 6개 묶음에 연결되는 추가 표시의 하한이다.",
             "차이 후보 수는 각 방식에서 반대 점수의 +E3 목록과 양방향 겹침 연결이 없는 수다.",
             "확정 사람 유형 라벨만 연결했으며, 자동 연결은 사람의 대표 이미지 확인을 대신하지 않는다.", "",
             "| 파일당 상한 | 방식 | 선택 수 | E0 대비 빠짐 | E0 대비 추가 | 반대 +E3와 차이 | 중복 표시 하한 | 열원 묶음 표시 | 사람 유형 연결 |",
             "|---|---|---:|---:|---:|---:|---:|---:|---:|"]
    for key, row in totals.items():
        limit, name = key.split("/")
        lines.append(f"| {limit} | {name} | {row['selected']} | {row['removed_vs_e0']} | "
                     f"{row['added_vs_e0']} | {row['exclusive_vs_other_e3']} | "
                     f"{row['extra_displays']} | {row['sources_shown']} | {row['human_label_links']} |")
    (args.output / "REPORT.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("13 files x 3 limits x 4 methods")


def prepare(args):
    if args.output.exists() and (args.output / "reviewer/labels.json").exists():
        raise FileExistsError("A review form already exists; use a new directory to protect judgments")
    args.output.mkdir(parents=True, exist_ok=True)
    private, reviewer = args.output / "internal", args.output / "reviewer"
    private.mkdir(exist_ok=True)
    reviewer.mkdir(exist_ok=True)
    (private / "PROTOCOL.md").write_text(LEGACY_PROTOCOL, encoding="utf-8")
    rng = random.Random(20261125)
    datasets = all_runs()
    cards, strata = {}, {}
    for stem, data in datasets.items():
        chosen = select(data, 50)
        pools = {name: [r for r in chosen[name] if not any(overlaps(r, s) for s in chosen[other])]
                 for name, other in (("e0_e3", "e1_e3"), ("e1_e3", "e0_e3"))}
        n = min(5, *(len(pool) for pool in pools.values()))
        strata[stem] = {"pool_sizes": {m: len(p) for m, p in pools.items()}, "sample_per_method": n}
        for method, pool in pools.items():
            for row in rng.sample(pool, n):
                key = (stem, method[:2], track_id(row))
                cards[key] = {"stem": stem, "base": method[:2], "track_id": track_id(row),
                              "roles": ["decision"], "method": method}
    historic, _ = load_labels()
    e4e5 = read(OUTPUT / "e4-e5-fixed-e3-20261117/comparison.json")
    road_keys = []
    for stem, file in e4e5["files"].items():
        for tid in file["methods"]["e1_e3"]["track_ids"]:
            if historic.get((stem, tid)) == "road":
                key = (stem, "e1", tid)
                road_keys.append(key)
                cards.setdefault(key, {"stem": stem, "base": "e1", "track_id": tid, "roles": []})
                cards[key]["roles"].append("historical_road")
    if len(road_keys) != 13:
        raise ValueError("Expected exactly 13 original historical road tracks")
    pilot = OUTPUT / "e3-development-20261117/quality-pilot"
    reuse = {}
    for old in read(pilot / "manifest.json"):
        base = "e0" if old["method"] == "e0" else "e1"
        stem = old["stem"]
        matching = [row for row in datasets[stem][base] if list(track_key(row)) == old["representative"]]
        if len(matching) != 1:
            raise ValueError(f"Ambiguous pilot track {old['id']}")
        key = (stem, base, track_id(matching[0]))
        cards.setdefault(key, {"stem": stem, "base": base, "track_id": key[2], "roles": []})
        cards[key]["roles"].append("existing_pilot")
        reuse[key] = old["id"]
    decision = sorted(k for k, r in cards.items() if "decision" in r["roles"])
    rng.shuffle(decision)
    road = sorted(k for k, r in cards.items() if "historical_road" in r["roles"] and k not in decision)
    rng.shuffle(road)
    appendix = sorted(k for k in cards if k not in decision and k not in road)
    ordered = decision + road + appendix
    manifest = []
    cache = {}
    missing = []
    for number, key in enumerate(ordered, 1):
        row = cards[key]
        tag = f"M{number:03d}"
        image_path = reviewer / f"{tag}.png"
        if key in reuse:
            shutil.copyfile(pilot / "reviewer" / f"{reuse[key]}.png", image_path)
        else:
            stem, base, tid = key
            folder = args.october_dir if stem in OCTOBER else PROJECT / "data/experiments/raw" / stem[:8]
            source_path = folder / f"{stem}.att"
            if not source_path.is_file():
                missing.append({"id": tag, "att_path": str(source_path)})
                manifest.append({**row, "id": tag, "pilot_id": reuse.get(key), "image_status": "missing_source"})
                continue
            if stem not in cache:
                cache[stem] = open_frames(source_path, datasets[stem]["frames"]["total_att_frames"])
            track = next(t for t in datasets[stem][base] if track_id(t) == tid)
            write_png(image_path, context_strip(cache[stem], track))
        manifest.append({**row, "id": tag, "pilot_id": reuse.get(key), "image_status": "ready"})
    write_json(private / "manifest.json", manifest)
    write_json(private / "sampling.json", {"seed": 20261125, "files": strata, "historical_road_keys": road_keys})
    write_json(private / "missing_sources.json", missing)
    write_json(reviewer / "labels.json", {"reviewer_type": "", "labels": [
        {"id": r["id"], "label": "", "object_group": "", "note": ""} for r in manifest]})
    guide = ["# 사람 판독", "",
             "진행 중인 372건과 S01·R415를 끝낸 뒤 이 자료를 봅니다. 가운데 +0의 표시를 기준으로 앞뒤 프레임을 참고합니다.", "",
             "- `road` · 주변보다 분명히 따뜻한 국소 열점이 노면 위에 보임",
             "- `uncertain` · 표시된 대상을 특정하기 어려움",
             "- `cover` · 맨홀·덮개",
             "- `other` · 난간, 건물 등 별도로 식별되는 기타 열원",
             "- `vehicle` · 차량, 오토바이, 배기구 등 차량 관련 열원",
             "- `artifact` · 센서 또는 영상 처리에서 생긴 영상 이상", "",
             "[입력 양식](labels.json)의 label을 기록합니다. 같은 물체로 판단한 후보에는 같은 object_group 값을 적습니다. "
             "예를 들어 같은 물체 두 개에 G01을 적고, 확인하기 어려우면 비워둡니다. 완료 후 reviewer_type을 human으로 적습니다.", ""]
    for title, keys in (("조합 비교", decision), ("현재 기준 재판독", road), ("기존 예비 판독 참고", appendix)):
        guide += [f"## {title}", ""]
        guide += [(f"- [{r['id']}]({r['id']}.png)" if r["image_status"] == "ready"
                   else f"- {r['id']} · 원본 경로 복구 후 제공")
                  for r in manifest if (r["stem"], r["base"], r["track_id"]) in keys]
    (reviewer / "REVIEW.md").write_text("\n".join(guide) + "\n", encoding="utf-8")
    print(f"{len(decision)} decision, {len(road_keys)} historical road tracks, "
          f"{len(manifest)} total cards, {len(missing)} awaiting ATT sources")


def add_common(args):
    private, reviewer = args.output / "internal", args.output / "reviewer"
    form_path = reviewer / "labels.json"
    form = read(form_path)
    if form["reviewer_type"] or any(
            any(row.get(key) for key in ("label", "object_group", "note")) for row in form["labels"]):
        raise ValueError("The review already contains responses")
    manifest = read(private / "manifest.json")
    if any("common" in row["roles"] for row in manifest):
        raise ValueError("Common candidates already added")
    sampling = read(private / "sampling.json")
    rng = random.Random(20261126)
    for stem, data in all_runs().items():
        chosen = select(data, 50)
        pool = [row for row in chosen["e0_e3"] if any(overlaps(row, other) for other in chosen["e1_e3"])]
        if len(pool) != 50 - sampling["files"][stem]["pool_sizes"]["e0_e3"]:
            raise ValueError(f"Common candidate pool differs from the frozen sample: {stem}")
        for track in rng.sample(pool, 4):
            manifest.append({"id": f"M{len(manifest) + 1:03d}", "stem": stem, "base": "e0",
                             "track_id": track_id(track), "roles": ["common"], "image_status": "missing_source"})
    primary = [row for row in manifest if {"decision", "common"}.intersection(row["roles"])]
    rng.shuffle(primary)
    supplemental = [row for row in manifest if row not in primary]
    answers = {row["id"]: row for row in form["labels"]}
    form["labels"] = [answers.get(row["id"], {"id": row["id"], "label": "", "object_group": "", "note": ""})
                      for row in primary + supplemental]
    guide_path = reviewer / "REVIEW.md"
    intro, found, sections = guide_path.read_text(encoding="utf-8").partition("## 조합 비교\n")
    _, following, tail = sections.partition("## 현재 기준 재판독")
    if not found or not following:
        raise ValueError("Expected review sections")
    intro = intro.replace("진행 중인 372건과 S01·R415를 끝낸 뒤 이 자료를 봅니다. ", "")
    lines = [f"- [{row['id']}]({row['id']}.png)" if row["image_status"] == "ready"
             else f"- {row['id']} · 원본 경로 복구 후 제공" for row in primary]
    (private / "PROTOCOL.md").write_text(PROTOCOL, encoding="utf-8")
    sampling["common_seed"] = 20261126
    write_json(private / "sampling.json", sampling)
    write_json(private / "manifest.json", manifest)
    write_json(form_path, form)
    guide_path.write_text(intro + "## 조합 비교\n\n" + "\n".join(lines) + "\n\n" + following + tail,
                          encoding="utf-8")
    print(f"{len(primary)} comparison cards including common candidates")


def resume(args):
    private, reviewer = args.output / "internal", args.output / "reviewer"
    manifest = read(private / "manifest.json")
    datasets, cache, missing = all_runs(), {}, []
    for row in manifest:
        if row["image_status"] == "ready":
            continue
        stem, base, tid = row["stem"], row["base"], row["track_id"]
        folder = args.october_dir if stem in OCTOBER else PROJECT / "data/experiments/raw" / stem[:8]
        path = folder / f"{stem}.att"
        if not path.is_file():
            missing.append({"id": row["id"], "att_path": str(path)})
            continue
        if stem not in cache:
            cache[stem] = open_frames(path, datasets[stem]["frames"]["total_att_frames"])
        track = next(t for t in datasets[stem][base] if track_id(t) == tid)
        write_png(reviewer / f"{row['id']}.png", context_strip(cache[stem], track))
        row["image_status"] = "ready"
        guide_path = reviewer / "REVIEW.md"
        text = guide_path.read_text(encoding="utf-8")
        tag = row["id"]
        text = text.replace(f"- {tag} · 원본 경로 복구 후 제공", f"- [{tag}]({tag}.png)")
        guide_path.write_text(text, encoding="utf-8")
    write_json(private / "manifest.json", manifest)
    write_json(private / "missing_sources.json", missing)
    print(f"{len(missing)} images awaiting ATT sources")


def comparison_counts(answers, excluded_groups):
    kept = [row for row in answers if row.get("object_group", "").strip() not in excluded_groups]
    road_groups = {(bool(group), group or row["id"]) for row in kept if row["label"] == "road"
                   for group in (row.get("object_group", "").strip(),)}
    return {
        "road_objects": len(road_groups),
        "vehicle_uncertain_tracks": sum(row["label"] in {"vehicle", "uncertain"} for row in kept),
        "cover_tracks": sum(row["label"] == "cover" for row in kept),
    }


def weighted_comparison(rows, answers, files):
    methods = ("e0_e3", "e1_e3")
    metrics = ("road_objects", "vehicle_uncertain_tracks", "cover_tracks")
    results = {}
    conflicts = []
    for stem, stratum in files.items():
        cards = [r for r in rows if r["stem"] == stem]
        common = [answers[r["id"]] for r in cards if "common" in r["roles"]]
        if len(common) != 4:
            raise ValueError(f"Expected four common judgments: {stem}")
        arms = {m: [answers[r["id"]] for r in cards if r.get("method") == m and "decision" in r["roles"]]
                for m in methods}
        groups = {}
        for r in cards:
            if {"common", "decision"}.intersection(r["roles"]):
                answer = answers[r["id"]]
                group = answer.get("object_group", "").strip()
                if group:
                    groups.setdefault(group, {})[r["id"]] = answer["label"]
        conflict_groups = {group for group, members in groups.items() if len(set(members.values())) > 1}
        for group in sorted(conflict_groups):
            members = groups[group]
            conflicts.append({"file": stem, "group": group, "labels": sorted(set(members.values())),
                              "candidate_labels": members})
        arm_groups = {m: {r.get("object_group", "").strip() for r in arm} - {""}
                      for m, arm in arms.items()}
        common_groups = {r.get("object_group", "").strip() for r in common} - {""}
        shared = arm_groups["e0_e3"] & arm_groups["e1_e3"]
        common_links = common_groups & (arm_groups["e0_e3"] | arm_groups["e1_e3"])
        common_road = sum(r["label"] == "road" for r in common)
        result = {"common_road": common_road, "common_sample": len(common),
                  "common_difference_groups": sorted(common_links),
                  "excluded_cross_arm_groups": sorted(shared), "arms": {}}
        for method, arm in arms.items():
            n, pool = len(arm), stratum["pool_sizes"][method]
            if n != stratum["sample_per_method"] or (pool and not n):
                raise ValueError(f"Missing or unbalanced difference sample: {stem}")
            counts = Counter(r["label"] for r in arm)
            values = comparison_counts(arm, shared)
            sensitivity = comparison_counts(arm, shared | conflict_groups)
            group_ids = [r.get("object_group", "").strip() for r in arm]
            result["arms"][method] = {
                "pool": pool, "sample": n, "common_pool": 50 - pool, "sample_track_labels": dict(counts),
                "common_linked_difference_tracks": sum(group in common_links for group in group_ids),
                "excluded_cross_arm_tracks": sum(group in shared for group in group_ids),
                "additional_conflict_tracks_excluded": sum(group in conflict_groups - shared for group in group_ids),
                "unweighted": values,
                "weighted": {key: value * pool / n if n else 0.0 for key, value in values.items()},
                "weighted_without_conflicts": {key: value * pool / n if n else 0.0
                                               for key, value in sensitivity.items()},
                "top50_road_fraction": ((50 - pool) * common_road / len(common)
                                        + (pool * counts["road"] / n if n else 0)) / 50,
            }
        results[stem] = result

    included = [r for stem, r in results.items() if stem != "20260818_003507"]
    if len(included) != 12:
        raise ValueError("Expected the 12 frozen comparison files")
    indices = np.random.default_rng(20261127).integers(0, len(included), size=(10000, len(included)))

    def estimate(weight_key, difference_key):
        for result in included:
            result[difference_key] = {
                key: result["arms"]["e1_e3"][weight_key][key] - result["arms"]["e0_e3"][weight_key][key]
                for key in metrics
            }
        estimates = {}
        for key in metrics:
            per_file = np.asarray([r[difference_key][key] for r in included])
            estimates[key] = {"weighted_total": float(per_file.sum()),
                              "bootstrap_90": np.quantile(per_file[indices].sum(axis=1), (0.05, 0.95)).tolist()}
        passes = (estimates["road_objects"]["weighted_total"] >= 0
                  and estimates["vehicle_uncertain_tracks"]["bootstrap_90"][1] < 0)
        return estimates, "e1_e3_development_candidate" if passes else "e0_e3_development_candidate"

    differences, primary = estimate("weighted", "weighted_difference")
    sensitivity, alternate = estimate("weighted_without_conflicts", "weighted_difference_without_conflicts")
    reasons = []
    if primary != alternate:
        reasons.append("decision_changes_without_conflicts")
    if any(c["file"] != "20260818_003507" and {"road", "vehicle"} <= set(c["labels"]) for c in conflicts):
        reasons.append("road_and_vehicle_in_same_group")
    return {
        "by_file": results, "weighted_differences": differences,
        "decision": "defer_review_quality" if reasons else primary,
        "decision_with_conflicts": primary,
        "sensitivity_without_conflicts": {"weighted_differences": sensitivity, "decision": alternate},
        "deferral_reasons": reasons, "conflicting_group_count": len(conflicts),
        "quality_conflicts": conflicts, "lower_rank_road_fraction": 51 / 390,
        "common_difference_group_count": sum(len(r["common_difference_groups"]) for r in included),
        "common_linked_difference_tracks": {m: sum(r["arms"][m]["common_linked_difference_tracks"]
                                                  for r in included) for m in methods},
        "unweighted_totals": {m: {key: sum(r["arms"][m]["unweighted"][key] for r in included)
                                   for key in metrics} for m in methods},
        "top50_road_fraction": {m: sum(r["arms"][m]["top50_road_fraction"] for r in included) / len(included)
                               for m in methods},
    }


def score(args):
    rows = read(args.output / "internal/manifest.json")
    form = read(args.output / "reviewer/labels.json")
    answers = {r["id"]: r for r in form["labels"]}
    if any(r["image_status"] != "ready" for r in rows):
        raise ValueError("Restore missing source images before scoring")
    if (form["reviewer_type"] != "human" or len(answers) != len(form["labels"])
            or set(answers) != {r["id"] for r in rows} or any(r["label"] not in CLASSES for r in answers.values())):
        raise ValueError("Complete the human review before scoring")
    comparison = weighted_comparison(rows, answers, read(args.output / "internal/sampling.json")["files"])
    historical = [row for row in rows if "historical_road" in row["roles"]]
    new_road = [row for row in historical if answers[row["id"]]["label"] == "road"]
    e4e5 = read(OUTPUT / "e4-e5-fixed-e3-20261117/comparison.json")
    retained = {method: {
        "current_road_denominator": len(new_road),
        "exact_ids_selected": sum(row["track_id"] in e4e5["files"][row["stem"]]["methods"][method]["track_ids"]
                                  for row in new_road),
    } for method in e4e5["totals"]}
    write_json(args.output / "internal/scored.json", {
        **comparison, "historical_13_current_labels": dict(Counter(
            answers[row["id"]]["label"] for row in historical)), "e4_e5_current_road_retention": retained,
        "classified": [{**r, **answers[r["id"]]} for r in rows],
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True)
    for fn in (budget, prepare, add_common, resume, score):
        command = commands.add_parser(fn.__name__.replace("_", "-"))
        command.add_argument("output", type=Path)
        if fn in (prepare, resume):
            command.add_argument("--october-dir", type=Path, default=Path("E:/heatpipe/datasets_TB/1st"))
        command.set_defaults(run=fn)
    args = parser.parse_args()
    args.run(args)


if __name__ == "__main__":
    main()
