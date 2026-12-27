"""Export MATLAB's speed correction and freeze a bit-exact C replay fixture."""
import argparse
import csv
import json
import math
from collections import defaultdict
from pathlib import Path
from statistics import mean


def rnd(x):
    return int(math.copysign(math.floor(abs(x) + 0.5), x))


def div(n, d):
    return (abs(n) + d // 2) // d if n >= 0 else -((abs(n) + d // 2) // d)


def clip(x, low, high):
    return min(high, max(low, x))


def flatten(x):
    return [v for row in x for v in row] if x and isinstance(x[0], list) else x


p = argparse.ArgumentParser()
p.add_argument("results", type=Path)
p.add_argument("header", type=Path)
args = p.parse_args()
spec = json.loads((args.results / "embedded_model.json").read_text())
arrays = dict(center=spec["center"], gain=spec["gainQ16"], bound=spec["bound"])
for i in range(1, 4):
    scale = 1 if i != 3 else spec["limit"]
    arrays[f"w{i}"] = [rnd(x * 1024 * scale) for x in flatten(spec[f"W{i}"])]
    b = spec[f"b{i}"]
    arrays[f"b{i}"] = [rnd(x * 262144 * scale) for x in (b if isinstance(b,list) else [b])]
atoms = ("#ifndef ANN_MODEL_DATA_H", "#define ANN_MODEL_DATA_H", "#include <stdint.h>", "")
lines = list(atoms)
for name, data in arrays.items():
    kind = "int16_t" if name.startswith("w") else "int32_t"
    assert all((-32768 <= v <= 32767) if kind=="int16_t" else abs(v)<2**30 for v in data)
    vals = ", ".join(str(rnd(x)) for x in data)
    lines.append(f"static const {kind} ann_{name}[{len(data)}] = {{{vals}}};")
lines.append("#endif")
assert all(0 < g and g*b < 1000000 for g,b in zip(arrays["gain"],arrays["bound"]))
for layer, n, maximum in ((1,8,1024),(2,8,8192),(3,4,8192)):
    w,b=arrays[f"w{layer}"], arrays[f"b{layer}"]
    assert max(abs(b[i])+maximum*sum(abs(a) for a in w[i*n:(i+1)*n]) for i in range(len(b))) < 2**30
args.header.write_text("\n".join(lines)+"\n",encoding="ascii")


def trim(raw):
    a = [clip(div(clip(v-c,-b,b)*g,256),-1024,1024)
         for v,c,b,g in zip(raw,arrays["center"],arrays["bound"],arrays["gain"])]
    for layer in (1,2,3):
        w,b=arrays[f"w{layer}"],arrays[f"b{layer}"]
        sums=[p+sum(x*y for x,y in zip(a,w[i*len(a):(i+1)*len(a)])) for i,p in enumerate(b)]
        a=[clip(div(s,1024),0,8192) for s in sums]
    return clip(div(sums[0],262144),-8,8)


fields=("period_rpm_q","period_delta_rpm_q","duty_centi_pct","duty_delta_centi_pct",
        "bemf_counts","bus_mv","feedback_age_ms","filter_innovation_rpm")
by_run=defaultdict(list)
with (args.results/"embedded_replay_inputs.csv").open(newline="") as data, \
     (args.results/"fixed_point_fixture.csv").open("w",newline="") as fixture:
    writer=csv.writer(fixture)
    for row in csv.DictReader(data):
        x=[int(float(row[key])) for key in fields]
        t=trim(x)
        writer.writerow([*x,t])
        enc,f=(float(row[k]) for k in ("encoder_rpm","firmware_rpm"))
        ft=clip(float(row["floating_trim_rpm"]),-8,8)
        by_run[row["run_id"]].append((abs(f-enc),abs(f+ft-enc),abs(f+t-enc),abs(t-ft)))
means=[tuple(map(mean,zip(*v))) for v in by_run.values()]
scores=list(map(mean,zip(*means)))
report=dict(runs=len(means),samples=sum(map(len,by_run.values())),
            firmware_mae_rpm=scores[0],floating_trim_mae_rpm=scores[1],
            fixed_point_trim_mae_rpm=scores[2],mean_quantization_delta_rpm=scores[3],
            replay_scope="Previously used campaign development split; open-loop per-frame replay without runtime slew.")
(args.results/"embedded_replay_summary.json").write_text(json.dumps(report,indent=2)+"\n")
print(report)
