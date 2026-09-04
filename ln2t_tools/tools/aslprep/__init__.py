"""ASLPrep arterial spin labeling preprocessing tool."""

from .tool import ASLPrepTool

# Required: export TOOL_CLASS for auto-discovery
TOOL_CLASS = ASLPrepTool

__all__ = ['ASLPrepTool', 'TOOL_CLASS']
