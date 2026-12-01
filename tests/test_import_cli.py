import sys
import unittest
from unittest.mock import patch

from ln2t_tools import ln2t_tools as runner
from ln2t_tools.cli.cli import parse_args


class ImportCliTests(unittest.TestCase):
    def parse(self, *args):
        with patch.object(sys, "argv", ["ln2t_tools", *args]):
            return parse_args()

    def test_import_command_accepts_import_options_without_pipeline_version(self):
        args = self.parse(
            "import",
            "--dataset",
            "study",
            "--datatype",
            "meg",
            "--pre-import",
            "--dry-run",
        )

        self.assertEqual(args.tool, "import")
        self.assertIsNone(args.version)
        self.assertEqual(args.datatype, "meg")
        self.assertTrue(args.pre_import)
        self.assertTrue(args.dry_run)

    def test_import_command_dispatches_to_import_handler(self):
        args = self.parse("import", "--dataset", "study")
        with patch.object(runner, "InstanceManager"), \
                patch.object(runner, "handle_import") as handle_import:
            runner.main(args)

        handle_import.assert_called_once_with(args)

    def test_tool_args_accept_values_starting_with_a_hyphen(self):
        args = self.parse(
            "freesurfer",
            "--dataset",
            "study",
            "--version",
            "7.4.1",
            "--tool-args",
            "-notal-check",
        )

        self.assertEqual(args.tool_args, "-notal-check")


if __name__ == "__main__":
    unittest.main()
