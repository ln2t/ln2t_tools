"""mriqc tool implementation."""

import argparse
import logging
from pathlib import Path
from typing import List, Optional

from bids import BIDSLayout

from ln2t_tools.tools.base import BaseTool
from ln2t_tools.utils.defaults import DEFAULT_MRIQC_VERSION

logger = logging.getLogger(__name__)


class MriqcTool(BaseTool):
    """mriqc processing tool."""

    name = "mriqc"
    help_text = "MRIQC image quality metrics and reports"
    description = """MRIQC image quality metrics and visual reports."""
    default_version = DEFAULT_MRIQC_VERSION
    requires_gpu = False

    @classmethod
    def add_arguments(cls, parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "--participant-level",
            action="store_true",
            help="Run participant-level MRIQC analysis"
        )
        parser.add_argument(
            "--group-level",
            action="store_true",
            help="Run group-level MRIQC analysis"
        )

    @classmethod
    def validate_args(cls, args: argparse.Namespace) -> bool:
        # Default behavior follows BIDS-app convention: participant-level.
        if not getattr(args, "participant_level", False) and not getattr(args, "group_level", False):
            args.participant_level = True
        return True

    @classmethod
    def check_requirements(
        cls,
        layout: BIDSLayout,
        participant_label: Optional[str],
        args: argparse.Namespace
    ) -> bool:
        # Keep pre-checks minimal: verify participant exists when participant-level is used.
        if participant_label is None:
            return True

        if participant_label not in layout.get_subjects():
            logger.warning(f"Participant {participant_label} not found in dataset")
            return False

        return True

    @classmethod
    def get_output_dir(
        cls,
        dataset_derivatives: Path,
        participant_label: Optional[str],
        args: argparse.Namespace,
        session: Optional[str] = None,
        run: Optional[str] = None
    ) -> Path:
        version = args.version or cls.default_version
        output_label = args.output_label or f"mriqc_{version}"

        if participant_label is None:
            return dataset_derivatives / output_label

        subdir = f"sub-{participant_label}"
        if session:
            subdir = f"{subdir}_ses-{session}"
        if run:
            subdir = f"{subdir}_run-{run}"
        return dataset_derivatives / output_label / subdir

    @classmethod
    def build_command(
        cls,
        layout: BIDSLayout,
        participant_label: Optional[str],
        args: argparse.Namespace,
        dataset_rawdata: Path,
        dataset_derivatives: Path,
        apptainer_img: str,
        **kwargs
    ) -> List[str]:
        from ln2t_tools.utils.utils import build_apptainer_cmd

        participant_level = getattr(args, "participant_level", False)
        group_level = getattr(args, "group_level", False)
        if not participant_level and not group_level:
            participant_level = True

        run_group = group_level and not participant_level

        version = args.version or cls.default_version
        output_label = args.output_label or f"mriqc_{version}"
        output_dir = dataset_derivatives / output_label
        output_dir.mkdir(parents=True, exist_ok=True)

        cmd = build_apptainer_cmd(
            tool="mriqc",
            rawdata=str(dataset_rawdata),
            participant_label=participant_label,
            output_label=output_label,
            derivatives=str(output_dir),
            apptainer_img=apptainer_img,
            fs_license=str(args.fs_license),
            analysis_level="group" if run_group else "participant",
            enforce_no_sub=True,
            tool_args=getattr(args, "tool_args", "") or ""
        )

        return [cmd] if isinstance(cmd, str) else cmd

    @classmethod
    def _participant_outputs_exist(cls, output_root: Path, participant_label: str) -> bool:
        """Return True if participant-level MRIQC outputs already exist."""
        participant_dir = output_root / f"sub-{participant_label}"
        if participant_dir.exists() and any(participant_dir.iterdir()):
            return True

        # MRIQC also writes subject-level artifacts directly at output root.
        subject_prefix = f"sub-{participant_label}_"
        for pattern in ("*.html", "*.json", "*.tsv"):
            if any(p.name.startswith(subject_prefix) for p in output_root.glob(pattern)):
                return True

        return False

    @classmethod
    def _group_outputs_exist(cls, output_root: Path) -> bool:
        """Return True if group-level MRIQC outputs already exist."""
        for pattern in ("group_*.html", "group_*.json", "group_*.tsv"):
            if any(output_root.glob(pattern)):
                return True
        return False

    @classmethod
    def process_subject(
        cls,
        layout: BIDSLayout,
        participant_label: Optional[str],
        args: argparse.Namespace,
        dataset_rawdata: Path,
        dataset_derivatives: Path,
        apptainer_img: str,
        **kwargs
    ) -> bool:
        from ln2t_tools.utils.utils import launch_apptainer

        if not cls.check_requirements(layout, participant_label, args):
            return False

        version = args.version or cls.default_version
        output_label = args.output_label or f"mriqc_{version}"
        output_root = dataset_derivatives / output_label

        if participant_label is None:
            if cls._group_outputs_exist(output_root) and getattr(args, 'skip_existing', False):
                logger.info(f"Group-level MRIQC output exists, skipping: {output_root}")
                return True
        else:
            if cls._participant_outputs_exist(output_root, participant_label) and getattr(args, 'skip_existing', False):
                logger.info(f"Output exists, skipping: {output_root / f'sub-{participant_label}'}")
                return True

        cmd = cls.build_command(
            layout=layout,
            participant_label=participant_label,
            args=args,
            dataset_rawdata=dataset_rawdata,
            dataset_derivatives=dataset_derivatives,
            apptainer_img=apptainer_img,
            **kwargs
        )

        if not cmd:
            logger.error(f"Failed to build command for {participant_label}")
            return False

        try:
            cmd_str = cmd[0] if isinstance(cmd, list) and len(cmd) == 1 else ' '.join(cmd)
            return launch_apptainer(cmd_str, dry_run=getattr(args, 'dry_run', False)) == 0
        except Exception as e:
            logger.error(f"Error processing {participant_label} with MRIQC: {e}")
            return False
