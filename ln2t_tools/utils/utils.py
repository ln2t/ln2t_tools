import os
import shutil
import logging
import time
import fcntl
import signal
import atexit
import json
import socket
import getpass
import re
import grp
import stat
import sys
import threading
from pathlib import Path
from typing import List, Optional, Dict, Iterable
from warnings import warn
import subprocess

from bids import BIDSLayout

from ln2t_tools.utils.defaults import (
    DEFAULT_RAWDATA,
    DEFAULT_DERIVATIVES,
    DEFAULT_CODE,
    MAX_PARALLEL_INSTANCES,
    LOCKFILE_DIR,
    LOCKFILE_GROUP,
    DEFAULT_FMRIPREP_WORKDIR,
    DEFAULT_ASLPREP_WORKDIR,
)

logger = logging.getLogger(__name__)


def _cleanup_pymp_dirs(base_dirs: Iterable[Path]) -> None:
    """Best-effort cleanup for leftover Python multiprocessing temp dirs.

    Parameters
    ----------
    base_dirs : Iterable[Path]
        Host directories to scan recursively for directories named ``pymp-*``.
    """
    for base_dir in base_dirs:
        try:
            if not base_dir.exists():
                continue
            for path in base_dir.rglob("pymp-*"):
                if path.is_dir():
                    shutil.rmtree(path, ignore_errors=True)
        except Exception as exc:
            logger.debug("Skipping pymp cleanup under %s: %s", base_dir, exc)


def _cleanup_runtime_dirs(base_dirs: Iterable[Path]) -> None:
    """Remove hidden runtime temp/work directories after successful runs."""
    runtime_dir_names = (".container_tmp", ".container_work")
    for base_dir in base_dirs:
        for runtime_name in runtime_dir_names:
            runtime_path = base_dir / runtime_name
            if runtime_path.exists():
                try:
                    shutil.rmtree(runtime_path, ignore_errors=True)
                except Exception as exc:
                    logger.debug("Skipping runtime cleanup for %s: %s", runtime_path, exc)


def _is_noncritical_pymp_traceback(tb_lines: List[str]) -> bool:
    """Return True for the known multiprocessing tempdir cleanup traceback."""
    joined = "\n".join(tb_lines)
    return (
        "multiprocessing/util.py" in joined
        and "_remove_temp_dir" in joined
        and "Directory not empty" in joined
        and "/tmp/pymp-" in joined
    )


def _stream_subprocess_output(
    proc: subprocess.Popen,
    suppress_noncritical_multiprocessing_traceback: bool,
) -> List[str]:
    """Stream process output to terminal, optionally filtering known noise.

    Returns a list of suppressed traceback blocks, which can be restored on
    non-zero exit status.
    """
    suppressed_tracebacks: List[str] = []

    def _stdout_worker() -> None:
        if proc.stdout is None:
            return
        for line in proc.stdout:
            sys.stdout.write(line)
            sys.stdout.flush()

    def _stderr_worker() -> None:
        if proc.stderr is None:
            return

        traceback_buffer: List[str] = []
        in_traceback = False

        def _flush_buffer() -> None:
            for buffered_line in traceback_buffer:
                sys.stderr.write(buffered_line)
            sys.stderr.flush()

        for line in proc.stderr:
            if not suppress_noncritical_multiprocessing_traceback:
                sys.stderr.write(line)
                sys.stderr.flush()
                continue

            if not in_traceback:
                if line.startswith("Traceback (most recent call last):"):
                    in_traceback = True
                    traceback_buffer = [line]
                else:
                    sys.stderr.write(line)
                    sys.stderr.flush()
                continue

            traceback_buffer.append(line)

            if re.match(r"^[A-Za-z_][A-Za-z0-9_]*(Error|Exception): ", line):
                in_traceback = False
                if _is_noncritical_pymp_traceback(traceback_buffer):
                    suppressed_tracebacks.append("".join(traceback_buffer))
                else:
                    _flush_buffer()
                traceback_buffer = []

        if traceback_buffer:
            if _is_noncritical_pymp_traceback(traceback_buffer):
                suppressed_tracebacks.append("".join(traceback_buffer))
            else:
                for buffered_line in traceback_buffer:
                    sys.stderr.write(buffered_line)
                sys.stderr.flush()

    stdout_thread = threading.Thread(target=_stdout_worker, daemon=True)
    stderr_thread = threading.Thread(target=_stderr_worker, daemon=True)
    stdout_thread.start()
    stderr_thread.start()
    stdout_thread.join()
    stderr_thread.join()

    return suppressed_tracebacks

