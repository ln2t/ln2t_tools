"""MELD Graph tool for lesion detection.

MELD (Multi-centre Epilepsy Lesion Detection) Graph is a deep learning
pipeline for automated detection of focal cortical dysplasia (FCD)
lesions from structural MRI data.

Features:
- GPU-accelerated inference (CPU fallback available)
- Optional ComBat harmonization for multi-site data
- Requires precomputed, MELD-compatible FreeSurfer outputs
- Special directory structure for MELD workflow
"""

import argparse
import logging
import shlex
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from bids import BIDSLayout

from ln2t_tools.tools.base import BaseTool
from ln2t_tools.utils.meld_graph import (
    build_meld_graph_command,
    validate_meld_graph_version,
    validate_meld_freesurfer_version,
)

logger = logging.getLogger(__name__)


class MELDGraphTool(BaseTool):
    """MELD Graph lesion detection tool.
    
    MELD Graph has a specific workflow:
    1. Setup MELD data structure in dataset derivatives
    2. Create symlinks to input data in MELD format
    3. Optionally use precomputed FreeSurfer outputs
    4. Run prediction with optional harmonization
    
    Requires GPU for reasonable performance (CPU fallback available).
    """
    
    name = "meld_graph"
    description = "MELD Graph lesion detection for focal cortical dysplasia"
    default_image_name = "meld_graph_{version}.sif"
    requires_gpu = True  # GPU by default, --no-gpu for CPU fallback
    
    @classmethod
    def add_arguments(cls, parser: argparse.ArgumentParser) -> None:
        """Add arguments for MELD asset download, harmonization, and prediction."""
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument(
            "--download-weights",
            action="store_true",
            help="Download MELD model assets into this version's derivatives directory",
        )
        mode.add_argument(
            "--harmonize",
            action="store_true",
            help="Fit cohort harmonization parameters; requires --scanner-label and participants",
        )
        parser.add_argument(
            "--include-flair",
            action="store_true",
            help="Include one BIDS FLAIR image per participant (default uses T1 only)",
        )
        parser.add_argument(
            "--harmonization-code",
            "--harmo-code",
            dest="harmonization_code",
            help="Use a previously registered harmonization for prediction",
        )
        parser.add_argument(
            "--scanner-label",
            help="Scanner/acquisition protocol label used to identify a calibration cohort",
        )
        parser.add_argument(
            "--meld-graph-license",
            type=Path,
            help="MELD Graph license file (default: CODE_DIR/meld/license.txt)",
        )
        parser.add_argument(
            "--no-gpu",
            action="store_true",
            help="Run without NVIDIA GPU acceleration",
        )
    
    @classmethod
    def validate_inputs(
        cls,
        layout: BIDSLayout,
        participant_label: str,
        args: argparse.Namespace
    ) -> Tuple[bool, str]:
        """Validate MELD Graph inputs for a participant.
        
        With the --tool-args pattern, most validation is delegated to the
        container. This method only checks for T1w data existence.
        
        Args:
            layout: BIDSLayout object for the BIDS dataset
            participant_label: Subject ID without 'sub-' prefix
            args: Parsed command line arguments
            
        Returns:
            Tuple of (is_valid, error_message)
        """
        try:
            validate_meld_graph_version(args.version)
            validate_meld_freesurfer_version(getattr(args, "fs_version", None))
        except ValueError as exc:
            return False, str(exc)

        t1w_files = layout.get(
            subject=participant_label,
            suffix='T1w',
            extension=['.nii', '.nii.gz']
        )
        
        if not t1w_files:
            return False, f"No T1w data found for participant {participant_label}"
        if len(t1w_files) != 1:
            return False, f"Expected exactly one T1w image for participant {participant_label}"
        if args.include_flair:
            flair_files = layout.get(
                subject=participant_label,
                suffix='FLAIR',
                extension=['.nii', '.nii.gz'],
            )
            if len(flair_files) != 1:
                return False, (
                    f"--include-flair requires exactly one FLAIR image for "
                    f"participant {participant_label}"
                )
        return True, ""
    
    @classmethod
    def get_output_dir(
        cls,
        dataset_derivatives: Path,
        args: argparse.Namespace,
        participant_label: str
    ) -> Path:
        """Get the output directory for MELD Graph results.
        
        MELD has a special directory structure:
        derivatives/meld_graph_{version}/data/output/predictions_reports/sub-{label}/
        
        Args:
            dataset_derivatives: Path to the derivatives directory
            args: Parsed command line arguments
            participant_label: Subject ID without 'sub-' prefix
            
        Returns:
            Path to the output directory
        """
        version = args.version
        return (
            dataset_derivatives / f"meld_graph_{version}" / "data" / "output" /
            "predictions_reports" / f"sub-{participant_label}"
        )
    
    @classmethod
    def build_command(
        cls,
        layout: BIDSLayout,
        participant_label: str,
        args: argparse.Namespace,
        apptainer_img: str,
        work_dir: Path,
        dataset_rawdata: Path,
        dataset_derivatives: Path,
        dataset_code: Path
    ) -> List[str]:
        """Build the Apptainer command for MELD Graph.
        
        Note: MELD Graph uses a specialized command builder due to its
        complex directory structure and workflow.
        
        Args:
            layout: BIDSLayout object
            participant_label: Subject ID without 'sub-' prefix
            args: Parsed command line arguments
            apptainer_img: Path to the Apptainer image
            work_dir: Path to the work directory
            dataset_rawdata: Path to BIDS rawdata
            dataset_derivatives: Path to derivatives
            dataset_code: Path to code directory
            
        Returns:
            List of command components
        """
        meld_data_dir = dataset_derivatives / f"meld_graph_{args.version}" / "data"
        fs_license = Path(args.fs_license)
        meld_license = args.meld_graph_license or dataset_code / "meld" / "license.txt"
        fs_output_dir = (
            dataset_derivatives / f"freesurfer_{args.fs_version}"
        )
        return shlex.split(
            build_meld_graph_command(
                mode="predict",
                apptainer_image=apptainer_img,
                meld_data_dir=meld_data_dir,
                fs_license=fs_license,
                meld_license=meld_license,
                use_gpu=not args.no_gpu,
                participant_labels=[participant_label],
                fs_output_dir=fs_output_dir,
                harmonization_code=args.harmonization_code,
                tool_args=args.tool_args,
            )
        )
    
    @classmethod
    def get_meld_data_structure(
        cls,
        dataset_derivatives: Path,
        dataset_code: Path,
        version: str
    ) -> Tuple[Path, Path, Path]:
        """Get the MELD-specific directory structure paths.
        
        MELD Graph expects a specific directory layout:
        - data_dir: Main data directory with input/output subdirs
        - config_dir: Configuration files
        - output_dir: Prediction results
        
        Args:
            dataset_derivatives: Path to derivatives directory
            dataset_code: Path to code directory
            version: MELD Graph version
            
        Returns:
            Tuple of (meld_data_dir, meld_config_dir, meld_output_dir)
        """
        meld_base = dataset_derivatives / f"meld_graph_{version}"
        
        meld_data_dir = meld_base / "data"
        meld_config_dir = meld_base / "data" / "input"
        meld_output_dir = meld_data_dir / "output"
        
        return meld_data_dir, meld_config_dir, meld_output_dir
    
    @classmethod
    def requires_harmonization_setup(cls, args: argparse.Namespace) -> bool:
        """Check if harmonization setup is required.
        
        Args:
            args: Parsed command line arguments
            
        Returns:
            True if harmonization workflow is requested
        """
        tool_args = getattr(args, 'tool_args', '') or ''
        return getattr(args, 'harmonize', False) or '--harmonize' in tool_args
