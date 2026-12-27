"""Score paired motor runs using independent encoder speed and stopwatch windows."""
import argparse
from bisect import bisect_right
import csv
from datetime import datetime
import json
from pathlib import Path
from statistics import mean, pstdev


def read(path):
    with path.open(newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def time_s(row, origin, field, divisor=1):
    return (datetime.fromisoformat(row["capture_start_utc"])-origin).total_seconds()+float(row[field])/divisor


def encode(rows, origin):
    for a,b in zip(rows,rows[1:]):
        dt=(int(b["ms"])-int(a["ms"]))%2**32
        if 150 <= dt <= 300:
            delta=(int(b["encoder_count_unwrapped"])-int(a["encoder_count_unwrapped"])+2**31)%2**32-2**31
            yield time_s(b,origin,"host_elapsed_s"), 15*delta/dt


def band_entry(rows, start, target):
    first=previous=None
    for t,rpm in rows:
        if not start <= t <= 95:
            continue
        if abs(rpm-target) > target*0.02:
            first=None
        else:
            if first is None or t-previous > 0.35:
                first=t
            if t-first >= 2:
                return first
        previous=t


def score(info_path):
    folder=info_path.parent
    meta=json.loads(info_path.read_text(encoding="utf-8-sig"))
    variant=meta["test_id"].split("_")[2]
    if variant not in ("Baseline","ANNShadow","ANNActive"):
        return
    m,pi,e=(read(folder/file) for file in ("msp.csv","pi.csv","f280.csv"))
    assert [(q["run_id"],q["sample_index"]) for q in m]==[(q["run_id"],q["sample_index"]) for q in pi], folder
    rpm=float(meta["command_value"])
    expect={"Baseline":None,"ANNShadow":"1","ANNActive":"2"}[variant]
    assert pi and all(float(q["target_rpm"])==rpm and q.get("ann_mode")==expect for q in pi),folder
    origin=datetime.fromisoformat(meta["scheduled_start_utc"])
    t_msp=[time_s(q,origin,"timestamp_us",1e6) for q in m]
    enc=list(encode(e,origin))
    active=[q for q in pi if q.get("ann_status")=="2"]
    loaded=meta["load_condition"]!="generator_coupled_dl24_off"
    pre=[v for t,v in enc if 25 <= t < 38]
    steady_windows=[("pre_step",pre)] if loaded else []
    steady=[v for t,v in enc if (55 if loaded else 25) <= t < 95]
    startup=[v for t,v in enc if 0<=t<25]
    faulted=any(q["fault"]!="0" for q in m)
    errors_fw=[]
    errors_ann=[]
    for t,v in enc:
        i=bisect_right(t_msp,t)-1
        if i>=0 and t-t_msp[i]<=0.20 and pi[i].get("ann_status")=="2" and pi[i]["speed_valid"]=="1":
            errors_fw.append(abs(v-float(pi[i]["filtered_rpm"])))
            errors_ann.append(abs(v-float(pi[i]["ann_estimate_rpm"])))
    result=dict(run_id=meta["run_id"],mode=variant,firmware=meta["msp_firmware_build"], recorded=meta["status"],
                repeat=folder.name,rpm=rpm,load=meta["load_condition"],faulted=faulted,
                startup_peak_rpm=round(max(startup),3) if startup else "",
                startup_min_signed_rpm=round(min(startup),3) if startup else "",
                ann_active_packets=len(active),
                ann_mode2_trim_nonzero_packets=sum(q.get("ann_mode")=="2" and
                    q.get("ann_feedback_used_rpm","0") not in ("0",q["filtered_rpm"]) for q in pi),
                ann_max_runtime_ms=max((int(q["ann_runtime_ms"]) for q in active),default=0) if expect else "",
                common_estimator_rows=len(errors_fw),
                common_fw_mae_rpm=round(mean(errors_fw),3) if errors_fw else "",
                common_ann_mae_rpm=round(mean(errors_ann),3) if errors_ann else "")
    steady_windows.append(("loaded" if loaded else "no_load",steady))
    for label,v in steady_windows:
        result[label+"_encoder_mean_rpm"]=round(mean(v),3) if v else ""
        result[label+"_absolute_error_pct"]=round(100*abs(mean(v)-rpm)/rpm,3) if v else ""
        result[label+"_ripple_rms_pct"]=round(100*pstdev(v)/rpm,3) if v else ""
    if loaded and pre:
        search=[q for q in enc if 38<=q[0]<55]
        if search:
            t_min,v_min=min(search,key=lambda q:q[1])
            entry=band_entry(enc,t_min,rpm)
            result.update(nominal_on_s=40,nominal_off_s=100,encoder_nadir_s=round(t_min,3),
                          droop_rpm=round(max(0,mean(pre)-v_min),3),
                          recovery_from_nadir_s="" if entry is None else round(entry-t_min,3),
                          approx_recovery_from_40s="" if entry is None else round(entry-40,3))
    return result


def main():
    p=argparse.ArgumentParser()
    p.add_argument("capture_root",type=Path)
    p.add_argument("output_csv",type=Path)
    p.add_argument("--paired-csv",type=Path)
    a=p.parse_args()
    results=[r for f in sorted(a.capture_root.rglob("run.json")) if (r:=score(f)) is not None]
    if not results:
        p.error("No matching bench runs.")
    fields=list(dict.fromkeys(k for row in results for k in row))
    with a.output_csv.open("w",newline="",encoding="utf-8") as f:
        writer=csv.DictWriter(f,fieldnames=fields)
        writer.writeheader()
        writer.writerows(results)
    if a.paired_csv:
        pairs={}
        for row in results:
            if row["mode"] not in ("ANNShadow","ANNActive"):
                continue
            key=(row["rpm"],row["load"],row["repeat"])
            group=pairs.setdefault(key,{})
            if row["mode"] in group:
                p.error(f"Duplicate {row['mode']} run for paired condition {key}.")
            group[row["mode"]]=row
        metrics=("no_load_absolute_error_pct","no_load_ripple_rms_pct",
                 "loaded_absolute_error_pct","loaded_ripple_rms_pct","droop_rpm",
                 "recovery_from_nadir_s","approx_recovery_from_40s")
        headers=["rpm","load","repeat","baseline","ann_active","status"]
        names=[*headers,*("ann_minus_pi_"+m for m in metrics)]
        with a.paired_csv.open("w",newline="",encoding="utf-8") as f:
            writer=csv.DictWriter(f,fieldnames=names)
            writer.writeheader()
            for (rpm,load,repeat),group in sorted(pairs.items()):
                pi=group.get("ANNShadow",{})
                ann=group.get("ANNActive",{})
                complete=bool(pi and ann)
                used=bool(ann and ann["ann_mode2_trim_nonzero_packets"])
                failed=complete and any(row["recorded"]!="recorded" or row["faulted"] for row in (pi,ann))
                status="missing_arm" if not complete else ("fault_or_incomplete" if failed else
                       ("paired" if used else "ann_never_applied_trim"))
                output=dict(rpm=rpm,load=load,repeat=repeat,baseline=pi.get("run_id",""),
                            ann_active=ann.get("run_id",""),status=status)
                if status=="paired":
                    for metric in metrics:
                        if pi.get(metric,"")!="" and ann.get(metric,"")!="":
                            output["ann_minus_pi_"+metric]=round(ann[metric]-pi[metric],3)
                writer.writerow(output)
    print(f"{len(results)} captures scored. Elapsed load application times are nominal.")


if __name__=="__main__":
    main()