class InstanceManager:
    """Manages parallel instances of ln2t_tools to prevent resource overload."""
    
    def __init__(self, max_instances: int = MAX_PARALLEL_INSTANCES):
        self.max_instances = max_instances
        self.lockfile_dir = LOCKFILE_DIR
        self._ensure_lockfile_dir_permissions()
        self.lockfile_path = None
        self.lock_fd = None

    def _ensure_lockfile_dir_permissions(self) -> None:
        """Create lock directory and enforce shared-group semantics.

        The directory is kept setgid so lock files inherit the shared group.
        """
        self.lockfile_dir.mkdir(parents=True, exist_ok=True)

        desired_group = os.environ.get("LN2T_LOCKFILE_GROUP", LOCKFILE_GROUP)
        desired_gid = None
        if desired_group:
            try:
                desired_gid = grp.getgrnam(desired_group).gr_gid
            except KeyError:
                logger.warning(
                    "Configured lock group '%s' does not exist on this system",
                    desired_group,
                )

        try:
            current_stat = self.lockfile_dir.stat()

            # Keep group sticky for new files and allow collaborative writes.
            desired_mode = stat.S_IMODE(current_stat.st_mode) | stat.S_ISGID | 0o775
            if stat.S_IMODE(current_stat.st_mode) != desired_mode:
                os.chmod(self.lockfile_dir, desired_mode)

            # Best-effort group correction; this may fail without ownership/privileges.
            if desired_gid is not None and current_stat.st_gid != desired_gid:
                try:
                    os.chown(self.lockfile_dir, -1, desired_gid)
                except PermissionError:
                    logger.warning(
                        "Unable to set group '%s' on %s. "
                        "Ask an admin to run: chgrp %s %s && chmod 2775 %s",
                        desired_group,
                        self.lockfile_dir,
                        desired_group,
                        self.lockfile_dir,
                        self.lockfile_dir,
                    )
        except OSError as exc:
            logger.warning(
                "Failed to enforce lock directory permissions for %s: %s",
                self.lockfile_dir,
                exc,
            )
        
    def acquire_instance_lock(self, dataset: str = None, tool: str = None, participants: List[str] = None) -> bool:
        """Acquire a lock for this instance.
        
        Args:
            dataset: Dataset name being processed
            tool: Tool being used (freesurfer, fmriprep, qsiprep)
            participants: List of participant labels being processed
        
        Returns:
            True if lock acquired successfully, False if max instances reached
        """
        # Clean up stale lock files first
        self._cleanup_stale_locks()
        
        # Count current active instances
        active_locks = list(self.lockfile_dir.glob("ln2t_tools_*.lock"))
        
        if len(active_locks) >= self.max_instances:
            logger.warning(f"Maximum number of instances ({self.max_instances}) already running")
            return False
        
        # Create lock file for this instance using PID
        pid = os.getpid()
        self.lockfile_path = self.lockfile_dir / f"ln2t_tools_{pid}.lock"
        
        try:
            self.lock_fd = open(self.lockfile_path, 'w')
            # Ensure lock files remain writable by the shared group.
            os.chmod(self.lockfile_path, 0o664)
            fcntl.flock(self.lock_fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            
            # Create lock data structure
            lock_data = {
                "pid": pid,
                "dataset": dataset or "unknown",
                "tool": tool or "unknown",
                "participants": participants or [],
                "hostname": socket.gethostname(),
                "user": getpass.getuser(),
                "start_time": int(time.time()),
                "lock_file": self.lockfile_path.name
            }
            
            # Write JSON data to lock file
            json.dump(lock_data, self.lock_fd, indent=2)
            self.lock_fd.flush()
            
            # Register cleanup on exit
            atexit.register(self.release_instance_lock)
            signal.signal(signal.SIGTERM, self._signal_handler)
            signal.signal(signal.SIGINT, self._signal_handler)
            
            logger.info(f"Acquired instance lock: {self.lockfile_path.name}")
            return True
            
        except (IOError, OSError) as e:
            logger.error(f"Failed to acquire lock: {e}")
            if self.lock_fd:
                self.lock_fd.close()
            if self.lockfile_path and self.lockfile_path.exists():
                self.lockfile_path.unlink()
            return False
    
    def release_instance_lock(self) -> None:
        """Release the instance lock."""
        if self.lock_fd:
            try:
                fcntl.flock(self.lock_fd.fileno(), fcntl.LOCK_UN)
                self.lock_fd.close()
            except:
                pass
            self.lock_fd = None
        
        if self.lockfile_path and self.lockfile_path.exists():
            try:
                self.lockfile_path.unlink()
                logger.info(f"Released instance lock: {self.lockfile_path.name}")
            except:
                pass
            self.lockfile_path = None
    
    def _cleanup_stale_locks(self) -> None:
        """Remove lock files from dead processes."""
        for lockfile in self.lockfile_dir.glob("ln2t_tools_*.lock"):
            try:
                with open(lockfile, 'r') as f:
                    lock_data = json.load(f)
                    pid = lock_data.get("pid")
                    
                    if pid:
                        # Check if process is still running
                        try:
                            os.kill(pid, 0)  # Signal 0 checks if process exists
                        except OSError:
                            # Process is dead, remove stale lock
                            lockfile.unlink()
                            logger.info(f"Removed stale lock file: {lockfile.name}")
                    else:
                        # Invalid lock file format, remove it
                        lockfile.unlink()
                        logger.info(f"Removed invalid lock file: {lockfile.name}")
            except (json.JSONDecodeError, KeyError, IOError, OSError):
                # Invalid lock file, remove it
                try:
                    lockfile.unlink()
                    logger.info(f"Removed invalid lock file: {lockfile.name}")
                except:
                    pass
    
    def _signal_handler(self, signum, frame):
        """Handle termination signals."""
        logger.info(f"Received signal {signum}, cleaning up...")
        self.release_instance_lock()
        exit(1)
    
    def get_active_instances(self) -> int:
        """Get the number of currently active instances.
        
        Returns:
            Number of active instances
        """
        self._cleanup_stale_locks()
        return len(list(self.lockfile_dir.glob("ln2t_tools_*.lock")))
    
    def list_active_instances(self) -> None:
        """List information about currently active instances."""
        self._cleanup_stale_locks()
        lockfiles = list(self.lockfile_dir.glob("ln2t_tools_*.lock"))
        
        if not lockfiles:
            logger.info("No active ln2t_tools instances found")
            return
        
        logger.info(f"Found {len(lockfiles)} active instances:")
        for i, lockfile in enumerate(lockfiles, 1):
            try:
                with open(lockfile, 'r') as f:
                    lock_data = json.load(f)
                    
                    pid = lock_data.get("pid", "unknown")
                    dataset = lock_data.get("dataset", "unknown")
                    tool = lock_data.get("tool", "unknown")
                    participants = lock_data.get("participants", [])
                    hostname = lock_data.get("hostname", "unknown")
                    user = lock_data.get("user", "unknown")
                    start_time = lock_data.get("start_time", 0)
                    
                    # Calculate duration
                    duration = time.time() - start_time if start_time else 0
                    
                    # Format participant list
                    participant_str = ", ".join(participants) if participants else "none"
                    
                    logger.info(f"  {i}. PID: {pid}, User: {user}@{hostname}")
                    logger.info(f"      Dataset: {dataset}, Tool: {tool}")
                    logger.info(f"      Participants: {participant_str}")
                    logger.info(f"      Running for: {duration:.1f}s, Lock: {lockfile.name}")
                    
            except (json.JSONDecodeError, KeyError, Exception) as e:
                logger.info(f"  {i}. Lock: {lockfile.name} (error reading: {e})")

def check_apptainer_is_installed(apptainer_path: str = "/usr/bin/apptainer") -> None:
    """Verify Apptainer is installed and accessible.
    
    Args:
        apptainer_path: Path to apptainer executable
        
    Raises:
        FileNotFoundError: If apptainer is not found
    """
    if not shutil.which(apptainer_path):
        raise FileNotFoundError(
            f"Apptainer not found at {apptainer_path}. "
            "Please install Apptainer first."
        )

def ensure_image_exists(
    apptainer_dir: Path,
    tool: str,
    version: str,
    apptainer_no_https: bool = False,
    dry_run: bool = False,
) -> Path:
    """Ensure Apptainer image exists and return its path.
    
    Args:
        apptainer_dir: Directory containing Apptainer images
        tool: Tool name ('freesurfer', 'fmriprep', or 'qsiprep')
        version: Tool version
        apptainer_no_https: If True, pass --no-https to apptainer build when
            pulling docker:// images. This is insecure and should only be used
            in trusted network environments.
        dry_run: Return the expected image path without building a missing image.
        
    Returns:
        Path to Apptainer image
        
    Raises:
        FileNotFoundError: If image not found
    """
    if tool == "freesurfer":
        tool_owner = "freesurfer"
        docker_repo = f"{tool_owner}/{tool}"
    elif tool == "fastsurfer":
        tool_owner = "deepmi"
        docker_repo = f"{tool_owner}/{tool}"
    elif tool == "fmriprep":
        tool_owner = "nipreps"
        docker_repo = f"{tool_owner}/{tool}"
    elif tool == "aslprep":
        tool_owner = "pennlinc"
        docker_repo = f"{tool_owner}/{tool}"
    elif tool == "qsiprep":
        tool_owner = "pennlinc"
        docker_repo = f"{tool_owner}/{tool}"
    elif tool == "qsirecon":
        tool_owner = "pennlinc"
        docker_repo = f"{tool_owner}/{tool}"
    elif tool == "meld_graph":
        tool_owner = "meldproject"
        docker_repo = f"{tool_owner}/{tool}"
    elif tool == "cvrmap":
        tool_owner = "ln2t"
        docker_repo = f"{tool_owner}/{tool}"
    elif tool == "mri2print":
        tool_owner = "ln2t"
        docker_repo = f"{tool_owner}/{tool}"
    elif tool == "bids_validator":
        tool_owner = "bids"
        docker_repo = "bids/validator"
    elif tool == "mriqc":
        tool_owner = "nipreps"
        docker_repo = f"{tool_owner}/{tool}"
    else:
        raise ValueError(f"Unsupported tool: {tool}")
    
    # Determine the Docker tag to use. For reproducibility callers should
    # provide full Docker tags (for example, "cuda-v2.4.2"). Keep a
    # compatibility shim so plain numeric versions like "2.4.2" still work
    # for FastSurfer by prefixing with "cuda-v" when appropriate.
    if tool == "fastsurfer":
        docker_tag = version if version and version.startswith("cuda-v") else f"cuda-v{version}"
    else:
        docker_tag = version

    # Use the docker tag in the image filename for reproducibility
    image_path = apptainer_dir / f"{tool_owner}.{tool}.{docker_tag}.sif"
    if not image_path.exists():
        if dry_run:
            logger.warning("Apptainer image does not exist; dry run will not build it: %s", image_path)
            return image_path
        logger.warning(
            f"Apptainer image not found: {image_path}\n"
            f"Attempting to build the {tool} image with Docker tag {docker_tag}..."
        )
        build_cmd = ["apptainer", "build"]
        if apptainer_no_https:
            logger.warning(
                "Using insecure Apptainer image pull (--no-https). "
                "TLS verification is disabled for docker:// image retrieval."
            )
            build_cmd.append("--no-https")
        build_cmd.extend([
            str(image_path),
            f"docker://{docker_repo}:{docker_tag}",
        ])
        # Use subprocess so we get robust return codes and signals
        try:
            completed = subprocess.run(build_cmd)
            if completed.returncode != 0 or not image_path.exists():
                raise FileNotFoundError(
                    f"Failed to build Apptainer image: {image_path}\n"
                    f"Please check Apptainer installation and Docker image availability.\n"
                    "If your environment has TLS certificate issues, re-run with "
                    "--apptainer-no-https."
                )
        except KeyboardInterrupt:
            logger.error("Apptainer build interrupted by user (KeyboardInterrupt)")
            raise FileNotFoundError(
                f"Interrupted while building Apptainer image: {image_path}"
            )
    return image_path

def list_available_datasets() -> None:
    """List available BIDS datasets in rawdata directory."""
    available = [name[:-8] for name in os.listdir(DEFAULT_RAWDATA) 
                if name.endswith("-rawdata")]
    
    if not available:
        logger.info(f"No datasets found in {DEFAULT_RAWDATA}")
        return
    
    logger.info("Available datasets:")
    for dataset in available:
        logger.info(f"  - {dataset}")

def list_missing_subjects(
    rawdata_dir: Path,
    output_dir: Path,
    layout: Optional[BIDSLayout] = None
) -> None:
    """List subjects present in rawdata but missing from output.
    
    Args:
        rawdata_dir: Path to BIDS rawdata directory
        output_dir: Path to derivatives output directory
        layout: Optional pre-built BIDSLayout to reuse
    """
    raw_layout = layout or BIDSLayout(rawdata_dir)
    raw_subjects = set(raw_layout.get_subjects())
    
    processed_subjects = {
        d.name[4:] for d in output_dir.glob("sub-*")
        if d.is_dir()
    }
    
    missing = raw_subjects - processed_subjects
    if missing:
        logger.info("Missing subjects:")
        for subject in sorted(missing):
            logger.info(f"  - {subject}")
    else:
        logger.info("No missing subjects found")

def check_file_exists(file_path: str):
    if not os.path.isfile(file_path):
        logger.error(f"File {file_path} does not exist.")
        return False
    else:
        logger.info(f"✓ File {file_path} found.")
        return True


def check_participants_exist(layout, participant_list):
    """Check if participants exist in the BIDS layout.
    
    Args:
        layout: BIDSLayout object
        participant_list: List of participant labels or None to use all participants
    
    Returns:
        list: List of valid participant labels
    """
    if not participant_list:
        # If no participants specified, use all available in the dataset
        return layout.get_subjects()
        
    true_participant_list = []
    for participant in participant_list:
        if participant in layout.get_subjects():
            true_participant_list.append(participant)
        else:
            warn(f"Participant {participant} not found in the dataset, removing from the list.")

    if not true_participant_list:
        raise ValueError("No valid participants found in the dataset.")

    return true_participant_list


def get_t1w_list(layout, participant_label, scope: str = "raw"):
    t1w_list = layout.get(subject=participant_label,
                          scope=scope,
                          suffix="T1w",
                          return_type="filename",
                          extension=".nii.gz")

    return t1w_list

def get_flair_list(layout, participant_label, scope: str = "raw"):
    flair_list = layout.get(subject=participant_label,
                          scope=scope,
                          suffix="FLAIR",
                          return_type="filename",
                          extension=".nii.gz")

    if len(flair_list):
        warn(f"Found FLAIR images. Ignoring them (for now).")

    return flair_list


def get_freesurfer_output(
    derivatives_dir: Path,
    participant_label: str,
    version: str,
    session: Optional[str] = None,
    run: Optional[str] = None
) -> Optional[Path]:
    """Check if FreeSurfer output exists for a subject.
    
    Args:
        derivatives_dir: Path to derivatives directory
        participant_label: Subject ID
        version: FreeSurfer version
        session: Optional session ID
        run: Optional run number
        
    Returns:
        Path to FreeSurfer output directory if it exists, None otherwise
    """
    subject_id = f"sub-{participant_label}"
    if session:
        subject_id += f"_ses-{session}"
    if run:
        subject_id += f"_run-{run}"
        
    fs_dir = derivatives_dir / f"freesurfer_{version}" / subject_id
    expected_white = fs_dir / "surf/rh.white"

    if not fs_dir.exists():
        logger.info("FreeSurfer directory does not exist: %s", fs_dir)
        return None

    if not expected_white.exists():
        logger.warning(
            "FreeSurfer directory exists but %s is missing. "
            "This usually means FreeSurfer crashed or did not finish. "
            "Check the logs %s in the FreeSurfer output directory for details.",
            expected_white,
            "scripts/recon-all.log",
        )
        return None

    return fs_dir


def get_freesurfer_output_with_fallback(
    derivatives_dir: Path,
    participant_label: str,
    version: str,
    requested_session: Optional[str] = None,
    run: Optional[str] = None
) -> tuple[Optional[Path], Optional[str]]:
    """Check if FreeSurfer output exists for a subject, with session fallback.
    
    This function first tries to find FreeSurfer output for the exact session
    requested. If not found, it searches for any available FreeSurfer output
    for that participant (from a different session).
    
    This is useful for multi-session datasets where some sessions may only
    have functional data without anatomical scans.
    
    Args:
        derivatives_dir: Path to derivatives directory
        participant_label: Subject ID
        version: FreeSurfer version
        requested_session: The session we're looking for (can be None)
        run: Optional run number
        
    Returns:
        Tuple of (path_to_freesurfer_output, warning_message)
        - If exact match found: (path, None)
        - If fallback used: (path, warning_message)
        - If nothing found: (None, None)
    """
    # First, try exact match with requested session
    exact_match = get_freesurfer_output(
        derivatives_dir=derivatives_dir,
        participant_label=participant_label,
        version=version,
        session=requested_session,
        run=run
    )
    
    if exact_match:
        return exact_match, None
    
    # If no exact match and we have a specific session requested,
    # search for any available FreeSurfer output for this participant
    fs_base_dir = derivatives_dir / f"freesurfer_{version}"
    if not fs_base_dir.exists():
        return None, None
    
    # Look for any FreeSurfer output directories for this participant
    participant_prefix = f"sub-{participant_label}"
    fallback_dirs = []
    
    for item in fs_base_dir.iterdir():
        if item.is_dir() and item.name.startswith(participant_prefix):
            # Check if this is a valid FreeSurfer output
            if (item / "surf/rh.white").exists():
                fallback_dirs.append(item)
    
    if not fallback_dirs:
        return None, None
    
    # Sort by name for reproducibility (prefer earlier sessions)
    fallback_dirs.sort(key=lambda x: x.name)
    fallback_dir = fallback_dirs[0]
    
    # Extract session info from fallback directory name for warning message
    fallback_name = fallback_dir.name
    requested_desc = f"ses-{requested_session}" if requested_session else "no session"
    
    warning_msg = (
        f"FreeSurfer output not found for {participant_prefix} with {requested_desc}. "
        f"Using anatomical data from '{fallback_name}' instead. "
        f"This is common when a session only has functional data."
    )
    
    return fallback_dir, warning_msg


def build_apptainer_cmd(tool: str, **options) -> str:
    """Build Apptainer command for neuroimaging tools.
    
    This function builds the base Apptainer command with required bindings
    for each tool. Tool-specific options are passed via the 'tool_args'
    parameter and appended verbatim to the command.
    
    Parameters
    ----------
    tool : str
        Tool name ('freesurfer', 'fmriprep', 'qsiprep', etc.)
    **options : dict
        Required options vary by tool:
        - All tools: apptainer_img, rawdata, derivatives, participant_label
        - Most tools: fs_license (FreeSurfer license path)
        - tool_args: string of additional arguments passed to the container
        
    Returns
    -------
    str
        Complete Apptainer command string
    """
    tool_args = options.get('tool_args', '').strip()
    
    if tool == "freesurfer":
        if "fs_license" not in options:
            raise ValueError("FreeSurfer license file path is required")
        
        # Build subject ID with session and run if present
        subject_id = f"sub-{options['participant_label']}"
        if options.get('session'):
            subject_id += f"_ses-{options['session']}"
        if options.get('run'):
            subject_id += f"_run-{options['run']}"
        
        # Convert host paths to container paths
        rawdata_host = Path(options['rawdata'])
        t1w_host = Path(options['t1w'])
        
        try:
            t1w_relative = t1w_host.relative_to(rawdata_host)
            t1w_container = f"/rawdata/{t1w_relative}"
        except ValueError:
            t1w_container = str(t1w_host)
        
        # FreeSurfer containers set FREESURFER_HOME to /usr/local/freesurfer/{version}-1
        # and check $FREESURFER_HOME/.license. Bind to the versioned path when known.
        version = options.get('version', '')
        versioned_binding = (
            f"-B {options['fs_license']}:/usr/local/freesurfer/{version}-1/.license "
            if version else ""
        )

        cmd = (
            f"apptainer run --cleanenv --containall --writable-tmpfs "
            f"-B {options['fs_license']}:/usr/local/freesurfer/.license "
            f"-B {options['fs_license']}:/opt/freesurfer/.license "
            f"{versioned_binding}"
            f"-B {options['rawdata']}:/rawdata:ro -B {options['derivatives']}:/derivatives "
            f"-B {options['derivatives']}:/tmp:rw "
            f"--env TMPDIR=/tmp "
            f"--env FS_LICENSE=/opt/freesurfer/.license "
            f"{options['apptainer_img']} recon-all -all -subjid {subject_id} "
            f"-i {t1w_container} "
            f"-sd /derivatives/{options['output_label']}"
        )
        if tool_args:
            cmd += f" {tool_args}"
        return cmd
        
    elif tool == "fmriprep":
        if "fs_license" not in options:
            raise ValueError("FreeSurfer license file path is required")
        
        fs_subjects_dir = options.get('fs_subjects_dir')
        participant_label = options.get('participant_label', 'unknown')

        # Work dir and FreeSurfer staging MUST be on local (non-NFS) storage.
        # NFS-backed bind mounts can become stale during a long fMRIPrep run,
        # making /fsdir and /work inaccessible inside the container (ESTALE 116).
        # Default to /tmp which is on the local disk; override with env vars.
        #
        # TemplateFlow cache is kept on the derivatives filesystem (NFS) because
        # it is large (~GB) and should persist across runs to avoid re-downloads.
        derivatives_root = Path(options['derivatives'])
        work_root = Path(os.environ.get('LN2T_FMRIPREP_WORKDIR',
                        str(DEFAULT_FMRIPREP_WORKDIR)))
        templateflow_root = Path(os.environ.get('LN2T_TEMPLATEFLOW_DIR',
                                                 str(derivatives_root / '.templateflow')))

        # Keep /work and /fsdir staging in sibling directories. This is critical
        # because fMRIPrep's --clean-workdir removes contents of /work at startup;
        # if /fsdir staging lives under /work, it can disappear mid-run.
        subject_root = work_root / f"sub-{participant_label}"
        work_dir_host = subject_root / "work"
        fsdir_staging = subject_root / "fsdir_staging"
        tmp = subject_root / "tmp"
        work_dir_host.mkdir(parents=True, exist_ok=True)
        fsdir_staging.mkdir(parents=True, exist_ok=True)
        templateflow_root.mkdir(parents=True, exist_ok=True)
        tmp.mkdir(parents=True, exist_ok=True)
        
        # Build bindings
        bindings = [
            f"-B {options['fs_license']}:/opt/freesurfer/license.txt:ro",
            f"-B {options['rawdata']}:/data:ro",
            f"-B {options['derivatives']}:/out",
            f"-B {work_dir_host}:/work",
            f"-B {templateflow_root}:/templateflow",
            f"-B {tmp}:/tmp"
        ]
        
        # Environment variables for FreeSurfer
        env_flags = (
            "--env FS_LICENSE=/opt/freesurfer/license.txt "
            "--env TEMPLATEFLOW_HOME=/templateflow "
            "--env XDG_CACHE_HOME=/work/.cache"
        )
        
        # Add FreeSurfer subjects directory binding if available.
        #
        # fMRIPrep's fsdir_run_* node copies the container's fsaverage tree
        # into SUBJECTS_DIR and also writes derived surfaces back into
        # /fsdir/sub-<id>, so /fsdir must be fully writable and host-backed.
        #
        # Strategy: stage a writable copy of the subject tree inside the work
        # area, then bind that staging dir as /fsdir. The host FreeSurfer
        # derivatives remain immutable; fMRIPrep writes only to the staged copy.
        # Staging also normalises session-labelled names (sub-<id>_ses-<session>)
        # to the plain sub-<id> name fMRIPrep expects.
        fs_args = ""
        fs_subject_dir = options.get('fs_subject_dir')  # raw subject dir from host
        if fs_subject_dir:
            staged_subject = fsdir_staging / f"sub-{participant_label}"
            if not options.get('dry_run', False):
                if fsdir_staging.exists():
                    shutil.rmtree(fsdir_staging)
                fsdir_staging.mkdir(parents=True, exist_ok=True)
                shutil.copytree(fs_subject_dir, staged_subject)
                logger.info(f"Staged writable FreeSurfer tree: {staged_subject}")
            bindings.append(f"-B {fsdir_staging}:/fsdir")
            env_flags += " --env SUBJECTS_DIR=/fsdir"
            fs_args = " --fs-subjects-dir /fsdir"
        
        cmd = (
            f"apptainer run --cleanenv --containall --writable-tmpfs "
            f"{' '.join(bindings)} "
            f"{env_flags} "
            f"{options['apptainer_img']} "
            f"/data /out participant "
            f"--participant-label {options['participant_label']} "
            f"--work-dir /work "
            f"--clean-workdir "
            f"--skip-bids-validation{fs_args}"
        )
        if tool_args:
            cmd += f" {tool_args}"
        return cmd

    elif tool == "aslprep":
        if "fs_license" not in options:
            raise ValueError("FreeSurfer license file path is required")

        participant_label = options.get('participant_label', 'unknown')

        # Work dir and FreeSurfer staging MUST be on local (non-NFS) storage,
        # for the same reasons documented in the fMRIPrep branch above.
        derivatives_root = Path(options['derivatives'])
        work_root = Path(os.environ.get('LN2T_ASLPREP_WORKDIR',
                        str(DEFAULT_ASLPREP_WORKDIR)))
        templateflow_root = Path(os.environ.get('LN2T_TEMPLATEFLOW_DIR',
                                                 str(derivatives_root / '.templateflow')))

        subject_root = work_root / f"sub-{participant_label}"
        work_dir_host = subject_root / "work"
        fsdir_staging = subject_root / "fsdir_staging"
        tmp = subject_root / "tmp"
        work_dir_host.mkdir(parents=True, exist_ok=True)
        fsdir_staging.mkdir(parents=True, exist_ok=True)
        templateflow_root.mkdir(parents=True, exist_ok=True)
        tmp.mkdir(parents=True, exist_ok=True)

        bindings = [
            f"-B {options['fs_license']}:/opt/freesurfer/license.txt:ro",
            f"-B {options['rawdata']}:/data:ro",
            f"-B {options['derivatives']}:/out",
            f"-B {work_dir_host}:/work",
            f"-B {templateflow_root}:/templateflow",
            f"-B {tmp}:/tmp"
        ]

        # Bind the dataset code directory at /code so custom config files
        # (e.g. --bids-filter-file) can be referenced via --tool-args, mirroring QSIRecon.
        dataset_code = options.get('dataset_code')
        if dataset_code:
            bindings.append(f"-B {dataset_code}:/code:ro")

        env_flags = (
            "--env FS_LICENSE=/opt/freesurfer/license.txt "
            "--env TEMPLATEFLOW_HOME=/templateflow "
            "--env XDG_CACHE_HOME=/work/.cache"
        )

        # Stage a writable copy of the FreeSurfer subject tree, same rationale
        # as fMRIPrep: ASLPrep's fsdir handling copies/writes into SUBJECTS_DIR.
        fs_args = ""
        fs_subject_dir = options.get('fs_subject_dir')
        if fs_subject_dir:
            staged_subject = fsdir_staging / f"sub-{participant_label}"
            if not options.get('dry_run', False):
                if fsdir_staging.exists():
                    shutil.rmtree(fsdir_staging)
                fsdir_staging.mkdir(parents=True, exist_ok=True)
                shutil.copytree(fs_subject_dir, staged_subject)
                logger.info(f"Staged writable FreeSurfer tree: {staged_subject}")
            bindings.append(f"-B {fsdir_staging}:/fsdir")
            env_flags += " --env SUBJECTS_DIR=/fsdir"
            fs_args = " --fs-subjects-dir /fsdir"
        elif not options.get('allow_fs_reconall', False):
            fs_args = " --fs-no-reconall"

        cmd = (
            f"apptainer run --cleanenv --containall --writable-tmpfs "
            f"{' '.join(bindings)} "
            f"{env_flags} "
            f"{options['apptainer_img']} "
            f"/data /out participant "
            f"--participant-label {options['participant_label']} "
            f"--fs-license-file /opt/freesurfer/license.txt "
            f"--work-dir /work "
            f"--clean-workdir "
            f"--skip-bids-validation{fs_args}"
        )
        if tool_args:
            cmd += f" {tool_args}"
        return cmd

    elif tool == "qsiprep":
        if "fs_license" not in options:
            raise ValueError("FreeSurfer license file path is required")
        
        derivatives_dir = Path(options['derivatives'])
        container_tmp = derivatives_dir / ".container_tmp"
        container_work = derivatives_dir / ".container_work"
        container_tmp.mkdir(parents=True, exist_ok=True)
        container_work.mkdir(parents=True, exist_ok=True)
        
        cmd = (
            f"apptainer run --cleanenv --containall --writable-tmpfs "
            f"-B {options['fs_license']}:/opt/freesurfer/license.txt "
            f"-B {options['rawdata']}:/data:ro "
            f"-B {options['derivatives']}:/out "
            f"-B {container_work}:/work "
            f"-B {container_tmp}:/tmp:rw "
            f"--env TMPDIR=/tmp "
            f"{options['apptainer_img']} " 
            f"/data /out participant "
            f"--participant-label {options['participant_label']} "
            f"--fs-license-file /opt/freesurfer/license.txt "
            f"--skip-bids-validation "
            f"--work-dir /work"
        )
        if tool_args:
            cmd += f" {tool_args}"
        return cmd
        
    elif tool == "qsirecon":
        if "fs_license" not in options:
            raise ValueError("FreeSurfer license file path is required")
        
        qsiprep_dir = options.get('qsiprep_dir', '')
        if not qsiprep_dir:
            raise ValueError("qsiprep_dir is required for QSIRecon")
        
        # Extract version from apptainer image filename
        img_filename = Path(options['apptainer_img']).name
        version_match = re.search(r'qsirecon\.([^.]+)\.sif', img_filename)
        version = version_match.group(1) if version_match else '1.1.1'
        
        # Extract dataset name from qsiprep_dir path
        # qsiprep_dir is typically /path/to/derivatives/qsiprep_VERSION
        qsiprep_path = Path(qsiprep_dir)
        dataset_name = None
        if qsiprep_path.parent.name.endswith('-derivatives'):
            dataset_name = qsiprep_path.parent.name.replace('-derivatives', '')
        
        derivatives_dir = Path(options['derivatives'])
        qsirecon_workdir = derivatives_dir / '.container_work'
        qsirecon_tmpdir = derivatives_dir / '.container_tmp'
        qsirecon_workdir.mkdir(parents=True, exist_ok=True)
        qsirecon_tmpdir.mkdir(parents=True, exist_ok=True)
        
        # Build bindings list
        bindings = [
            f"-B {options['fs_license']}:/opt/freesurfer/license.txt",
            f"-B {qsiprep_dir}:/data:ro",
            f"-B {options['derivatives']}:/out",
            f"-B {qsirecon_workdir}:/work"
        ]
        
        # Add code directory binding if dataset_name is available
        if dataset_name:
            code_dir = Path.home() / "code" / f"{dataset_name}-code"
            bindings.append(f"-B {code_dir}:/code:ro")
        
        cmd = (
            f"apptainer run --containall --writable-tmpfs "
            f"-B {qsirecon_tmpdir}:/tmp:rw "
            f"--env TMPDIR=/tmp "
            + " ".join(bindings) + " "
            f"{options['apptainer_img']} "
            f"/data /out participant "
            f"--participant-label {options['participant_label']} "
            f"--fs-license-file /opt/freesurfer/license.txt "
            f"-w /work"
        )
        if tool_args:
            cmd += f" {tool_args}"
        return cmd
        
    elif tool == "fastsurfer":
        if "fs_license" not in options:
            raise ValueError("FreeSurfer license file path is required for FastSurfer")
        
        # Build subject ID with session and run if present
        subject_id = f"sub-{options['participant_label']}"
        if options.get('session'):
            subject_id += f"_ses-{options['session']}"
        if options.get('run'):
            subject_id += f"_run-{options['run']}"
        
        # Convert host paths to container paths
        rawdata_host = Path(options['rawdata'])
        t1w_host = Path(options['t1w'])
        
        try:
            t1w_relative = t1w_host.relative_to(rawdata_host)
            t1w_container = f"/data/{t1w_relative}"
        except ValueError:
            t1w_container = str(t1w_host)
        
        # FastSurfer benefits from GPU, enable by default
        cmd = (
            f"apptainer exec --nv "
            f"-B {options['fs_license']}:/fs_license/license.txt:ro "
            f"-B {options['rawdata']}:/data:ro "
            f"-B {options['derivatives']}:/output "
            f"{options['apptainer_img']} "
            f"/fastsurfer/run_fastsurfer.sh "
            f"--sid {subject_id} "
            f"--sd /output/{options['output_label']} "
            f"--t1 {t1w_container} "
            f"--fs_license /fs_license/license.txt"
        )
        if tool_args:
            cmd += f" {tool_args}"
        return cmd
        
    elif tool == "meld_graph":
        # MELD Graph for lesion detection
        meld_data_dir = options.get('meld_data_dir', '')
        fs_license = options.get('fs_license', '/opt/freesurfer/.license')
        participant_label = options['participant_label']
        
        # Build the base command with GPU support
        cmd_parts = [
            "apptainer exec --nv",
            f"-B {meld_data_dir}:/data",
            f"-B {fs_license}:/license.txt:ro",
            "--env FS_LICENSE=/license.txt",
        ]
        
        # Add FreeSurfer outputs bind if using precomputed
        fs_subjects_dir = options.get('fs_subjects_dir', '')
        if fs_subjects_dir:
            cmd_parts.append(f"-B {fs_subjects_dir}:/data/output/fs_outputs")
        
        cmd_parts.append(f"{options['apptainer_img']}")
        
        # Build the Python command
        subject_arg = f"-id sub-{participant_label}"
        cmd_parts.append(f"/bin/bash -c 'cd /app && python scripts/new_patient_pipeline/new_pt_pipeline.py {subject_arg}")
        
        if tool_args:
            cmd_parts[-1] = cmd_parts[-1] + f" {tool_args}"
        
        cmd_parts[-1] = cmd_parts[-1] + "'"
        
        return " ".join(cmd_parts)
        
    elif tool == "cvrmap":
        # CVRmap for cerebrovascular reactivity mapping
        fmriprep_dir = options.get('fmriprep_dir', '')
        if not fmriprep_dir:
            raise ValueError("fmriprep_dir is required for CVRmap")
        
        cmd = (
            f"apptainer run "
            f"-B {options['rawdata']}:/data:ro "
            f"-B {options['derivatives']}:/derivatives "
            f"-B {fmriprep_dir}:/fmriprep:ro "
            f"{options['apptainer_img']} "
            f"/data /derivatives/{options['output_label']} participant "
            f"--participant-label {options['participant_label']} "
            f"--derivatives fmriprep=/fmriprep"
        )
        if tool_args:
            cmd += f" {tool_args}"
        return cmd
    
    elif tool == "mri2print":
        # MRI2Print for 3D printable models - requires FreeSurfer outputs
        # mri2print uses non-BIDS-app syntax: mri2print -f /path/to/freesurfer -o /output subject_id
        if not options.get('fs_subjects_dir'):
            raise ValueError("FreeSurfer subjects directory is required for mri2print")
        
        bindings = [
            f"-B {options['fs_subjects_dir']}:/fsdir",
            f"-B {options['derivatives']}:/derivatives"
        ]
        
        cmd = (
            f"apptainer run "
            f"{' '.join(bindings)} "
            f"{options['apptainer_img']} "
            f"-f /fsdir "
            f"-o /derivatives/{options['output_label']} "
            f"{options['participant_label']}"
        )
        if tool_args:
            cmd += f" {tool_args}"
        return cmd
    
    elif tool == "bids_validator":
        # BIDS Validator for dataset validation
        cmd = (
            f"apptainer exec "
            f"-B {options['rawdata']}:/data:ro "
            f"--env DENO_DIR=/tmp/deno-dir "
            f"{options['apptainer_img']} "
            f"deno -A /src/bids-validator.js /data"
        )
        if tool_args:
            cmd += f" {tool_args}"
        return cmd

    elif tool == "mriqc":
        # MRIQC for participant- and group-level quality analysis.
        analysis_level = options.get('analysis_level', 'participant')
        if analysis_level not in ['participant', 'group']:
            raise ValueError("MRIQC analysis_level must be 'participant' or 'group'")

        # Mount FreeSurfer license in standard location for SynthStrip compatibility.
        cmd = (
            f"apptainer run --cleanenv --containall --writable-tmpfs "
            f"-B {options['rawdata']}:/data:ro "
            f"-B {options['derivatives']}:/out "
            f"-B {options['fs_license']}:/opt/freesurfer/license.txt:ro "
            f"--env TMPDIR=/out/.tmp "
            f"--env FS_LICENSE=/opt/freesurfer/license.txt "
            f"--env PYTHONNOUSERSITE=1 "
            f"--env PYTHONPATH= "
            f"{options['apptainer_img']} "
            f"/data /out {analysis_level}"
        )

        if analysis_level == 'participant':
            participant_label = options.get('participant_label')
            if not participant_label:
                raise ValueError("participant_label is required for MRIQC participant-level runs")
            cmd += f" --participant-label {participant_label}"

        # Enforce privacy-preserving behavior by default.
        if options.get('enforce_no_sub', False) and '--no-sub' not in tool_args:
            tool_args = f"{tool_args} --no-sub".strip()

        # Keep MRIQC intermediate files in writable bound storage by default.
        if '--work-dir' not in tool_args and '-w ' not in tool_args:
            tool_args = f"{tool_args} --work-dir /out/.mriqc_work".strip()

        # Set conservative defaults to reduce OOM risk unless user overrides.
        if '--nprocs' not in tool_args and '--n_procs' not in tool_args and '--n-cpus' not in tool_args:
            tool_args = f"{tool_args} --nprocs 2".strip()
        if '--omp-nthreads' not in tool_args and '--ants-nthreads' not in tool_args:
            tool_args = f"{tool_args} --omp-nthreads 1".strip()
        if '--mem ' not in tool_args and '--mem=' not in tool_args and '--mem_gb' not in tool_args and '--mem-gb' not in tool_args:
            tool_args = f"{tool_args} --mem 8".strip()

        if tool_args:
            cmd += f" {tool_args}"
        return cmd
    
    else:
        raise ValueError(f"Unsupported tool: {tool}")


def launch_apptainer(
    apptainer_cmd: str,
    cleanup_success_dirs: Optional[Iterable[Path]] = None,
    suppress_noncritical_multiprocessing_traceback: bool = False,
    dry_run: bool = False,
) -> int:
    """Launch Apptainer command and return exit code.
    
    Args:
        apptainer_cmd: The Apptainer command to execute
        cleanup_success_dirs: Optional host directories to cleanup after a
            successful run. Cleanup removes ``pymp-*`` directories and hidden
            runtime temp/work folders created by this wrapper.
        suppress_noncritical_multiprocessing_traceback: Hide the known
            multiprocessing finalizer traceback for ``/tmp/pymp-*`` cleanup.
            Suppressed tracebacks are restored when the process exits non-zero.
        dry_run: Print the command without launching or cleaning up.
        
    Returns:
        Exit code (0 = success, non-zero = error)
    """
    if dry_run:
        print(f"Dry run - Apptainer command (not executed):\n{apptainer_cmd}")
        return 0

    logger.info("=" * 80)
    logger.info("Launching Apptainer container")
    logger.info("=" * 80)
    logger.info(f"Command:\n{apptainer_cmd}")
    logger.info("=" * 80)
    
    try:
        # Use Popen for streamed output and optional stderr filtering.
        proc = subprocess.Popen(
            apptainer_cmd,
            shell=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        suppressed_tracebacks = _stream_subprocess_output(
            proc,
            suppress_noncritical_multiprocessing_traceback,
        )
        exit_code = proc.wait()

        if exit_code != 0 and suppressed_tracebacks:
            for tb in suppressed_tracebacks:
                sys.stderr.write(tb)
            sys.stderr.flush()

        if exit_code == 0 and suppressed_tracebacks:
            logger.info(
                "Suppressed %d non-critical multiprocessing tmpdir traceback(s)",
                len(suppressed_tracebacks),
            )

        if exit_code == 0 and cleanup_success_dirs:
            cleanup_dirs = [Path(p) for p in cleanup_success_dirs]
            _cleanup_pymp_dirs(cleanup_dirs)
            _cleanup_runtime_dirs(cleanup_dirs)
        return exit_code
    except KeyboardInterrupt:
        logger.error("Apptainer run interrupted by user (KeyboardInterrupt)")
        # Use 130 to indicate termination by SIGINT
        return 130


def get_additional_contrasts(
    layout: BIDSLayout,
    participant_label: str,
    session: Optional[str] = None,
    run: Optional[str] = None,
    scope: str = "raw"
) -> Dict[str, Optional[str]]:
    """Get T2w and FLAIR images for a subject if they exist.
    
    Args:
        layout: BIDSLayout object
        participant_label: Subject ID
        session: Optional session ID
        run: Optional run number
        
    Returns:
        Dictionary with T2w and FLAIR file paths
    """
    filters = {
        'subject': participant_label,
        'scope': scope,
        'extension': '.nii.gz',
        'session': session,
        'run': run
    }
    
    # Remove None values from filters
    filters = {k: v for k, v in filters.items() if v is not None}
    
    t2w = layout.get(suffix='T2w', return_type='filename', **filters)
    flair = layout.get(suffix='FLAIR', return_type='filename', **filters)
    
    return {
        't2w': t2w[0] if t2w else None,
        'flair': flair[0] if flair else None
    }


def setup_meld_data_structure(
    dataset_derivatives: Path,
    dataset_code: Path,
    meld_version: str
) -> tuple[Path, Path, Path]:
    """Setup MELD Graph specific directory structure.
    
    MELD expects:
    - /data/input/{subject_id}/T1/ and /data/input/{subject_id}/FLAIR/
    - /data/output/predictions_reports/
    - /data/output/fs_outputs/ (for FreeSurfer outputs)
    - /data/output/preprocessed_surf_data/
    - Config files in data/input
    - MELD-compatible weights and data in the versioned derivatives directory
    
    Args:
        dataset_derivatives: Path to dataset derivatives directory (~/derivatives/{dataset}-derivatives)
        dataset_code: Dataset code directory (retained for API compatibility)
        meld_version: MELD Graph version
        
    Returns:
        Tuple of (meld_data_dir, meld_config_dir, meld_output_dir)
    """
    # Create MELD-specific directories in derivatives folder for weights/output
    meld_base = dataset_derivatives / f"meld_graph_{meld_version}"
    meld_data_dir = meld_base / "data"
    
    # Create structure
    meld_input_dir = meld_data_dir / "input"
    meld_config_dir = meld_input_dir
    meld_output_dir = meld_data_dir / "output"
    
    meld_input_dir.mkdir(parents=True, exist_ok=True)
    meld_output_dir.mkdir(parents=True, exist_ok=True)
    meld_config_dir.mkdir(parents=True, exist_ok=True)
    
    # Create output subdirectories
    (meld_output_dir / "predictions_reports").mkdir(exist_ok=True)
    (meld_output_dir / "fs_outputs").mkdir(exist_ok=True)
    (meld_output_dir / "preprocessed_surf_data").mkdir(exist_ok=True)
    
    # Note: meld_params is created by MELD's prepare_classifier.py
    # when it downloads the templates (fsaverage_sym, etc.)
    # We don't create it here to avoid the "already exists" check in get_meld_params()
    
    return meld_data_dir, meld_config_dir, meld_output_dir


def create_meld_config_json(
    config_dir: Path,
    use_bids: bool = True,
    include_flair: bool = False,
) -> Path:
    """Create MELD configuration JSON file.
    
    Args:
        config_dir: Directory to save config file
        use_bids: Whether to use BIDS format (default: True)
        include_flair: Whether the BIDS input configuration includes FLAIR
        
    Returns:
        Path to created config file
    """
    config_file = config_dir / "meld_bids_config.json"
    
    if use_bids:
        config = {
            "T1": {
                "session": None,
                "datatype": "anat",
                "suffix": "T1w"
            }
        }
        if include_flair:
            config["FLAIR"] = {
                "session": None,
                "datatype": "anat",
                "suffix": "FLAIR"
            }
    else:
        # MELD format - simple structure
        config = {
            "format": "MELD"
        }
    
    with open(config_file, 'w') as f:
        json.dump(config, f, indent=2)
    
    logger.info(f"Created MELD config: {config_file}")
    return config_file


def create_meld_dataset_description(config_dir: Path, dataset_name: str) -> Path:
    """Create dataset_description.json for MELD.
    
    Args:
        config_dir: Directory to save file
        dataset_name: Name of the dataset
        
    Returns:
        Path to created file
    """
    desc_file = config_dir / "dataset_description.json"
    
    if desc_file.exists():
        return desc_file
    
    description = {
        "Name": dataset_name,
        "BIDSVersion": "1.0.2"
    }
    
    with open(desc_file, 'w') as f:
        json.dump(description, f, indent=2)
    
    logger.info(f"Created dataset description: {desc_file}")
    return desc_file


def prepare_meld_input_symlinks(
    meld_input_dir: Path,
    layout: BIDSLayout,
    participant_label: str,
    include_flair: bool = False,
) -> bool:
    """Create symlinks in MELD input structure for a participant.
    
    MELD expects: input/{subject_id}/T1/T1.nii.gz and input/{subject_id}/FLAIR/FLAIR.nii.gz
    
    Args:
        meld_input_dir: MELD input directory
        layout: BIDS layout
        participant_label: Subject ID
        include_flair: Link FLAIR only when selected for the run
        
    Returns:
        True if successful, False otherwise
    """
    subject_input_dir = meld_input_dir / f"sub-{participant_label}"
    
    # Get T1 file
    t1_files = layout.get(
        subject=participant_label,
        suffix='T1w',
        extension=['.nii', '.nii.gz'],
        return_type='filename'
    )
    
    if not t1_files:
        logger.error(f"No T1w found for sub-{participant_label}")
        return False
    if len(t1_files) != 1:
        logger.error(
            f"Expected exactly one T1w image for sub-{participant_label}, "
            f"found {len(t1_files)}. Disambiguate BIDS acquisitions before MELD Graph."
        )
        return False
    
    # Create T1 directory and symlink
    t1_dir = subject_input_dir / "T1"
    t1_dir.mkdir(parents=True, exist_ok=True)
    t1_link = t1_dir / "T1.nii.gz"
    
    source_t1 = Path(t1_files[0]).resolve()
    if t1_link.is_symlink() and (
        not t1_link.exists() or t1_link.resolve() != source_t1
    ):
        t1_link.unlink()
    elif t1_link.exists() and not t1_link.is_symlink():
        raise FileExistsError(f"Refusing to replace non-symlink MELD input: {t1_link}")
    if not t1_link.exists():
        t1_link.symlink_to(source_t1)
        logger.info(f"Created T1 symlink for sub-{participant_label}")

    flair_files = layout.get(
        subject=participant_label,
        suffix='FLAIR',
        extension=['.nii', '.nii.gz'],
        return_type='filename'
    )
    flair_link = subject_input_dir / "FLAIR" / "FLAIR.nii.gz"
    if include_flair:
        if not flair_files:
            logger.error(f"--include-flair was requested but no FLAIR image exists for sub-{participant_label}")
            return False
        if len(flair_files) != 1:
            logger.error(
                f"Expected exactly one FLAIR image for sub-{participant_label}, "
                f"found {len(flair_files)}. Disambiguate BIDS acquisitions before MELD Graph."
            )
            return False
        flair_dir = subject_input_dir / "FLAIR"
        flair_dir.mkdir(parents=True, exist_ok=True)
        source_flair = Path(flair_files[0]).resolve()
        if flair_link.is_symlink() and (
            not flair_link.exists() or flair_link.resolve() != source_flair
        ):
            flair_link.unlink()
        elif flair_link.exists() and not flair_link.is_symlink():
            raise FileExistsError(f"Refusing to replace non-symlink MELD input: {flair_link}")
        if not flair_link.exists():
            flair_link.symlink_to(source_flair)
            logger.info(f"Created FLAIR symlink for sub-{participant_label}")
    elif flair_link.is_symlink():
        flair_link.unlink()
    
    return True


def download_meld_weights(
    apptainer_img: str,
    meld_data_dir: Path,
    fs_license: str
) -> bool:
    """Download MELD Graph model weights and parameters using prepare_classifier.py.
    
    Args:
        apptainer_img: Path to MELD Graph apptainer image
        meld_data_dir: Path to MELD data directory
        fs_license: Path to FreeSurfer license
        
    Returns:
        True if successful, False otherwise
    """
    logger.info("Downloading MELD Graph model weights and parameters...")
    
    # Use prepare_classifier.py with --skip-config to avoid interactive prompts
    # This downloads: test data, meld_params, and models
    # Note: --nv flag added for consistency, though GPU not needed for download
    cmd = (
        f"apptainer exec "
        f"--nv "
        f"-B {meld_data_dir}:/data "
        f"-B {fs_license}:/license.txt:ro "
        f"--env FS_LICENSE=/license.txt "
        f"{apptainer_img} "
        f"/bin/bash -c 'cd /app && python scripts/new_patient_pipeline/prepare_classifier.py --skip-config'"
    )
    
    logger.info(f"Running: {cmd}")
    exit_status = os.system(cmd)
    exit_code = exit_status >> 8
    
    if exit_code == 0:
        logger.info("Successfully downloaded MELD Graph weights and parameters")
        
        # Verify meld_params was actually populated
        meld_params_path = meld_data_dir / "meld_params"
        if meld_params_path.exists() and any(meld_params_path.iterdir()):
            logger.info(f"✓ Verified meld_params directory is populated")
        else:
            logger.warning(f"⚠ meld_params directory still empty after download!")
            return False
        
        return True
    else:
        logger.error(f"Failed to download MELD Graph weights and parameters (exit code: {exit_code})")
        return False


def get_dataset_initials(dataset: str) -> str:
    """Infer dataset initials from the dataset name.
    
    The dataset name follows the pattern: YYYY-Name_Parts-hexhash
    Initials are the first letter of each word in the name part.
    
    Args:
        dataset: Dataset name (e.g., "2024-Happy_Panda-236462bcdc71")
        
    Returns:
        Initials string (e.g., "HP")
        
    Examples:
        >>> get_dataset_initials("2024-Happy_Panda-236462bcdc71")
        'HP'
        >>> get_dataset_initials("2023-My_Cool_Dataset-abc123")
        'MCD'
    """
    parts = dataset.split('-')
    if len(parts) >= 2:
        name_part = parts[1]
        words = name_part.replace('_', ' ').split()
        return ''.join([w[0].upper() for w in words if w])
    return ''


def get_missing_participants(
    dataset: str,
    tool: str,
    rawdata_dir: Optional[Path] = None,
    derivatives_dir: Optional[Path] = None,
    tool_version: Optional[str] = None,
    tool_output_label: Optional[str] = None
) -> List[str]:
    """Find participants in rawdata but missing from tool derivatives.
    
    Compares participants in rawdata/{dataset}-rawdata to those in
    derivatives/{dataset}-derivatives/{tool_version}/{tool_output_label}.
    
    Parameters
    ----------
    dataset : str
        Dataset name
    tool : str
        Tool name (freesurfer, fastsurfer, fmriprep, qsiprep, qsirecon, meld_graph, etc.)
    rawdata_dir : Optional[Path]
        Path to rawdata directory (default: ~/rawdata)
    derivatives_dir : Optional[Path]
        Path to derivatives directory (default: ~/derivatives)
    tool_version : Optional[str]
        Tool version (e.g., "7.3.2"). Used to build output directory name.
        If None, will try to auto-detect from existing directories.
    tool_output_label : Optional[str]
        Custom output label (e.g., "my_custom_output"). If None, uses "{tool}_{version}".
        
    Returns
    -------
    List[str]
        List of missing participant IDs (without 'sub-' prefix), sorted
    """
    from ln2t_tools.utils.defaults import DEFAULT_RAWDATA, DEFAULT_DERIVATIVES
    
    if rawdata_dir is None:
        rawdata_dir = DEFAULT_RAWDATA
    if derivatives_dir is None:
        derivatives_dir = DEFAULT_DERIVATIVES
    
    rawdata_dir = Path(rawdata_dir).resolve()
    derivatives_dir = Path(derivatives_dir).resolve()
    
    # Find rawdata participants
    rawdata_dataset_dir = rawdata_dir / f"{dataset}-rawdata"
    if not rawdata_dataset_dir.exists():
        logger.error(f"Rawdata directory not found: {rawdata_dataset_dir}")
        return []
    
    # Get all sub-* directories from rawdata
    rawdata_participants = set()
    for subdir in rawdata_dataset_dir.iterdir():
        if subdir.is_dir() and subdir.name.startswith('sub-'):
            participant_id = subdir.name[4:]  # Remove 'sub-' prefix
            rawdata_participants.add(participant_id)
    
    if not rawdata_participants:
        logger.warning(f"No participants found in {rawdata_dataset_dir}")
        return []
    
    # Find tool derivatives participants
    derivatives_dataset_dir = derivatives_dir / f"{dataset}-derivatives"

    if tool == "meld_graph":
        tool_output_dir = (
            derivatives_dataset_dir
            / f"meld_graph_{tool_version}"
            / "data"
            / "output"
            / "predictions_reports"
        )
        if tool_output_dir.is_dir():
            tool_participants = {
                subdir.name[4:]
                for subdir in tool_output_dir.iterdir()
                if subdir.is_dir() and subdir.name.startswith("sub-")
            }
        else:
            tool_participants = set()
        return sorted(rawdata_participants - tool_participants)
    
    # Build tool output directory name
    if tool_output_label:
        tool_output_dir = derivatives_dataset_dir / tool_output_label
    else:
        # Try to find matching tool output directory
        # Pattern: {tool}_{version} or just {tool}
        if not derivatives_dataset_dir.exists():
            logger.warning(f"Derivatives directory not found: {derivatives_dataset_dir}")
            return sorted(list(rawdata_participants))
        
        # Find the tool directory (could be multiple versions)
        matching_dirs = list(derivatives_dataset_dir.glob(f"{tool}*"))
        if not matching_dirs:
            logger.warning(f"No {tool} output found in {derivatives_dataset_dir}")
            return sorted(list(rawdata_participants))
        
        # Use the most recent one (by creation time) or specified version
        if tool_version:
            tool_output_dir = derivatives_dataset_dir / f"{tool}_{tool_version}"
        else:
            # Sort by modification time, get the most recent
            tool_output_dir = sorted(matching_dirs, key=lambda x: x.stat().st_mtime, reverse=True)[0]
    
    # Get all sub-* directories from tool derivatives
    tool_participants = set()
    if tool_output_dir.exists():
        for subdir in tool_output_dir.iterdir():
            if subdir.is_dir() and subdir.name.startswith('sub-'):
                participant_id = subdir.name[4:]  # Remove 'sub-' prefix
                tool_participants.add(participant_id)
    
    # Find missing participants (in rawdata but not in tool derivatives)
    missing = rawdata_participants - tool_participants
    
    return sorted(list(missing))


def print_missing_participants_report(
    dataset: str,
    tool: str,
    missing_participants: List[str],
    tool_version: Optional[str] = None,
    command_prefix: str = "ln2t_tools"
) -> None:
    """Print a nicely formatted report of missing participants and suggested command.
    
    Parameters
    ----------
    dataset : str
        Dataset name
    tool : str
        Tool name
    missing_participants : List[str]
        List of missing participant IDs
    command_prefix : str
        Command prefix (default: "ln2t_tools")
    """
    if not missing_participants:
        logger.info(f"\n{'='*70}")
        logger.info(f"✓ No missing participants for {tool}")
        logger.info(f"All rawdata participants have {tool} derivatives")
        logger.info(f"{'='*70}\n")
        return
    
    logger.info(f"\n{'='*70}")
    logger.info(f"Missing Participants for {tool.upper()}")
    logger.info(f"{'='*70}")
    logger.info(f"Dataset: {dataset}")
    logger.info(f"Tool: {tool}")
    logger.info(f"Missing: {len(missing_participants)} participant(s)\n")
    
    for participant in missing_participants:
        logger.info(f"  - {participant}")
    
    logger.info(f"\n{'='*70}")
    logger.info(f"Suggested Command (ready to copy-paste):")
    logger.info(f"{'='*70}\n")
    
    # Build suggested command
    cmd = f"{command_prefix} {tool} --dataset {dataset}"
    if tool_version:
        cmd += f" --version {tool_version}"
    cmd += " --participant-label"
    for participant in missing_participants:
        cmd += f" {participant}"
    
    logger.info(cmd)
    logger.info(f"\n{'='*70}\n")
