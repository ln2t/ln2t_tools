# MELD Graph

`meld_graph` is the command for running MELD Graph lesion prediction. A MELD Graph version must always be supplied explicitly; this wrapper accepts v2.2.4 or newer. The output root is:

```text
~/derivatives/{dataset}-derivatives/meld_graph_{version}/
```

`--output-label` is intentionally unsupported because the versioned directory layout is required for downstream compatibility.

The workflow has three separate operations: download assets once per version/dataset, optionally compute scanner/protocol harmonization parameters, and predict lesions. The default input is T1w only; add `--include-flair` to include FLAIR consistently during calibration and prediction.

## Prerequisites

- Install a MELD Graph license at `~/code/{dataset}-code/meld/license.txt`, or supply it with `--meld-graph-license PATH`.
- A FreeSurfer license is also required; set `--fs-license PATH` if it is not at the configured default.
- For harmonization and prediction, run FreeSurfer beforehand and provide `--fs-version`. MELD Graph supports FreeSurfer 7.2.0 and earlier. Required surfaces must already exist for every selected participant under `derivatives/freesurfer_{fs-version}/sub-{id}/surf/`. The command checks these files and does not create completion markers or launch FreeSurfer.
- NVIDIA GPU visibility and currently free VRAM are checked before GPU runs. MELD upstream does not publish a minimum VRAM requirement, so the preflight reports available memory but cannot guarantee the run will fit. Use `--no-gpu` to opt into CPU processing.
- Select BIDS participants with exactly one T1w image each. If `--include-flair` is set, exactly one FLAIR image per participant is required. Multiple matching acquisitions are rejected rather than silently choosing one.
- MELD Graph HPC support is WIP; `--hpc` does not submit a job.

## 1. Download model assets

Run once for each MELD Graph version and dataset:

```bash
ln2t_tools meld_graph --dataset mydataset --version v2.2.4 --download-weights
```

The setup downloads the official MELD data bundle from GitHub, verifies its SHA-256, and extracts only the model parameters and pretrained model into `data/meld_params/` and `data/models/`. This avoids Figshare's failing asset downloads and leaves the dataset's `data/input/` and `data/output/` untouched. Incomplete existing asset directories are not overwritten. The host system CA bundle is mounted read-only and configured for TLS inside the container, so work-managed CAs already trusted by the host are available to asset downloads. Both license files are also made available read-only to the container.

## 2. Compute harmonization parameters (optional)

Use participants from one scanner and acquisition protocol. MELD recommends at least 20 subjects; `participants.tsv` must include valid `participant_id`, `age`, `sex`, and `group` values (`patient` or `control`). Harmonization fails if requested participants are absent, demographic values are invalid, or age has zero variance.

```bash
ln2t_tools meld_graph --dataset mydataset --version v2.2.4 \
  --fs-version 7.2.0 \
  --participant-label 01 02 03 04 05 06 07 08 09 10 \
  --harmonize --scanner-label "scanner-model_sequence_protocol"
```

The code is derived deterministically from the sorted participant IDs, scanner/protocol label, MELD and FreeSurfer versions, and modality selection. It is intentionally not manually selected. A successful fit is recorded in:

```text
derivatives/{dataset}-derivatives/meld_graph_{version}/harmonizations.tsv
```

The ledger records the code, cohort IDs, scanner label, versions, modality, creation time, parameter-file path, and calibration status (`running`, `complete`, or `failed`). Existing or in-progress codes are not overwritten. Keep `--include-flair` identical when predicting with a calibration made using FLAIR.

## 3. Predict lesions

Without harmonization:

```bash
ln2t_tools meld_graph --dataset mydataset --version v2.2.4 \
  --fs-version 7.2.0 --participant-label 01
```

With a registered harmonization:

```bash
ln2t_tools meld_graph --dataset mydataset --version v2.2.4 \
  --fs-version 7.2.0 --participant-label 21 \
  --harmonization-code H0123456789
```

Add `--include-flair` to both the harmonization and prediction commands if the FLAIR modality is part of the workflow. A supplied code is checked against the local ledger, the selected versions, modality, and the parameter-file path before execution. Predictions are written beneath:

```text
derivatives/{dataset}-derivatives/meld_graph_{version}/data/output/predictions_reports/
```

Review MELD's output reports and interpret model findings in the context of the clinical question and image quality; a prediction is not a diagnosis.
