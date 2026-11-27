import csv
import ssl
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ln2t_tools.cli.cli import parse_args
from ln2t_tools.ln2t_tools import run_meld_graph_workflow
from ln2t_tools.utils.meld_graph import (
    build_meld_graph_command,
    ensure_harmonization_code_available,
    find_harmonization_parameter_file,
    get_registered_harmonization,
    harmonizations_table_path,
    make_harmonization_code,
    register_harmonization,
    reserve_harmonization,
    update_harmonization_status,
    validate_freesurfer_outputs,
    validate_meld_freesurfer_version,
    validate_meld_graph_version,
)
from ln2t_tools.utils.utils import get_missing_participants, prepare_meld_input_symlinks
from ln2t_tools.utils.demographics import create_meld_demographics_from_participants


class FakeLayout:
    def __init__(self, t1_files, flair_files=()):
        self.files = {"T1w": t1_files, "FLAIR": flair_files}

    def get(self, *, suffix, **kwargs):
        return self.files[suffix]


class MELDGraphTests(unittest.TestCase):
    def test_explicit_compatible_versions(self):
        validate_meld_graph_version("v2.2.4")
        self.assertEqual(validate_meld_freesurfer_version("7.2.0"), "7.2.0")
        with self.assertRaisesRegex(ValueError, "v2.2.4 or newer"):
            validate_meld_graph_version("v2.2.3")
        with self.assertRaisesRegex(ValueError, "7.2.0 or earlier"):
            validate_meld_freesurfer_version("7.3.2")
        with self.assertRaisesRegex(ValueError, "--fs-version"):
            validate_meld_freesurfer_version(None)

    def test_harmonization_code_is_deterministic_and_tracks_modalities(self):
        first = make_harmonization_code(
            ["02", "01"], "scanner-a", "v2.2.4", "7.2.0", False
        )
        self.assertEqual(
            first,
            make_harmonization_code(
                ["01", "02"], "scanner-a", "v2.2.4", "7.2.0", False
            ),
        )
        self.assertNotEqual(
            first,
            make_harmonization_code(
                ["01", "02"], "scanner-a", "v2.2.4", "7.2.0", True
            ),
        )
        self.assertRegex(first, r"^H[0-9a-f]{10}$")

    def test_harmonization_ledger_round_trip_and_code_protection(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            table = harmonizations_table_path(root)
            parameters = root / "MELD_H123_combat_parameters.hdf5"
            parameters.touch()
            register_harmonization(
                table,
                ["01", "02"],
                "H123",
                "scanner-a",
                "v2.2.4",
                "7.2.0",
                False,
                parameters,
            )
            rows = get_registered_harmonization(
                table, "H123", "v2.2.4", "7.2.0", False
            )
            self.assertEqual({row["participant_id"] for row in rows}, {"sub-01", "sub-02"})
            self.assertEqual(
                find_harmonization_parameter_file(root / "data", "H123").name,
                "MELD_H123_combat_parameters.hdf5",
            )
            with self.assertRaisesRegex(ValueError, "already registered"):
                ensure_harmonization_code_available(table, "H123")
            with self.assertRaisesRegex(ValueError, "different include flair"):
                get_registered_harmonization(table, "H123", "v2.2.4", "7.2.0", True)

            with table.open(newline="", encoding="utf-8") as stream:
                self.assertEqual(len(list(csv.DictReader(stream, delimiter="\t"))), 2)

    def test_running_harmonization_is_reserved_and_marked_complete(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            table = harmonizations_table_path(root)
            parameters = root / "MELD_H123_combat_parameters.hdf5"
            reserve_harmonization(
                table, ["01"], "H123", "scanner-a", "v2.2.4", "7.2.0", False, parameters
            )
            with self.assertRaisesRegex(ValueError, "already present"):
                reserve_harmonization(
                    table, ["01"], "H123", "scanner-a", "v2.2.4", "7.2.0", False, parameters
                )
            with self.assertRaisesRegex(ValueError, "not marked complete"):
                get_registered_harmonization(table, "H123", "v2.2.4", "7.2.0", False)
            parameters.touch()
            update_harmonization_status(table, "H123", "complete", parameters)
            self.assertEqual(
                get_registered_harmonization(table, "H123", "v2.2.4", "7.2.0", False)[0]["status"],
                "complete",
            )

    def test_freesurfer_outputs_are_required(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            derivatives = Path(temp_dir)
            with self.assertRaisesRegex(FileNotFoundError, "Run `ln2t_tools freesurfer"):
                validate_freesurfer_outputs(derivatives, ["01"], "7.2.0")
            subject = derivatives / "freesurfer_7.2.0" / "sub-01"
            for name in ("lh.white", "rh.white", "lh.pial", "rh.pial"):
                output = subject / "surf" / name
                output.parent.mkdir(parents=True, exist_ok=True)
                output.touch()
            self.assertEqual(
                validate_freesurfer_outputs(derivatives, ["01"], "7.2.0"),
                derivatives / "freesurfer_7.2.0",
            )

    def test_list_missing_uses_meld_prediction_report_directory(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            rawdata = root / "rawdata" / "dataset-rawdata"
            derivatives = root / "derivatives"
            (rawdata / "sub-01").mkdir(parents=True)
            (rawdata / "sub-02").mkdir()
            (
                derivatives
                / "dataset-derivatives"
                / "meld_graph_v2.2.4"
                / "data"
                / "output"
                / "predictions_reports"
                / "sub-01"
            ).mkdir(parents=True)
            self.assertEqual(
                get_missing_participants(
                    "dataset",
                    "meld_graph",
                    rawdata_dir=root / "rawdata",
                    derivatives_dir=derivatives,
                    tool_version="v2.2.4",
                ),
                ["02"],
            )

    def test_meld_inputs_are_t1_only_by_default_and_flair_is_explicit(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            t1 = root / "sub-01_T1w.nii.gz"
            flair = root / "sub-01_FLAIR.nii.gz"
            t1.touch()
            flair.touch()
            inputs = root / "inputs"
            self.assertTrue(prepare_meld_input_symlinks(inputs, FakeLayout([str(t1)], [str(flair)]), "01"))
            self.assertTrue((inputs / "sub-01" / "T1" / "T1.nii.gz").is_symlink())
            self.assertFalse((inputs / "sub-01" / "FLAIR" / "FLAIR.nii.gz").exists())
            self.assertTrue(
                prepare_meld_input_symlinks(
                    inputs, FakeLayout([str(t1)], [str(flair)]), "01", include_flair=True
                )
            )
            flair_link = inputs / "sub-01" / "FLAIR" / "FLAIR.nii.gz"
            self.assertTrue(flair_link.is_symlink())
            self.assertTrue(
                prepare_meld_input_symlinks(inputs, FakeLayout([str(t1)], [str(flair)]), "01")
            )
            self.assertFalse(flair_link.exists())
            self.assertFalse(
                prepare_meld_input_symlinks(
                    inputs, FakeLayout([str(t1), str(root / "other_T1w.nii.gz")]), "01"
                )
            )

    def test_container_command_binds_both_licenses_and_fs_read_only(self):
        command = build_meld_graph_command(
            mode="predict",
            apptainer_image="/images/meld graph.sif",
            meld_data_dir=Path("/derivatives/meld/data"),
            fs_license=Path("/licenses/fs license.txt"),
            meld_license=Path("/code/meld/license.txt"),
            use_gpu=True,
            participant_labels=["01"],
            fs_output_dir=Path("/derivatives/freesurfer_7.2.0"),
            harmonization_code="Habc123",
        )
        self.assertIn("--nv", command)
        self.assertIn("/licenses/fs license.txt:/license.txt:ro", command)
        self.assertIn("/code/meld/license.txt:/meld_license.txt:ro", command)
        self.assertIn(
            f"{Path(ssl.get_default_verify_paths().cafile).resolve()}"
            ":/run/host-ca-certificates.pem:ro",
            command,
        )
        self.assertIn("SSL_CERT_FILE=/run/host-ca-certificates.pem", command)
        self.assertIn("/derivatives/freesurfer_7.2.0:/data/output/fs_outputs:ro", command)
        self.assertIn("-harmo_code Habc123", command)

    def test_asset_download_uses_verified_official_bundle_without_overwriting_inputs(self):
        command = build_meld_graph_command(
            mode="download",
            apptainer_image="/images/meld_graph.sif",
            meld_data_dir=Path("/derivatives/meld/data"),
            fs_license=Path("/licenses/fs.txt"),
            meld_license=Path("/licenses/meld.txt"),
            use_gpu=False,
        )
        self.assertIn("releases/download/meld_graph_data/meld_graph_data.zip", command)
        self.assertIn("f739a9c9b9efbda22dec150a9099929bebb6975177d5dc1771cdb620eb3af466", command)
        self.assertIn('startswith(("meld_params/", "models/"))', command)
        self.assertIn('models_dir = data_dir / "models"', command)
        self.assertNotIn('data_dir / "input"', command)

    def test_cli_registers_workflow_options_and_requires_version(self):
        argv = [
            "ln2t_tools",
            "meld_graph",
            "--dataset",
            "example",
            "--version",
            "v2.2.4",
            "--harmonize",
            "--scanner-label",
            "scanner-a",
            "--include-flair",
            "--meld-graph-license",
            "/tmp/meld.license",
            "--participant-label",
            "01",
        ]
        with patch("sys.argv", argv):
            args = parse_args()
        self.assertTrue(args.harmonize)
        self.assertTrue(args.include_flair)
        self.assertEqual(args.version, "v2.2.4")
        self.assertEqual(args.scanner_label, "scanner-a")
        with patch("sys.argv", argv[:4] + argv[6:]):
            with self.assertRaises(SystemExit):
                parse_args()

    def test_hpc_mode_stops_with_wip_result(self):
        args = SimpleNamespace(hpc=True)
        self.assertFalse(run_meld_graph_workflow(None, args, None, None, None))

    def test_demographics_require_valid_group_and_age_variance(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            participants = Path(temp_dir) / "participants.tsv"
            output = Path(temp_dir) / "demographics.csv"
            participants.write_text(
                "participant_id\tage\tsex\tgroup\n"
                "sub-01\t20\tM\tpatient\n"
                "sub-02\t30\tF\tcontrol\n",
                encoding="utf-8",
            )
            result = create_meld_demographics_from_participants(
                participants, ["01", "02"], "H123", output
            )
            self.assertEqual(result, output)
            self.assertIn("Age at preoperative", output.read_text(encoding="utf-8"))

            participants.write_text(
                "participant_id\tage\tsex\tgroup\n"
                "sub-01\t20\tM\tpatient\n"
                "sub-02\t20\tF\tcontrol\n",
                encoding="utf-8",
            )
            self.assertIsNone(
                create_meld_demographics_from_participants(
                    participants, ["01", "02"], "H456", output
                )
            )
