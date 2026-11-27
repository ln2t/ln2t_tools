"""MELD Graph workflow validation and command helpers."""

import csv
import fcntl
import hashlib
import logging
import os
import re
import shlex
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

_HARMONIZATION_FIELDS = [
    "harmonization_code",
    "participant_id",
    "scanner_label",
    "meld_graph_version",
    "freesurfer_version",
    "include_flair",
    "created_utc",
    "parameter_file",
    "status",
]


def _version_tuple(version: str, name: str) -> Tuple[int, int, int]:
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", version.strip())
    if not match:
        raise ValueError(f"{name} version must use MAJOR.MINOR.PATCH format, got {version!r}")
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def validate_meld_graph_version(version: str) -> None:
    if _version_tuple(version, "MELD Graph") < (2, 2, 4):
        raise ValueError(
            "MELD Graph versions v2.2.3 and earlier are no longer supported upstream. "
            "Specify --version v2.2.4 or newer."
        )


def validate_meld_freesurfer_version(version: Optional[str]) -> str:
    if not version:
        raise ValueError(
            "MELD Graph requires an explicit compatible --fs-version and precomputed "
            "FreeSurfer outputs. MELD Graph supports FreeSurfer 7.2.0 or earlier."
        )
    parsed = _version_tuple(version, "FreeSurfer")
    if parsed > (7, 2, 0):
        raise ValueError(
            f"MELD Graph supports FreeSurfer 7.2.0 or earlier; received {version}."
        )
    return version


def make_harmonization_code(
    participant_labels: Iterable[str],
    scanner_label: str,
    meld_graph_version: str,
    freesurfer_version: str,
    include_flair: bool,
) -> str:
    labels = sorted(set(participant_labels))
    if not labels:
        raise ValueError("At least one participant is required to compute harmonization.")
    if not scanner_label.strip():
        raise ValueError("--scanner-label must identify one scanner and acquisition protocol.")
    identity = "\0".join(
        [
            *labels,
            scanner_label.strip(),
            meld_graph_version,
            freesurfer_version,
            str(bool(include_flair)),
        ]
    )
    return f"H{hashlib.sha256(identity.encode('utf-8')).hexdigest()[:10]}"


def get_harmonization_parameter_file(meld_data_dir: Path, code: str) -> Path:
    return (
        meld_data_dir
        / "output"
        / "preprocessed_surf_data"
        / f"MELD_{code}_combat_parameters.hdf5"
    )


def find_harmonization_parameter_file(meld_data_dir: Path, code: str) -> Path:
    output_dir = meld_data_dir / "output" / "preprocessed_surf_data"
    expected_name = f"MELD_{code}_combat_parameters.hdf5"
    matches = list(output_dir.rglob(expected_name))
    if len(matches) == 1:
        return matches[0]
    return get_harmonization_parameter_file(meld_data_dir, code)


def harmonizations_table_path(meld_output_dir: Path) -> Path:
    return meld_output_dir / "harmonizations.tsv"


def _read_harmonizations(path: Path) -> List[Dict[str, str]]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as stream:
        return list(csv.DictReader(stream, delimiter="\t"))


def ensure_harmonization_code_available(table_path: Path, code: str) -> None:
    if any(row["harmonization_code"] == code for row in _read_harmonizations(table_path)):
        raise ValueError(
            f"Harmonization code {code!r} is already registered in {table_path}; "
            "existing calibrations are not overwritten."
        )


