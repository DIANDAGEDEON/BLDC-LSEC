"""Reproduce the original fixed-duty and PI tables from the unified BLDC-LSEC dataset."""

import argparse
from pathlib import Path

from baseline.analyze_release import figures, rows, summarize


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path, help="Extracted BLDC_LSEC directory")
    parser.add_argument("output", type=Path)
    parser.add_argument("--figures", action="store_true", help="Also render the original figures using Matplotlib")
    args = parser.parse_args()
    dataset = args.dataset.resolve()
    output = args.output.resolve()
    if output.is_relative_to(dataset) or dataset.is_relative_to(output):
        parser.error("Choose a separate output folder outside the dataset tree")
    index = {
        row["run_id"]: row
        for row in rows(dataset / "run_index.csv")
        if row["campaign"] in {"No_Load", "At_Load", "PI_Controller"}
    }
    supplied = rows(dataset / "derived" / "run_metrics.csv")
    ordered_ids = [row["run_id"] for row in supplied]
    if len(index) != len(ordered_ids) or set(index) != set(ordered_ids):
        raise ValueError("The fixed-duty and coupled PI metrics do not match the run index")
    ordered = [index[run_id] for run_id in ordered_ids]
    folders = {row["run_id"]: (dataset / row["relative_directory"]).resolve() for row in ordered}
    if any(not folder.is_relative_to(dataset) for folder in folders.values()):
        raise ValueError("A run path points outside the dataset")
    metrics = summarize(ordered, folders, output)
    for name in ("run_metrics.csv", "pi_conditions.csv"):
        if rows(output / name) != rows(dataset / "derived" / name):
            raise ValueError(f"Regenerated values differ from the supplied {name}")
    if args.figures:
        figures(ordered, folders, output, metrics)
    print(f"Reproduced and verified the original tables for {len(metrics)} runs.")


if __name__ == "__main__":
    main()
