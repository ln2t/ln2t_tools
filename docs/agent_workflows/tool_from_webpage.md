# Agent Workflow: Add a Pipeline from a Webpage

This workflow is designed so you can provide a tool webpage URL and let a coding agent perform the full integration into ln2t_tools.

## Goal

Given a webpage (docs, Docker image page, GitHub repo, or paper implementation), the agent should:

1. infer CLI invocation and required inputs/outputs,
2. scaffold a new tool module,
3. integrate runtime wiring points in ln2t_tools,
4. add/update documentation,
5. run validation checks.

## Inputs You Provide

Provide these in one message to the coding agent:

1. Tool webpage URL
2. Desired command name (snake_case), for example mytool
3. Desired default version tag, for example v1.2.3
4. Whether tool is participant-level or dataset-wide
5. Whether tool needs FreeSurfer license
6. Whether tool should support HPC submission

If you do not provide all values, the agent must infer from the webpage and state assumptions.

## One-Shot Prompt Template

Use this with your coding agent:

---

Integrate a new pipeline into ln2t_tools from this webpage: <URL>

Requirements:
- Tool name: <tool_name>
- Default version: <version_tag>
- Scope: <participant-level|dataset-wide>
- Needs FreeSurfer license: <yes|no>
- HPC support: <yes|no>

Process:
1) Read README.md and docs/adding_new_tool.md.
2) Scaffold new module with bash scripts/scaffold_tool.sh <tool_name>.
3) Implement tool-specific logic in tool.py from the webpage.
4) Wire all required integration points:
   - ln2t_tools/utils/defaults.py
   - ln2t_tools/utils/utils.py (ensure_image_exists and build_apptainer_cmd)
   - ln2t_tools/ln2t_tools.py (default version mapping, supported tools gate, dispatch)
   - ln2t_tools/completion/ln2t_tools_completion.bash
5) Update documentation (README.md and docs/index.md if relevant).
6) Run lightweight verification:
   - ln2t_tools --help
   - ln2t_tools <tool_name> --help
7) Report assumptions, changed files, and follow-up tasks.

Constraints:
- Preserve existing coding style.
- Do not break existing tools.
- Keep changes minimal and explicit.

---

## Integration Contract (Must Be Updated)

A complete integration must touch all relevant points below:

1. Tool package:
- ln2t_tools/tools/<tool_name>/__init__.py
- ln2t_tools/tools/<tool_name>/tool.py

2. Default version:
- ln2t_tools/utils/defaults.py

3. Container image owner/tag mapping:
- ln2t_tools/utils/utils.py in ensure_image_exists()

4. Command builder branch:
- ln2t_tools/utils/utils.py in build_apptainer_cmd()

5. Main runtime flow:
- ln2t_tools/ln2t_tools.py
  - default version mapping
  - supported tools gate
  - processing dispatch branch
  - dataset-wide list if applicable

6. Completion (recommended):
- ln2t_tools/completion/ln2t_tools_completion.bash

7. Documentation:
- README.md available pipelines and usage examples
- docs/index.md link updates if adding deep docs

## Acceptance Checklist

The change is complete only if all checks pass:

1. Tool appears in ln2t_tools --help
2. Tool-specific help works
3. Container image resolution works (or recipe path documented)
4. Runtime reaches tool dispatch without unsupported-tool warnings
5. Existing pipelines still parse and run

## Notes

- Auto-discovery in tools/__init__.py and CLI parser is not sufficient alone.
- The main runtime still has explicit branches that must be updated.
- If the webpage is ambiguous, the agent should prefer conservative defaults and document assumptions.
