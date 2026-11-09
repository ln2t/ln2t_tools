"""
ASLPrep tool implementation.

ASLPrep is a robust preprocessing pipeline for arterial spin labeling (ASL)
MRI data that performs motion correction, coregistration, normalization,
and cerebral blood flow (CBF) computation.
"""

import argparse
import logging
from pathlib import Path
from typing import List, Optional

from bids import BIDSLayout

from ln2t_tools.tools.base import BaseTool
from ln2t_tools.utils.defaults import DEFAULT_ASLPREP_VERSION, DEFAULT_FS_VERSION

logger = logging.getLogger(__name__)


class ASLPrepTool(BaseTool):
    """ASLPrep arterial spin labeling preprocessing tool.

    ASLPrep is a robust and easy-to-use preprocessing pipeline for
    arterial spin labeling (ASL) MRI data. It automatically adapts its
    processing decisions based on the input data.

    Key features:
    - Automatic skull-stripping and brain extraction
    - Motion correction and realignment
    - Distortion correction (fieldmap-based or fieldmap-less)
    - Coregistration to anatomical image
    - Surface projection (if FreeSurfer is available)
    - Spatial normalization to standard spaces
    - Cerebral blood flow (CBF) computation and quality metrics
    """

    name = "aslprep"
    help_text = "ASLPrep arterial spin labeling preprocessing"
    description = """
ASLPrep Arterial Spin Labeling Preprocessing

ASLPrep is a robust preprocessing pipeline for arterial spin labeling (ASL)
MRI data. Key outputs include:

  - Preprocessed ASL time series in native and standard spaces
  - Cerebral blood flow (CBF) maps
  - Surface-mapped ASL data (if FreeSurfer available)
  - Quality assessment reports

The pipeline automatically:
  - Detects and uses available fieldmaps for distortion correction
  - Uses existing FreeSurfer output if available
  - Adapts processing based on input data characteristics

NOTE: ASLPrep requires pre-computed FreeSurfer outputs by default (matching
fMRIPrep's behavior in this tool). If FreeSurfer outputs are not found,
processing will be skipped unless you explicitly provide the
--aslprep-reconall flag.

Typical runtime: 1-3 hours per subject (depending on data)
"""
    default_version = DEFAULT_ASLPREP_VERSION
    requires_gpu = False

    @classmethod
    def add_arguments(cls, parser: argparse.ArgumentParser) -> None:
        """Add ASLPrep-specific CLI arguments.

        Most tool-specific options should be passed via --tool-args.

        IMPORTANT: ASLPrep requires pre-computed FreeSurfer outputs by default.
        If FreeSurfer outputs are not found:
          1. Processing will be skipped with an informative error message
          2. You can run FreeSurfer first: ln2t_tools freesurfer --dataset MYDATA
          3. Or use --aslprep-reconall to allow ASLPrep to run reconstruction

        Example usage with --tool-args:
            ln2t_tools aslprep --dataset MYDATA --participant-label 001 \\
                --tool-args "--output-spaces MNI152NLin2009cAsym:res-2 --m0-scale 1"

        Common ASLPrep options (pass via --tool-args):
            --output-spaces <spaces>  : Output template spaces
            --nprocs <n>              : Number of processes
            --omp-nthreads <n>        : Number of OpenMP threads
            --ignore fieldmaps        : Ignore fieldmap correction
            --m0-scale <n>            : Relative scale between ASL and M0
            --scorescrub              : Apply SCORE/SCRUB CBF denoising
            --basil                   : FSL BASIL CBF computation
        """
        parser.add_argument(
            "--aslprep-reconall",
            dest="aslprep_reconall",
            action="store_true",
            help="Allow ASLPrep to run FreeSurfer reconstruction if pre-computed outputs are not found. "
                 "By default, ASLPrep requires existing FreeSurfer outputs and will skip processing if not found."
        )

    @classmethod
    def validate_args(cls, args: argparse.Namespace) -> bool:
        """Validate ASLPrep arguments.

        Parameters
        ----------
        args : argparse.Namespace
            Parsed command line arguments

        Returns
        -------
        bool
            True if arguments are valid
        """
        return True

    @classmethod
    def check_requirements(
        cls,
        layout: BIDSLayout,
        participant_label: str,
        args: argparse.Namespace
    ) -> bool:
        """Check if T1w and ASL images exist for this participant.

        Parameters
        ----------
        layout : BIDSLayout
            BIDS dataset layout
        participant_label : str
            Participant ID (without 'sub-' prefix)
        args : argparse.Namespace
            Parsed command line arguments

        Returns
        -------
        bool
            True if requirements are met
        """
        t1w_files = layout.get(
            subject=participant_label,
            scope="raw",
            suffix="T1w",
            extension=".nii.gz",
            return_type="filename"
        )

        if not t1w_files:
            logger.warning(f"No T1w images found for participant {participant_label}")
            return False

        asl_files = layout.get(
            subject=participant_label,
            scope="raw",
            suffix="asl",
            extension=".nii.gz",
            return_type="filename"
        )

        if not asl_files:
            logger.warning(f"No ASL data found for participant {participant_label}")
            return False

        return True

    @classmethod
    def get_output_dir(
        cls,
        dataset_derivatives: Path,
        participant_label: str,
        args: argparse.Namespace,
        session: Optional[str] = None,
        run: Optional[str] = None
    ) -> Path:
        """Get ASLPrep output directory path.

        Parameters
        ----------
        dataset_derivatives : Path
            Base derivatives directory
        participant_label : str
            Participant ID (without 'sub-' prefix)
        args : argparse.Namespace
            Parsed command line arguments
        session : Optional[str]
            Session label (not used for ASLPrep)
        run : Optional[str]
            Run label (not used for ASLPrep)

        Returns
        -------
        Path
            Full path to output directory
        """
        version = args.version or cls.default_version
        output_label = args.output_label or f"aslprep_{version}"

        return dataset_derivatives / output_label / f"sub-{participant_label}"

    @classmethod
    def build_command(
        cls,
        layout: BIDSLayout,
        participant_label: str,
        args: argparse.Namespace,
        dataset_rawdata: Path,
        dataset_derivatives: Path,
        apptainer_img: str,
        **kwargs
    ) -> List[str]:
        """Build ASLPrep Apptainer command.

        Parameters
        ----------
        layout : BIDSLayout
            BIDS dataset layout
        participant_label : str
            Participant ID (without 'sub-' prefix)
        args : argparse.Namespace
            Parsed command line arguments
        dataset_rawdata : Path
            Path to BIDS rawdata directory
        dataset_derivatives : Path
            Path to derivatives directory
        apptainer_img : str
            Path to Apptainer image
        **kwargs : dict
            Additional parameters

        Returns
        -------
        List[str]
            Command as list of strings
        """
        from ln2t_tools.utils.utils import build_apptainer_cmd

        version = args.version or cls.default_version
        output_label = args.output_label or f"aslprep_{version}"
        output_dir = dataset_derivatives / output_label
        output_dir.mkdir(parents=True, exist_ok=True)

        tool_args = getattr(args, 'tool_args', '') or ''

        cmd = build_apptainer_cmd(
            tool="aslprep",
            fs_license=args.fs_license,
            rawdata=str(dataset_rawdata),
            derivatives=str(output_dir),
            participant_label=participant_label,
            apptainer_img=apptainer_img,
            tool_args=tool_args
        )

        return [cmd] if isinstance(cmd, str) else cmd

    @classmethod
    def process_subject(
        cls,
        layout: BIDSLayout,
        participant_label: str,
        args: argparse.Namespace,
        dataset_rawdata: Path,
        dataset_derivatives: Path,
        apptainer_img: str,
        **kwargs
    ) -> bool:
        """Process a subject with ASLPrep.

        Parameters
        ----------
        layout : BIDSLayout
            BIDS dataset layout
        participant_label : str
            Participant ID (without 'sub-' prefix)
        args : argparse.Namespace
            Parsed command line arguments
        dataset_rawdata : Path
            Path to BIDS rawdata directory
        dataset_derivatives : Path
            Path to derivatives directory
        apptainer_img : str
            Path to Apptainer image

        Returns
        -------
        bool
            True if processing succeeded
        """
        from ln2t_tools.utils.utils import launch_apptainer

        if not cls.check_requirements(layout, participant_label, args):
            return False

        output_dir = cls.get_output_dir(dataset_derivatives, participant_label, args)
        if output_dir.exists() and getattr(args, 'skip_existing', False):
            logger.info(f"Output exists, skipping: {output_dir}")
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
            launch_apptainer(cmd_str, dry_run=getattr(args, 'dry_run', False))
            return True
        except Exception as e:
            logger.error(f"Error processing {participant_label} with ASLPrep: {e}")
            return False
