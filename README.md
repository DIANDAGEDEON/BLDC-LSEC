# BLDC-LSEC companion code

Acquisition, verification, and analysis code for the **Trapezoidal BLDC Motors Low-Speed Sensorless Estimation and Control Dataset (BLDC-LSEC)**. The unified Zenodo dataset contains 358 experimental runs. The dataset's Zenodo record links to the version of this code used for the release.

The software uses Python 3.11 or later. Matplotlib 3.10.9 is used for figure generation. Serial acquisition uses pySerial, and building the optional digital scanner requires a C++17 compiler.

## Verify the unified dataset

From the repository directory, run the verifier on the downloaded ZIP or the extracted dataset folder.

```text
python verify_bldc_lsec.py "BLDC_LSEC.zip"
```

The verifier checks the catalog, run structure, measurement hashes, decoded digital streams, telemetry keys, and duplicate recording content.

## Reproduce the results

Extract the ZIP so the inner `BLDC_LSEC/` directory is accessible. In the examples below, paths are relative to this repository. You can also pass absolute paths.

```text
python reproduce_baseline.py "BLDC_LSEC" "results/baseline"
python ann/review_ann_results.py "BLDC_LSEC/runs/ann_paired_bench" "BLDC_LSEC/derived/build_manifest.json" "results/ann"
python -m pip install matplotlib==3.10.9
python ann/plot_ann_comparison.py "BLDC_LSEC" "results/ann/ann_load_response.pdf"
```

The baseline script regenerates the original 244-run and PI condition tables and checks their values against the published tables in `derived/`. Use `--figures` to render the original summary figures. The ANN script reproduces the powered comparison of PI-only feedback (shadow runs) and ANN-assisted PI (active runs). The plot shows all six eligible loaded pairs at 500 rpm.

## Source and model provenance

| Path | Contents |
| --- | --- |
| `baseline/` | Original acquisition revisions, run analysis, and digital verification tools |
| `ann/` | ANN bench acquisition, MATLAB training and export, powered comparison scripts, and fixed-point model artifacts |
| `ann/model/` | Frozen model, exported C headers, and replay fixtures |

The acquisition files retain the archived bytes so their SHA-256 hashes can be matched to the captured run manifests. For the original support files, see the [Version 2.0.0 software archive](https://doi.org/10.5281/zenodo.24847980). The [Version 3.0.0 ANN software archive](https://doi.org/10.5281/zenodo.25639186) includes the full frozen `training/` table and split used for MATLAB retraining. Use that folder as the first argument to `train_embedded_trim` with a separate output directory in MATLAB R2025b with Deep Learning Toolbox.

The software is distributed under the [MIT license](LICENSE). The measurements are distributed separately under CC BY 4.0.
