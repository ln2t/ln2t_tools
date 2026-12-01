"""Tests for local command previews without container execution."""
import contextlib
import io
import logging
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from ln2t_tools import ln2t_tools as runner
from ln2t_tools.cli.cli import parse_args
from ln2t_tools.tools import get_all_tools
from ln2t_tools.utils.utils import build_apptainer_cmd, ensure_image_exists, launch_apptainer


class DryRunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.raw = self.root / "raw" / "study-rawdata"
        self.raw.mkdir(parents=True)
        self.derivatives = self.root / "derivatives"
        self.code = self.root / "code"
        self.license = self.root / "license.txt"
        self.license.touch()
        self.scan = self.raw / "sub-01_T1w.nii.gz"
        self.scan.touch()
        self.layout = Mock()
        self.layout.get.return_value = [str(self.scan)]
        self.layout.get_subjects.return_value = ["01"]
        self.layout.parse_file_entities.return_value = {}

    def args(self, tool, *extra):
        with patch.object(sys, "argv", ["ln2t_tools", tool, "--dataset", "study",
                                       "--version", "1.0.0",
                                       "--fs-license", str(self.license), *extra]):
            return parse_args()

    def run_main(self, args):
        manager = Mock()
        manager.acquire_instance_lock.return_value = True
        out = io.StringIO()
        with patch.object(runner, "DEFAULT_RAWDATA", self.raw.parent), \
             patch.object(runner, "DEFAULT_DERIVATIVES", self.derivatives), \
             patch.object(runner, "DEFAULT_CODE", self.code), \
             patch.object(runner, "BIDSLayout", return_value=self.layout), \
             patch.object(runner, "check_participants_exist", return_value=["01"]), \
             patch.object(runner, "InstanceManager", return_value=manager), \
             patch.object(runner, "check_apptainer_is_installed") as check_apptainer, \
             patch("subprocess.Popen", side_effect=AssertionError("container launched")), \
             patch("subprocess.run", side_effect=AssertionError("container built or launched")), \
             contextlib.redirect_stdout(out), \
             self.assertLogs("ln2t_tools", level="INFO") as logs:
            result = runner.main(args)
        check_apptainer.assert_not_called()
        return result, out.getvalue(), "\n".join(logs.output)

    def test_every_pipeline_accepts_option(self):
        self.args("freesurfer")
        for tool in get_all_tools():
            with self.subTest(tool=tool):
                self.assertTrue(self.args(tool, "--dry-run").dry_run)
                self.assertFalse(self.args(tool).dry_run)

    def test_preview_prints_even_when_logging_is_silent_and_does_not_cleanup(self):
        output = io.StringIO()
        with patch("subprocess.Popen") as popen, \
             patch("ln2t_tools.utils.utils._cleanup_pymp_dirs") as cleanup, \
             patch.object(logging.getLogger("ln2t_tools.utils.utils"), "disabled", True), \
             contextlib.redirect_stdout(output):
            self.assertEqual(0, launch_apptainer("apptainer run image.sif", [self.root], dry_run=True))
        popen.assert_not_called()
        cleanup.assert_not_called()
        self.assertIn("apptainer run image.sif", output.getvalue())

    def test_normal_launch_still_runs_and_returns_exit_code(self):
        process = Mock()
        process.wait.return_value = 7
        with patch("subprocess.Popen", return_value=process) as popen, \
             patch("ln2t_tools.utils.utils._stream_subprocess_output", return_value=[]):
            self.assertEqual(7, launch_apptainer("apptainer run image.sif"))
        popen.assert_called_once()

    def test_missing_image_is_not_built(self):
        with patch("subprocess.run") as run:
            image = ensure_image_exists(self.root, "fastsurfer", "2.4.2", dry_run=True)
        self.assertEqual(image, self.root / "deepmi.fastsurfer.cuda-v2.4.2.sif")
        run.assert_not_called()
        self.assertFalse(image.exists())

    def test_main_previews_subject_dataset_and_group_paths(self):
        cases = [
            ("freesurfer", ("--participant-label", "01"), "recon-all"),
            ("bids_validator", (), "apptainer exec"),
            ("mriqc", ("--group-level",), " group"),
        ]
        for tool, extra, expected in cases:
            with self.subTest(tool=tool):
                args = self.args(tool, "--dry-run", "--apptainer-dir", str(self.root / "images"), *extra)
                result, output, logs = self.run_main(args)
                self.assertIsNone(result)
                self.assertIn(expected, output)
                self.assertIn("not executed", output)
                self.assertNotIn("Successfully processed", logs)
                self.assertNotIn("BIDS validation passed", logs)

    def test_hpc_is_rejected_before_preparation(self):
        args = self.args("freesurfer", "--dry-run", "--hpc")
        with patch.object(runner, "InstanceManager") as manager, \
             patch.object(runner, "submit_hpc_job") as submit, \
             self.assertLogs("ln2t_tools", level="ERROR") as logs:
            self.assertEqual(2, runner.main(args))
        manager.assert_not_called()
        submit.assert_not_called()
        self.assertIn("--dry-run is not supported with --hpc", "\n".join(logs.output))

    def test_meld_dry_run_is_rejected_before_preparation(self):
        args = self.args("meld_graph", "--dry-run")
        with patch.object(runner, "InstanceManager") as manager, \
             self.assertLogs("ln2t_tools", level="ERROR") as logs:
            self.assertEqual(2, runner.main(args))
        manager.assert_not_called()
        self.assertIn("--dry-run is not supported with MELD Graph", "\n".join(logs.output))

    def test_preview_does_not_replace_preexisting_staging(self):
        for tool, env in (("fmriprep", "LN2T_FMRIPREP_WORKDIR"),
                          ("aslprep", "LN2T_ASLPREP_WORKDIR")):
            with self.subTest(tool=tool):
                stage = self.root / tool / "sub-01" / "fsdir_staging"
                stage.mkdir(parents=True)
                marker = stage / "keep"
                marker.touch()
                with patch.dict("os.environ", {env: str(self.root / tool)}), \
                     patch("shutil.copytree") as copy, patch("shutil.rmtree") as remove:
                    options = dict(fs_license=self.license, rawdata=self.raw,
                                   derivatives=self.root / "out", participant_label="01",
                                   apptainer_img="image.sif", fs_subject_dir=self.root / "fs")
                    command = build_apptainer_cmd(tool, **options, dry_run=True)
                copy.assert_not_called()
                remove.assert_not_called()
                self.assertTrue(marker.exists())
                self.assertIn(f"{stage}:/fsdir", command)
                with patch.dict("os.environ", {env: str(self.root / tool)}), \
                     patch("shutil.copytree"), patch("shutil.rmtree"):
                    self.assertEqual(command, build_apptainer_cmd(tool, **options))

if __name__ == "__main__":
    unittest.main()
