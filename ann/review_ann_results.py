"""Audit the powered ANN runs and produce matched comparisons by condition."""

import argparse
from bisect import bisect_right
from collections import Counter, defaultdict
from datetime import datetime
import json
from pathlib import Path
from statistics import mean, median

from score_ann_bench import encode, read, score, time_s
from stage_ann_runs import table


def sustained(rows, predicate, duration_s):
    start = previous = None
    for t, value in rows:
        if not predicate(value):
            start = None
        elif start is None or t - previous > 0.35:
            start = t
        elif t - start >= duration_s:
            return True
        previous = t
    return False


def inspect(path, builds):
    result = score(path)
    meta = json.loads(path.read_text(encoding="utf-8-sig"))
    controller, pi, encoder = (read(path.parent / name)
                               for name in ("msp.csv", "pi.csv", "f280.csv"))
    mode, rpm = result["mode"], result["rpm"]
    is_active = mode == "ANNActive"
    expected = builds[(mode, rpm)]
    if (meta["msp_firmware_build"] != expected or
            meta["f280_firmware_build"] != "f280049c-eqep2-encoder-relay-4ed50ad9feda"):
        raise ValueError(f"{result['run_id']}: unexpected declared firmware")
    for stream in (controller, pi, encoder):
        keys = {(row["run_id"], row["sample_index"]) for row in stream}
        if len(keys) != len(stream) or any(key[0] != meta["run_id"] for key in keys):
            raise ValueError(f"{result['run_id']}: inconsistent serial keys")
    if any(row["control_mode"] != "1" for row in pi):
        raise ValueError(f"{result['run_id']}: unexpected PI control mode")
    start = datetime.fromisoformat(meta["scheduled_start_utc"])
    enc = list(encode(encoder, start))
    msp_time = [time_s(row, start, "timestamp_us", 1e6) for row in controller]
    if any(a > b for a, b in zip(msp_time, msp_time[1:])) or any(
            a[0] > b[0] for a, b in zip(enc, enc[1:])):
        raise ValueError(f"{result['run_id']}: nonmonotonic serial time")
    loaded = result["load"] != "generator_coupled_dl24_off"
    lo = 55 if loaded else 25
    steady = [(t, value) for t, value in enc if lo <= t < 95]
    coverage = len(steady) / ((95 - lo) * 5)
    no_rotation = sustained(steady, lambda value: value < 0.5 * rpm, 2)
    qualified = [
        row for row, state in zip(pi, controller, strict=True)
        if state["state"] == "7" and row["speed_valid"] == "1" and row["ann_status"] == "2"
    ]
    trim = [int(row["ann_feedback_used_rpm"]) - int(row["filtered_rpm"])
            for row in qualified if int(row["ann_feedback_used_rpm"]) != 0]
    applied = sum(delta != 0 for delta in trim)
    if (not is_active and applied) or any(abs(delta) > 8 for delta in trim):
        raise ValueError(f"{result['run_id']}: unexpected ANN authority")
    baseline_errors, ann_errors, ages = [], [], []
    for t, value in enc:
        i = bisect_right(msp_time, t) - 1
        if i < 0 or t - msp_time[i] > 0.20:
            continue
        row = pi[i]
        if (controller[i]["state"], row["speed_valid"], row["ann_status"]) != ("7", "1", "2"):
            continue
        baseline_errors.append(abs(value - int(row["filtered_rpm"])))
        ann_errors.append(abs(value - int(row["ann_estimate_rpm"])))
        ages.append(t - msp_time[i])
    quality = []
    if result["recorded"] != "recorded" or coverage < 0.90:
        quality.append("recording_or_coverage")
    if result["faulted"]:
        quality.append("msp_fault")
    if no_rotation:
        quality.append("sustained_low_or_reverse_shaft_speed")
    if is_active and not applied:
        quality.append("no_applied_trim")
    result.update(
        scheduled_start_utc=meta["scheduled_start_utc"], command_confirmed=True,
        steady_encoder_samples=len(steady), steady_encoder_coverage_pct=round(100 * coverage, 2),
        steady_low_or_reverse_shaft_speed=no_rotation, eligible_for_metrics=not quality,
        quality_reason=";".join(quality), qualified_nonzero_trim_rows=applied,
        qualified_max_applied_trim_rpm=max(map(abs, trim), default=0),
        common_estimator_rows=len(ages), mean_alignment_age_ms=round(mean(ages)*1000, 1) if ages else "",
        common_fw_mae_rpm=round(mean(baseline_errors), 3) if ages else "",
        common_ann_mae_rpm=round(mean(ann_errors), 3) if ages else "",
    )
    return result


