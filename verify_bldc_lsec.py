"""Verify a unified BLDC-LSEC ZIP or extracted dataset using Python 3.11+."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from contextlib import contextmanager
import csv
import gzip
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
from zipfile import ZipFile


BASE = {"run.json", "msp.csv", "f280.csv", "digital.csv.gz"}
BLOCK = 2**20


def require(condition, message):
    if not condition:
        raise ValueError(message)


def safe(name):
    path = PurePosixPath(name)
    return (bool(name) and name == path.as_posix() and not path.is_absolute()
            and all(part not in ("", "..") and ":" not in part and "\\" not in part for part in path.parts))


class Dataset:
    def __init__(self, path):
        self.path = path
        self.archive = not path.is_dir()
        self.prefix = "BLDC_LSEC/"

    @contextmanager
    def reader(self):
        if self.archive:
            with ZipFile(self.path) as archive:
                yield lambda name: archive.open(self.prefix + name)
        else:
            yield lambda name: (self.path / Path(name)).open("rb")

    def members(self):
        if self.archive:
            with ZipFile(self.path) as archive:
                items = archive.infolist()
                require(all(not item.is_dir() and item.filename.startswith(self.prefix) for item in items),
                        "ZIP entries must be files under the BLDC_LSEC/ root")
                names = [item.filename.removeprefix(self.prefix) for item in items]
        else:
            names = [item.relative_to(self.path).as_posix() for item in self.path.rglob("*") if item.is_file()]
        require(all(map(safe, names)), "Unsafe archive path")
        require(len(names) == len({name.casefold() for name in names}), "Duplicate or case-colliding paths")
        return set(names)


def table(open_file, name):
    with open_file(name) as raw, io.TextIOWrapper(raw, encoding="utf-8-sig", newline="") as text:
        return list(csv.DictReader(text, strict=True))


def unique(rows, key):
    result = {row[key]: row for row in rows}
    require(len(result) == len(rows) and "" not in result, f"Duplicate or blank {key}")
    return result


def sha(data):
    return hashlib.sha256(data).hexdigest()


class HashedReader:
    def __init__(self, source):
        self.source = source
        self.digest = hashlib.sha256()
        self.size = 0

    def read(self, size=-1):
        block = self.source.read(size)
        self.digest.update(block)
        self.size += len(block)
        return block


def check_digital(raw, expected, index, dictionary):
    source = HashedReader(raw)
    with gzip.GzipFile(fileobj=source) as stream:
        header = stream.readline()
        decoded = hashlib.sha256(header)
        size = len(header)
        lines = header.count(b"\n")
        last = header[-1:]
        labels = next(csv.reader([header.decode("utf-8-sig").strip()]))
        require(len(labels) == 9 and labels[0] == "Time [s]" and labels[-1] == "nFault"
                and len(set(labels)) == 9 and set(labels).issubset(dictionary["digital.csv.gz"]),
                f"Unexpected digital channel header: {expected['relative_path']}")
        while block := stream.read(BLOCK):
            decoded.update(block)
            size += len(block)
            lines += block.count(b"\n")
            last = block[-1:]
    rows = lines + int(last != b"\n") - 1
    require(size == int(expected["decoded_bytes"]) and decoded.hexdigest() == expected["decoded_sha256"],
            f"Decoded digest or size mismatch: {expected['relative_path']}")
    require(rows == int(index["digital_rows"]), f"Decoded digital row count differs for {index['run_id']}")
    return source.size, source.digest.hexdigest(), rows, size


def packet_keys(data, name, run_id, dictionary):
    reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
    fields = reader.fieldnames or []
    required = {"run_id", "sample_index"}
    if name != "pi.csv":
        required.add("raw")
    require(len(fields) == len(set(fields)) and required <= set(fields)
            and set(fields) <= dictionary[name], f"Undocumented or invalid header in {run_id}/{name}")
    keys, rows = [], []
    fingerprint = hashlib.sha256()
    for row in reader:
        require(None not in row and None not in row.values() and row["run_id"] == run_id,
                f"Invalid row or run ID in {run_id}/{name}")
        keys.append(int(row["sample_index"]))
        rows.append(row)
        if "raw" in fields:
            fingerprint.update((row["raw"] + "\n").encode("utf-8"))
    require(keys and keys == list(range(len(keys))), f"Packet sequence key mismatch in {run_id}/{name}")
    return keys, rows, fingerprint.hexdigest()


def verify_run(dataset, index, files, dictionary):
    run_id = index["run_id"]
    snapshots = {}
    digital_rows = digital_bytes = 0
    with dataset.reader() as open_file:
        for file in files:
            relative = file["relative_path"]
            name = PurePosixPath(relative).name
            with open_file(relative) as raw:
                if name == "digital.csv.gz":
                    size, digest, digital_rows, digital_bytes = check_digital(raw, file, index, dictionary)
                else:
                    data = raw.read()
                    size, digest = len(data), sha(data)
                    snapshots[name] = data
                require(size == int(file["bytes"]) and digest == file["sha256"],
                        f"Archived digest or size mismatch: {relative}")
    info = json.loads(snapshots["run.json"].decode("utf-8-sig"))
    require(set(info) <= dictionary["run.json"], f"Undocumented run.json field: {run_id}")
    for field in ("run_id", "command_kind", "load_condition", "scheduled_start_utc",
                  "msp_firmware_build", "f280_firmware_build"):
        require(str(info[field]) == index[field], f"Metadata field {field} disagrees: {run_id}")
    require(float(info["command_value"]) == float(index["command_value"]), f"Command value differs: {run_id}")
    require(float(info["nominal_vdc_V"]) == float(index["nominal_vdc_V"]), f"Bus voltage differs: {run_id}")
    controller_keys, _, msp_hash = packet_keys(snapshots["msp.csv"], "msp.csv", run_id, dictionary)
    encoder_keys, _, f280_hash = packet_keys(snapshots["f280.csv"], "f280.csv", run_id, dictionary)
    pi_count = 0
    if "pi.csv" in snapshots:
        pi_keys, pi_rows, _ = packet_keys(snapshots["pi.csv"], "pi.csv", run_id, dictionary)
        require(controller_keys == pi_keys, f"Controller and PI packet keys differ: {run_id}")
        require(all(row["control_mode"] == "1" and float(row["target_rpm"]) == float(info["command_value"])
                    for row in pi_rows), f"PI mode or target differs: {run_id}")
        pi_count = len(pi_keys)
    return run_id, msp_hash, f280_hash, len(controller_keys), len(encoder_keys), pi_count, digital_rows, digital_bytes


def verify(dataset, workers):
    names = dataset.members()
    with dataset.reader() as open_file:
        with open_file("catalog_sha256.txt") as raw:
            entries = [line.split("  ", 1) for line in raw.read().decode("ascii").splitlines()]
        catalogs = {name: digest for digest, name in entries}
        require(len(catalogs) == len(entries), "Duplicate catalog filenames")
        for name, digest in catalogs.items():
            require(safe(name) and not name.startswith("runs/"), f"Invalid catalog path {name}")
            with open_file(name) as raw:
                require(sha(raw.read()) == digest, f"Catalog SHA-256 mismatch: {name}")
        index = unique(table(open_file, "run_index.csv"), "run_id")
        manifest = unique(table(open_file, "file_manifest.csv"), "relative_path")
        require(names == {"catalog_sha256.txt", *catalogs, *manifest}
                and not catalogs.keys() & manifest.keys(), "Archive, catalog, and manifest coverage differ")
        dictionary = defaultdict(set)
        for row in table(open_file, "data_dictionary.csv"):
            require(row["field"] not in dictionary[row["file"]], f"Duplicate dictionary key: {row}")
            dictionary[row["file"]].add(row["field"])
        selection = table(open_file, "selection.csv")
        selected = unique([r for r in selection if r["included"] == "1"], "run_id")
        require(set(selected) == set(index), "Selection and run index disagree")
        audit = unique(table(open_file, "digital_quality.csv"), "run_id")
        require(set(audit) == set(index), "Digital audit and run index disagree")
        overlap = unique(table(open_file, "provenance/overlapping_runs.csv"), "run_id")
        require(set(overlap) == {key for key, row in index.items() if "mendeley_v1" in row["source_snapshots"]},
                "Version 1 provenance mismatch")
        ann = unique(table(open_file, "derived/ann_run_metrics.csv"), "run_id")
        require(set(ann) == {key for key, row in index.items() if row["campaign"] == "ann_paired_bench"},
                "ANN metrics and run index disagree")
        pairs = table(open_file, "derived/ann_matched_runs.csv")
        pair_ids = [r[k] for r in pairs for k in ("pi_run_id", "ann_run_id") if r[k]]
        require(len(pair_ids) == len(ann) and set(pair_ids) == set(ann), "Pair table and ANN metrics disagree")
    by_run = defaultdict(list)
    for path, file in manifest.items():
        require(safe(path) and file["run_id"] in index and
                str(PurePosixPath(path).parent) == index[file["run_id"]]["relative_directory"],
                f"Manifest file assigned to wrong run: {path}")
        by_run[file["run_id"]].append(file)
    directories = set()
    encoded_payloads, decoded_payloads = set(), set()
    for run_id, row in index.items():
        directory = PurePosixPath(row["relative_directory"])
        require(safe(row["relative_directory"]) and len(directory.parts) == 4
                and directory.parts == ("runs", row["campaign"], row["condition"], row["repeat"])
                and row["relative_directory"] == selected[run_id]["relative_directory"],
                f"Directory hierarchy mismatch: {run_id}")
        require(str(directory).casefold() not in directories, f"Duplicate run directory: {directory}")
        directories.add(str(directory).casefold())
        kind = row["command_kind"]
        require(kind in ("gui_duty_pct", "speed_rpm"), f"Unknown command kind: {run_id}")
        expected = BASE | ({"pi.csv"} if kind == "speed_rpm" else set())
        files = {PurePosixPath(file["relative_path"]).name: file for file in by_run[run_id]}
        require(set(files) == expected, f"Wrong run files: {run_id}")
        digital = files["digital.csv.gz"]
        require(digital["sha256"] not in encoded_payloads and digital["decoded_sha256"] not in decoded_payloads,
                f"Repeated digital signal payload: {run_id}")
        encoded_payloads.add(digital["sha256"])
        decoded_payloads.add(digital["decoded_sha256"])
        quality = audit[run_id]
        require(quality["rows"] == row["digital_rows"] and int(quality["malformed"]) == 0 and
                int(quality["backwards"]) == 0 and int(quality["rows_in_window"]) > 0,
                f"Digital audit failure: {run_id}")
    print(f"Checking {len(index)} runs and {len(manifest)} measurement files.", flush=True)
    results = []
    with ProcessPoolExecutor(max_workers=workers) as pool:
        tasks = [pool.submit(verify_run, dataset, row, by_run[run_id], dictionary)
                 for run_id, row in index.items()]
        try:
            for task in as_completed(tasks):
                results.append(task.result())
                if len(results) % 30 == 0:
                    print(f"Verified {len(results)}/{len(index)} runs.", flush=True)
        except Exception:
            for pending in tasks:
                pending.cancel()
            raise
    for col, signal in ((1, "MSP430"), (2, "F280 encoder")):
        checks = defaultdict(list)
        for row in results:
            checks[row[col]].append(row[0])
        duplicates = [items for items in checks.values() if len(items) > 1]
        require(not duplicates, f"{signal} raw packet sequence repeated across runs: {duplicates}")
    totals = list(map(sum, zip(*(row[3:] for row in results))))
    return {
        "runs": len(index),
        "campaigns": Counter(row["campaign"] for row in index.values()),
        "measurement_files": len(manifest),
        "catalogued_support_files": len(catalogs),
        "attempts_in_selection": len(selection),
        "excluded_attempts": len(selection) - len(selected),
        "baseline_overlapping_runs": len(overlap),
        "baseline_equivalent_original_files": sum(int(row["original_files_matched"]) for row in overlap.values()),
        "repeat_payloads_with_distinct_run_ids": 0,
        "controller_packets": totals[0],
        "encoder_packets": totals[1],
        "pi_packets": totals[2],
        "digital_transition_rows": totals[3],
        "decoded_digital_bytes": totals[4],
        "abbreviated_digital_runs": [r["run_id"] for r in index.values() if r["digital_coverage"] == "abbreviated"],
        "ann_pair_status": Counter(row["status"] for row in pairs),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    summary = json.dumps(verify(Dataset(args.dataset), args.workers), indent=2) + "\n"
    if args.report:
        args.report.write_text(summary, encoding="utf-8")
    print(summary, end="")


if __name__ == "__main__":
    main()
