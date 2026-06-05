#!/usr/bin/env bash
set -euo pipefail

# Scaffold a new ln2t_tools pipeline/tool module.
# Usage:
#   bash scripts/scaffold_tool.sh mytool
#   bash scripts/scaffold_tool.sh mytool MyCustomTool

if [[ $# -lt 1 || $# -gt 2 ]]; then
  echo "Usage: bash scripts/scaffold_tool.sh <tool_name> [ClassName]"
  exit 1
fi

TOOL_NAME="$1"
CLASS_NAME="${2:-}"

if [[ ! "$TOOL_NAME" =~ ^[a-z][a-z0-9_]*$ ]]; then
  echo "Error: tool_name must match regex ^[a-z][a-z0-9_]*$"
  exit 1
fi

if [[ -z "$CLASS_NAME" ]]; then
  # Convert snake_case to CamelCase + Tool suffix.
  CLASS_NAME="$(echo "$TOOL_NAME" | awk -F'_' '{for (i=1; i<=NF; i++) $i=toupper(substr($i,1,1)) substr($i,2)}1' OFS='')Tool"
fi

TOOL_DIR="ln2t_tools/tools/${TOOL_NAME}"
INIT_FILE="${TOOL_DIR}/__init__.py"
TOOL_FILE="${TOOL_DIR}/tool.py"
RECIPE_FILE="apptainer_recipes/${TOOL_NAME}.def"

if [[ -e "$TOOL_DIR" ]]; then
  echo "Error: ${TOOL_DIR} already exists"
  exit 1
fi

mkdir -p "$TOOL_DIR"

cat > "$INIT_FILE" <<EOF
"""${TOOL_NAME} tool module."""

from .tool import ${CLASS_NAME}

TOOL_CLASS = ${CLASS_NAME}

__all__ = ["${CLASS_NAME}", "TOOL_CLASS"]
EOF

cat > "$TOOL_FILE" <<EOF
"""${TOOL_NAME} tool implementation."""

import argparse
import logging
from pathlib import Path
from typing import List, Optional

from bids import BIDSLayout

from ln2t_tools.tools.base import BaseTool
from ln2t_tools.utils.defaults import DEFAULT_${TOOL_NAME^^}_VERSION

logger = logging.getLogger(__name__)


class ${CLASS_NAME}(BaseTool):
    """${TOOL_NAME} processing tool."""

    name = "${TOOL_NAME}"
    help_text = "${TOOL_NAME} pipeline"
    description = """${TOOL_NAME} pipeline."""
    default_version = DEFAULT_${TOOL_NAME^^}_VERSION
    requires_gpu = False

    @classmethod
    def add_arguments(cls, parser: argparse.ArgumentParser) -> None:
        # Add optional tool-specific CLI options here.
        pass

    @classmethod
    def validate_args(cls, args: argparse.Namespace) -> bool:
        return True

    @classmethod
    def check_requirements(
        cls,
        layout: BIDSLayout,
        participant_label: str,
        args: argparse.Namespace
    ) -> bool:
        # Replace with modality-specific requirements.
        t1w = layout.get(
            subject=participant_label,
            scope="raw",
            suffix="T1w",
            extension=[".nii", ".nii.gz"],
            return_type="filename"
        )
        if not t1w:
            logger.warning(f"No T1w found for participant {participant_label}")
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
        version = args.version or cls.default_version
        output_label = args.output_label or f"${TOOL_NAME}_{version}"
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
        participant_label: str,
        args: argparse.Namespace,
        dataset_rawdata: Path,
        dataset_derivatives: Path,
        apptainer_img: str,
        **kwargs
    ) -> List[str]:
        from ln2t_tools.utils.utils import build_apptainer_cmd

        cmd = build_apptainer_cmd(
            tool="${TOOL_NAME}",
            rawdata=str(dataset_rawdata),
            participant_label=participant_label,
            output_label=args.output_label,
            derivatives=str(dataset_derivatives),
            apptainer_img=apptainer_img,
            fs_license=str(args.fs_license),
            tool_args=getattr(args, "tool_args", "") or ""
        )

        return [cmd] if isinstance(cmd, str) else cmd
EOF

cat > "$RECIPE_FILE" <<EOF
Bootstrap: docker
From: myorg/${TOOL_NAME}:v0.1.0

%labels
    Author LN2T
    Version v0.1.0
    Description ${TOOL_NAME} tool recipe template

%post
    echo "Customize this recipe for ${TOOL_NAME}"

%runscript
    exec \"\$@\"
EOF

cat <<EOF
Scaffold created:
  - ${INIT_FILE}
  - ${TOOL_FILE}
  - ${RECIPE_FILE}

Next required edits:
  1) Add DEFAULT_${TOOL_NAME^^}_VERSION to ln2t_tools/utils/defaults.py
  2) Add ${TOOL_NAME} owner mapping in ensure_image_exists() in ln2t_tools/utils/utils.py
  3) Add ${TOOL_NAME} branch in build_apptainer_cmd() in ln2t_tools/utils/utils.py
  4) Add default-version mapping in ln2t_tools/ln2t_tools.py
  5) Add supported-tools gate entry in ln2t_tools/ln2t_tools.py
  6) Add dispatch branch in participant processing loop in ln2t_tools/ln2t_tools.py
  7) Add completion entry in ln2t_tools/completion/ln2t_tools_completion.bash
EOF