def reserve_harmonization(
    table_path: Path,
    participant_labels: Sequence[str],
    code: str,
    scanner_label: str,
    meld_graph_version: str,
    freesurfer_version: str,
    include_flair: bool,
    parameter_file: Path,
) -> None:
    """Atomically reserve a deterministic code before starting its calibration."""
    table_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = table_path.with_suffix(table_path.suffix + ".lock")
    created_utc = datetime.now(timezone.utc).isoformat(timespec="seconds")
    rows = [
        {
            "harmonization_code": code,
            "participant_id": f"sub-{label}",
            "scanner_label": scanner_label,
            "meld_graph_version": meld_graph_version,
            "freesurfer_version": freesurfer_version,
            "include_flair": str(bool(include_flair)).lower(),
            "created_utc": created_utc,
            "parameter_file": str(parameter_file),
            "status": "running",
        }
        for label in sorted(set(participant_labels))
    ]
    with lock_path.open("a", encoding="utf-8") as lock_stream:
        fcntl.flock(lock_stream.fileno(), fcntl.LOCK_EX)
        existing = _read_harmonizations(table_path)
        if any(row["harmonization_code"] == code for row in existing):
            raise ValueError(
                f"Harmonization code {code!r} is already present in {table_path}; "
                "existing or in-progress calibrations are not overwritten."
            )
        _replace_harmonizations(table_path, [*existing, *rows])


def update_harmonization_status(
    table_path: Path,
    code: str,
    status: str,
    parameter_file: Path,
) -> None:
    if status not in {"complete", "failed"}:
        raise ValueError(f"Unsupported harmonization status: {status}")
    lock_path = table_path.with_suffix(table_path.suffix + ".lock")
    with lock_path.open("a", encoding="utf-8") as lock_stream:
        fcntl.flock(lock_stream.fileno(), fcntl.LOCK_EX)
        rows = _read_harmonizations(table_path)
        code_rows = [row for row in rows if row["harmonization_code"] == code]
        if not code_rows:
            raise ValueError(f"Harmonization code {code!r} is not reserved in {table_path}.")
        for row in code_rows:
            row["status"] = status
            row["parameter_file"] = str(parameter_file)
        _replace_harmonizations(table_path, rows)


def _replace_harmonizations(
    table_path: Path,
    rows: Sequence[Dict[str, str]],
) -> None:
    temporary_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            newline="",
            encoding="utf-8",
            dir=table_path.parent,
            prefix=f".{table_path.name}.",
            delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
            writer = csv.DictWriter(
                temporary,
                fieldnames=_HARMONIZATION_FIELDS,
                delimiter="\t",
                lineterminator="\n",
            )
            writer.writeheader()
            writer.writerows(rows)
            temporary.flush()
            os.fsync(temporary.fileno())
        os.replace(temporary_path, table_path)
    finally:
        if temporary_path and temporary_path.exists():
            temporary_path.unlink()


def get_registered_harmonization(
    table_path: Path,
    code: str,
    meld_graph_version: str,
    freesurfer_version: str,
    include_flair: bool,
) -> List[Dict[str, str]]:
    rows = [row for row in _read_harmonizations(table_path) if row["harmonization_code"] == code]
    if not rows:
        raise ValueError(
            f"Harmonization code {code!r} is not registered in {table_path}. "
            "Run --harmonize with the calibration cohort first."
        )
    expected = {
        "meld_graph_version": meld_graph_version,
        "freesurfer_version": freesurfer_version,
        "include_flair": str(bool(include_flair)).lower(),
    }
    for field, value in expected.items():
        if any(row[field] != value for row in rows):
            raise ValueError(
                f"Harmonization code {code!r} was created with a different {field.replace('_', ' ')}."
            )
    if any(row["status"] != "complete" for row in rows):
        raise ValueError(f"Harmonization code {code!r} is not marked complete in {table_path}.")
    parameter_file = Path(rows[0]["parameter_file"])
    if not parameter_file.is_file():
        raise FileNotFoundError(
            f"Harmonization parameters for {code!r} are missing: {parameter_file}"
        )
    return rows


