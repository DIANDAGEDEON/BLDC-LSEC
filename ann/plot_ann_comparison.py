"""Plot the six eligible 500-rpm load-step pairs from the Version 3 extension."""

import argparse
from datetime import datetime
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.patches import Patch

from score_ann_bench import encode, read


def plot(dataset, output):
    runs = {row["run_id"]: row for row in read(dataset / "run_index.csv")}
    pairs = read(dataset / "derived" / "ann_matched_runs.csv")
    conditions = (
        ("0.100", (440, 520), range(440, 521, 20)),
        ("0.200", (140, 550), range(200, 501, 100)),
    )
    colors = {"pi": "#1E6593", "ann": "#B74721"}
    band_color = "#E1E8E4"
    plt.rcParams.update({
        "font.family": "DejaVu Sans", "font.size": 8.6,
        "axes.spines.top": False, "axes.spines.right": False,
        "axes.linewidth": 0.65, "pdf.fonttype": 42, "savefig.facecolor": "white",
    })
    fig, axs = plt.subplots(2, 3, figsize=(7.25, 3.72), sharex=True, sharey="row")
    fig.subplots_adjust(left=0.095, right=0.986, bottom=0.13, top=0.827, wspace=0.12, hspace=0.26)
    for i, (current, limits, ticks) in enumerate(conditions):
        relevant = sorted(
            (row for row in pairs if float(row["rpm"]) == 500 and row["status"] == "eligible"
             and row["load"] == f"generator_dl24_cc_{current}A"),
            key=lambda row: row["repeat"],
        )
        if [row["repeat"] for row in relevant] != ["Run01", "Run02", "Run03"]:
            raise ValueError(f"Expected three eligible 500-rpm pairs at {current} A")
        for j, (ax, pair) in enumerate(zip(axs[i], relevant, strict=True)):
            ax.axhspan(490, 510, color=band_color, zorder=0)
            ax.axvline(40, color="#4C5960", linestyle=":", linewidth=0.95, zorder=2)
            for arm in ("pi", "ann"):
                run = runs[pair[f"{arm}_run_id"]]
                start = datetime.fromisoformat(run["scheduled_start_utc"])
                encoder = read(dataset / run["relative_directory"] / "f280.csv")
                visible = [(t, n) for t, n in encode(encoder, start) if 35 <= t <= 70]
                if not visible or any(not limits[0] <= n <= limits[1] for _, n in visible):
                    raise ValueError(f"Speed plot range clips {run['run_id']}")
                times, speeds = zip(*visible)
                ax.plot(times, speeds, color=colors[arm], linewidth=1.08, zorder=3)
            ax.set(xlim=(35, 70), ylim=limits, xticks=(40, 50, 60, 70), yticks=ticks)
            ax.grid(axis="y", alpha=0.28, linewidth=0.55)
            ax.tick_params(length=2.5, width=0.65, pad=2)
            if i == 0:
                ax.set_title(f"Run {pair['repeat'][-2:]}", fontsize=9, pad=6)
            if j == 0:
                ax.set_ylabel(f"{current} A\nSpeed (rpm)")
    handles = [
        Line2D([], [], color=colors["pi"], label="PI only (shadow)"),
        Line2D([], [], color=colors["ann"], label="ANN-assisted PI"),
        Patch(facecolor=band_color, label="±2% speed band"),
        Line2D([], [], color="#4C5960", linestyle=":", label="Nominal load on"),
    ]
    fig.legend(handles=handles, loc="upper center", bbox_to_anchor=(0.53, 0.995),
               ncol=4, frameon=False, columnspacing=1.4, handlelength=1.7, handletextpad=0.55)
    fig.supxlabel("Elapsed host time (s)", x=0.54, y=0.017, fontsize=9)
    fig.savefig(output, metadata={"Title": "BLDC-LSEC Version 3 — powered load-step comparison"})
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    plot(args.dataset, args.output)


if __name__ == "__main__":
    main()