def pair_rows(runs):
    groups = defaultdict(dict)
    for row in runs:
        key = (row["rpm"], row["load"], row["repeat"])
        if row["mode"] in groups[key]:
            raise ValueError(f"Duplicate run in {key}")
        groups[key][row["mode"]] = row
    for (rpm, load, repeat), arms in sorted(groups.items()):
        row = dict(rpm=rpm, load=load, repeat=repeat, planned_repeat=int(repeat[3:]) <= 3)
        for label, mode in (("pi", "ANNShadow"), ("ann", "ANNActive")):
            arm = arms.get(mode, {})
            for field in ("run_id", "quality_reason"):
                row[f"{label}_{field}"] = arm.get(field, "")
        complete = len(arms) == 2
        eligible = complete and all(arm["eligible_for_metrics"] for arm in arms.values())
        row["status"] = "eligible" if eligible else ("outcome_flagged" if complete else "missing_arm")
        if complete:
            shadow, active = arms["ANNShadow"], arms["ANNActive"]
            row["first_mode"] = min(arms.values(), key=lambda arm: arm["scheduled_start_utc"])["mode"]
            row["arm_separation_minutes"] = round(abs((
                datetime.fromisoformat(active["scheduled_start_utc"]) -
                datetime.fromisoformat(shadow["scheduled_start_utc"])).total_seconds()) / 60, 2)
        prefix = "no_load" if load == "generator_coupled_dl24_off" else "loaded"
        fields = (f"{prefix}_absolute_error_pct", f"{prefix}_ripple_rms_pct",
                  "droop_rpm", "encoder_nadir_s", "recovery_from_nadir_s", "approx_recovery_from_40s")
        for field in fields:
            if eligible:
                pi_value, ann_value = shadow.get(field, ""), active.get(field, "")
                row[f"pi_{field}"] = pi_value
                row[f"ann_{field}"] = ann_value
                if pi_value != "" and ann_value != "":
                    row[f"ann_minus_pi_{field}"] = round(ann_value - pi_value, 3)
        yield row


def summarize(runs, pairs):
    modes = {}
    for mode in ("ANNShadow", "ANNActive"):
        arm = [row for row in runs if row["mode"] == mode]
        matched_rows = [row for row in arm if row["eligible_for_metrics"] and row["common_estimator_rows"]]
        modes[mode] = dict(n=len(arm), faults=sum(row["faulted"] for row in arm),
                           flagged=sum(not row["eligible_for_metrics"] for row in arm),
                           run_averaged_fw_mae_rpm=round(mean(row["common_fw_mae_rpm"] for row in matched_rows), 3),
                           run_averaged_ann_mae_rpm=round(mean(row["common_ann_mae_rpm"] for row in matched_rows), 3),
                           common_rows=sum(row["common_estimator_rows"] for row in matched_rows),
                           estimator_runs=len(matched_rows),
                           max_runtime_ms=max(row["ann_max_runtime_ms"] for row in arm),
                           max_observed_trim_rpm=max(row["qualified_max_applied_trim_rpm"] for row in arm),
                           runs_with_trim=sum(row["qualified_nonzero_trim_rows"] > 0 for row in arm))
    conditions = []
    for rpm, load in sorted({(row["rpm"], row["load"]) for row in pairs}):
        subset = [row for row in pairs if (row["rpm"], row["load"]) == (rpm, load)]
        eligible = [row for row in subset if row["status"] == "eligible"]
        prefix = "no_load" if load == "generator_coupled_dl24_off" else "loaded"
        values = dict(rpm=rpm, load=load, pair_status=dict(Counter(row["status"] for row in subset)))
        for label in ("pi", "ann"):
            error = [row[f"{label}_{prefix}_absolute_error_pct"] for row in eligible]
            ripple = [row[f"{label}_{prefix}_ripple_rms_pct"] for row in eligible]
            recovery = [row.get(f"{label}_recovery_from_nadir_s", "") for row in eligible]
            finite = [value for value in recovery if value != ""]
            values[label] = dict(error_pct=error, ripple_pct=ripple, recovery_s=finite,
                                 recovery_censored=len(recovery)-len(finite) if prefix == "loaded" else 0)
        conditions.append(values)
    selected = [row for row in pairs if row["status"] == "eligible"]
    return dict(modes=modes, pairs=dict(Counter(row["status"] for row in pairs)),
                planned=dict(Counter(row["status"] for row in pairs if row["planned_repeat"])),
                paired_order=dict(Counter(row["first_mode"] for row in pairs if "first_mode" in row)),
                median_separation_minutes=round(median(row["arm_separation_minutes"] for row in selected), 1),
                conditions=conditions)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture_root", type=Path)
    parser.add_argument("build_manifest", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    builds = {(row["variant"], row["rpm"]): row["msp_build"]
              for row in json.loads(args.build_manifest.read_text(encoding="utf-8-sig"))}
    paths = sorted(args.capture_root.glob("**/run.json"))
    if not paths:
        parser.error("No run manifests found")
    runs = [inspect(path, builds) for path in paths]
    pairs = list(pair_rows(runs))
    args.output.mkdir(parents=True, exist_ok=True)
    table(args.output / "ann_run_metrics.csv", runs)
    table(args.output / "ann_matched_runs.csv", pairs)
    summary = summarize(runs, pairs)
    (args.output / "ann_summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in summary.items() if key != "conditions"}, indent=2))


if __name__ == "__main__":
    main()