def register_harmonization(
    table_path: Path,
    participant_labels: Sequence[str],
    code: str,
    scanner_label: str,
    meld_graph_version: str,
    freesurfer_version: str,
    include_flair: bool,
    parameter_file: Path,
) -> None:
    """Atomically register one completed calibration cohort in a TSV ledger."""
    table_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = table_path.with_suffix(table_path.suffix + ".lock")
    created_utc = datetime.now(timezone.utc).isoformat(timespec="seconds")
    cohort_rows = [
        {
            "harmonization_code": code,
            "participant_id": f"sub-{label}",
            "scanner_label": scanner_label,
            "meld_graph_version": meld_graph_version,
            "freesurfer_version": freesurfer_version,
            "include_flair": str(bool(include_flair)).lower(),
            "created_utc": created_utc,
            "parameter_file": str(parameter_file),
            "status": "complete",
        }
        for label in sorted(set(participant_labels))
    ]

    with lock_path.open("a", encoding="utf-8") as lock_stream:
        fcntl.flock(lock_stream.fileno(), fcntl.LOCK_EX)
        existing = _read_harmonizations(table_path)
        existing_for_code = [
            row for row in existing if row["harmonization_code"] == code
        ]
        if existing_for_code:
            existing_ids = {row["participant_id"] for row in existing_for_code}
            new_ids = {row["participant_id"] for row in cohort_rows}
            if (
                existing_ids == new_ids
                and all(
                    row["scanner_label"] == scanner_label
                    and row["meld_graph_version"] == meld_graph_version
                    and row["freesurfer_version"] == freesurfer_version
                    and row["include_flair"] == str(bool(include_flair)).lower()
                    and row["parameter_file"] == str(parameter_file)
                    and row["status"] == "complete"
                    for row in existing_for_code
                )
            ):
                return
            raise ValueError(
                f"Harmonization code {code!r} already exists in {table_path} "
                "with different cohort or provenance."
            )

        temporary_path: Optional[Path] = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                newline="",
                encoding="utf-8",
                dir=table_path.parent,
                prefix=f".{table_path.name}.",
                delete=False,
            ) as temporary:
                temporary_path = Path(temporary.name)
                writer = csv.DictWriter(
                    temporary,
                    fieldnames=_HARMONIZATION_FIELDS,
                    delimiter="\t",
                    lineterminator="\n",
                )
                writer.writeheader()
                writer.writerows(existing)
                writer.writerows(cohort_rows)
                temporary.flush()
                os.fsync(temporary.fileno())
            os.replace(temporary_path, table_path)
        finally:
            if temporary_path and temporary_path.exists():
                temporary_path.unlink()


def validate_freesurfer_outputs(
    derivatives_dir: Path,
    participant_labels: Sequence[str],
    freesurfer_version: str,
) -> Path:
    output_dir = derivatives_dir / f"freesurfer_{freesurfer_version}"
    required_relative_paths = (
        Path("surf/lh.white"),
        Path("surf/rh.white"),
        Path("surf/lh.pial"),
        Path("surf/rh.pial"),
    )
    missing: List[str] = []
    for label in participant_labels:
        subject_dir = output_dir / f"sub-{label}"
        missing_files = [
            str(subject_dir / relative_path)
            for relative_path in required_relative_paths
            if not (subject_dir / relative_path).is_file()
        ]
        if missing_files:
            missing.append(f"sub-{label}: " + ", ".join(missing_files))
    if missing:
        raise FileNotFoundError(
            f"Complete FreeSurfer {freesurfer_version} surface outputs are required "
            f"for MELD Graph. Missing outputs:\n  " + "\n  ".join(missing) + "\n"
            "Run `ln2t_tools freesurfer --dataset DATASET --version "
            f"{freesurfer_version} --participant-label ...` first."
        )
    return output_dir


