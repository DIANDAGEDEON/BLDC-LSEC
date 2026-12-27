# BLDC-LSEC companion code

Acquisition, verification, and analysis code for the **Trapezoidal BLDC Motors Low-Speed Sensorless Estimation and Control Dataset (BLDC-LSEC)**. [Download and cite BLDC-LSEC Version 1.0.0 on Zenodo](https://doi.org/10.5281/zenodo.25672148). The dataset contains 358 experimental runs.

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

Use the recorder SHA-256 digests in the run manifests to identify the acquisition code for each recording. The files in `ann/training/` preserve the training table and the training, validation, and test assignments used to fit the fixed-point model. For retraining, open MATLAB R2025b with Deep Learning Toolbox from the repository root and run:

```matlab
addpath('ann');
mkdir('results/retrained');
train_embedded_trim('ann/training', 'results/retrained');
```

The software is distributed under the [MIT license](LICENSE). The measurements are distributed under CC BY 4.0. Cite the Zenodo dataset when reusing the derived training tables.
