"""Stage PI startup and powered ANN runs with digital exports and per-file digests."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import datetime
import gzip
import hashlib
import json
from pathlib import Path
import shutil
import subprocess


FILES = ("run.json", "msp.csv", "pi.csv", "f280.csv", "digital.csv")
DIGITAL_FIELDS = ("rows", "invalid_rows", "time_reversals", "first_ns", "last_ns",
                  "rows_in_window", "hall_edges", "gate_edges", "nfault_low_markers",
                  "sync_period_median_us", "sync_width_median_us", "channel_change_mask",
                  "window_any_high_mask", "window_all_high_mask", "file_change_mask")


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def table(path, rows):
    fields = list(dict.fromkeys(key for row in rows for key in row))
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def stage_run(task):
    source, root, dataset, scanner, campaign, meta = task
    relative = Path("runs") / campaign / source.parent.name / source.name
    destination = dataset / relative
    destination.mkdir(parents=True)
    run_id = meta["run_id"]
    for name in FILES[:-1]:
        shutil.copyfile(source / name, destination / name)
    raw = source / "digital.csv"
    packed = destination / "digital.csv.gz"
    start = datetime.fromisoformat(meta["scheduled_start_utc"])
    start_ns = round(start.timestamp() * 1000) * 1_000_000
    end_ns = start_ns + round(meta["duration_s"] * 1e9)
    decoded_hash = hashlib.sha256()
    with subprocess.Popen([scanner, "-", str(start_ns), str(end_ns)],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as scan:
        with raw.open("rb") as stream, packed.open("wb") as output:
            with gzip.GzipFile(filename="", fileobj=output, mode="wb",
                               mtime=0, compresslevel=1) as zipped:
                for block in iter(lambda: stream.read(4 * 1024 * 1024), b""):
                    scan.stdin.write(block)
                    decoded_hash.update(block)
                    zipped.write(block)
        scan.stdin.close()
        values = scan.stdout.read().decode("ascii").split()
        if scan.wait() != 0:
            raise RuntimeError(f"Digital scan failed for {run_id}")
    digital = dict(run_id=run_id, **dict(zip(DIGITAL_FIELDS, values, strict=True)))
    digital["digital_first_s"] = round((int(digital["first_ns"]) - start_ns) / 1e9, 6)
    digital["digital_last_s"] = round((int(digital["last_ns"]) - start_ns) / 1e9, 6)
    raw_sha256 = decoded_hash.hexdigest()
    manifest = [
        dict(run_id=run_id, relative_path=path.relative_to(dataset).as_posix(),
             bytes=path.stat().st_size, sha256=digest(path),
             decoded_bytes=raw.stat().st_size if path == packed else "",
             decoded_sha256=raw_sha256 if path == packed else "")
        for path in sorted(destination.iterdir())
    ]
    index = dict(run_id=run_id, campaign=campaign, condition=meta["test_id"],
                 repeat=source.name, relative_directory=relative.as_posix(),
                 source_relative_directory=source.relative_to(root).as_posix(),
                 scheduled_start_utc=meta["scheduled_start_utc"], command_rpm=meta["command_value"],
                 load_condition=meta["load_condition"], msp_firmware_build=meta["msp_firmware_build"],
                 f280_firmware_build=meta["f280_firmware_build"], recorder_status=meta["status"],
                 digital_rows=digital["rows"], digital_first_s=digital["digital_first_s"],
                 digital_last_s=digital["digital_last_s"], duration_s=meta["duration_s"],
                 digital_quality="review" if int(digital["invalid_rows"]) or
                 int(digital["time_reversals"]) or int(digital["rows"]) == 0 or
                 digital["digital_first_s"] > 0 or digital["digital_last_s"] < meta["duration_s"] - 1
                 else "pass")
    print(f"{run_id}  {packed.stat().st_size / 1e6:.1f} MB  {index['digital_quality']}", flush=True)
    return index, digital, manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pi_root", type=Path)
    parser.add_argument("ann_root", type=Path)
    parser.add_argument("existing_index", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("digital_scanner", type=Path)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    with args.existing_index.open(newline="", encoding="utf-8-sig") as stream:
        seen = {row["run_id"] for row in csv.DictReader(stream)}
    tasks = []
    for campaign, root in (("pi_normal_startup", args.pi_root), ("ann_paired_bench", args.ann_root)):
        for info in sorted(root.glob("*/*/run.json")):
            meta = json.loads(info.read_text(encoding="utf-8-sig"))
            run_id = meta["run_id"]
            if run_id in seen:
                raise ValueError(f"Duplicate run identity {run_id}")
            seen.add(run_id)
            missing = [name for name in FILES if not (info.parent / name).is_file()]
            if missing:
                raise ValueError(f"{run_id}: missing {missing}")
            tasks.append((info.parent, root, args.output, args.digital_scanner.resolve(), campaign, meta))
    if not tasks:
        parser.error("No captures found")
    args.output.mkdir(parents=True)
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        results = list(pool.map(stage_run, tasks))
    table(args.output / "run_index.csv", [index for index, _, _ in results])
    table(args.output / "digital_quality.csv", [digital for _, digital, _ in results])
    table(args.output / "file_manifest.csv", [row for _, _, files in results for row in files])
    print(f"Staged {len(results)} runs.", flush=True)


if __name__ == "__main__":
    main()