def check_meld_graph_gpu(no_gpu: bool) -> None:
    if no_gpu:
        logger.warning(
            "MELD Graph is running without GPU acceleration; processing may be much slower."
        )
        return
    try:
        result = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=memory.free,memory.total",
                "--format=csv,noheader,nounits",
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(
            "Could not query an NVIDIA GPU for MELD Graph. Check the GPU driver and "
            "nvidia-smi, or explicitly choose CPU mode with --no-gpu."
        ) from exc
    if result.returncode != 0:
        raise RuntimeError(
            f"nvidia-smi failed while checking MELD Graph GPU availability: "
            f"{result.stderr.strip() or result.stdout.strip()}"
        )

    free_memory = []
    for line in result.stdout.splitlines():
        values = line.split(",")
        if len(values) != 2:
            continue
        try:
            free_memory.append((int(values[0].strip()), int(values[1].strip())))
        except ValueError:
            continue
    if not free_memory:
        raise RuntimeError(
            "nvidia-smi did not report an available GPU. Check GPU visibility or "
            "explicitly choose CPU mode with --no-gpu."
        )
    max_free, total = max(free_memory, key=lambda pair: pair[0])
    if max_free <= 0:
        raise RuntimeError("No free GPU memory is available for MELD Graph.")
    logger.info(
        "MELD Graph GPU preflight: up to %.1f GiB free of %.1f GiB VRAM. "
        "Upstream does not publish a minimum VRAM requirement; the run can still "
        "fail if this is insufficient for the selected data and model.",
        max_free / 1024,
        total / 1024,
    )


def build_meld_graph_command(
    *,
    mode: str,
    apptainer_image: str,
    meld_data_dir: Path,
    fs_license: Path,
    meld_license: Path,
    use_gpu: bool,
    participant_labels: Optional[Sequence[str]] = None,
    fs_output_dir: Optional[Path] = None,
    harmonization_code: Optional[str] = None,
    demographics_file: Optional[Path] = None,
    tool_args: str = "",
) -> str:
    if mode not in {"download", "harmonize", "predict"}:
        raise ValueError(f"Unknown MELD Graph mode: {mode}")

    command = ["apptainer", "exec", "--cleanenv"]
    if use_gpu:
        command.append("--nv")
    command.extend(
        [
            "--bind",
            f"{meld_data_dir}:/data",
            "--bind",
            f"{fs_license}:/license.txt:ro",
            "--bind",
            f"{meld_license}:/meld_license.txt:ro",
            "--env",
            "FS_LICENSE=/license.txt",
            "--env",
            "MELD_LICENSE=/meld_license.txt",
        ]
    )
    if fs_output_dir:
        command.extend(["--bind", f"{fs_output_dir}:/data/output/fs_outputs:ro"])
    command.append(apptainer_image)

    if mode == "download":
        pipeline_args = [
            "python",
            "-c",
            (
                "import runpy, sys, urllib.request; "
                "import meld_graph.download_data as download_data; "
                "download_data._fetch_url = lambda url, fname: "
                "urllib.request.urlretrieve(url, fname); "
                "sys.argv = ['prepare_classifier.py', '--skip-config', "
                "'--skip-download-data']; "
                "runpy.run_path("
                "'scripts/new_patient_pipeline/prepare_classifier.py', "
                "run_name='__main__')"
            ),
        ]
    else:
        if not participant_labels:
            raise ValueError(f"Participant labels are required for MELD Graph {mode}.")
        pipeline_args = ["python", "scripts/new_patient_pipeline/new_pt_pipeline.py"]
        if mode == "harmonize":
            if not harmonization_code or not demographics_file:
                raise ValueError("Harmonization code and demographics file are required.")
            pipeline_args.extend(
                [
                    "-harmo_code",
                    harmonization_code,
                    "-ids",
                    "/data/input/subjects_list.txt",
                    "-demos",
                    str(demographics_file),
                    "--harmo_only",
                ]
            )
        elif len(participant_labels) == 1:
            pipeline_args.extend(["-id", f"sub-{participant_labels[0]}"])
        else:
            pipeline_args.extend(["-ids", "/data/input/subjects_list.txt"])
        if mode == "predict" and harmonization_code:
            pipeline_args.extend(["-harmo_code", harmonization_code])

    pipeline_args.extend(shlex.split(tool_args))
    shell_command = "cd /app && " + shlex.join(pipeline_args)
    command.extend(["/bin/bash", "-c", shell_command])
    return shlex.join(command)
