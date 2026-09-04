"""Default values and constants for ln2t_tools."""
from pathlib import Path

# Resource management
MAX_PARALLEL_INSTANCES = 10
LOCKFILE_DIR = Path("/tmp/ln2t_tools_locks")
LOCKFILE_GROUP = "ln2t-members"
DEFAULT_FMRIPREP_WORKDIR = Path.home() / Path(".tmp") / Path("ln2t_fmriprep_work")
DEFAULT_ASLPREP_WORKDIR = Path.home() / Path(".tmp") / Path("ln2t_aslprep_work")

# Default directories
DEFAULT_RAWDATA = Path.home() / Path("rawdata")
DEFAULT_DERIVATIVES = Path.home() / Path("derivatives")
DEFAULT_CODE = Path.home() / Path("code")
DEFAULT_APPTAINER_DIR = Path("/opt/apptainer")

# Tool versions
DEFAULT_FS_VERSION = "7.3.2"
DEFAULT_FASTSURFER_VERSION = "cuda-v2.4.2"  # Full Docker tag for reproducibility
DEFAULT_FMRIPREP_VERSION = "25.1.4"
DEFAULT_FMRIPREP_FS_VERSION = "7.3.2"  # fMRIPrep uses FreeSurfer 7.3.2
DEFAULT_ASLPREP_VERSION = "26.0.3"
DEFAULT_ASLPREP_FS_VERSION = "7.3.2"  # ASLPrep uses FreeSurfer 7.3.2
DEFAULT_QSIPREP_VERSION = "1.1.1"
DEFAULT_QSIRECON_VERSION = "1.1.1"
DEFAULT_MELDGRAPH_VERSION = "v2.2.3"
DEFAULT_MELD_FS_VERSION = "7.2.0"  # MELD Graph requires FreeSurfer 7.2.0 or earlier
DEFAULT_CVRMAP_VERSION = "4.3.1"
DEFAULT_CVRMAP_FMRIPREP_VERSION = "21.0.4"  # CVRmap uses fMRIPrep preprocessed data
DEFAULT_MRI2PRINT_VERSION = "2.0.0"
DEFAULT_BIDS_VALIDATOR_VERSION = "2.5.6"
DEFAULT_MRIQC_VERSION = "24.0.2"

# FreeSurfer license
DEFAULT_FS_LICENSE = Path("/opt/freesurfer/.license")