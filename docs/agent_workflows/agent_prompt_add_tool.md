Plan the implementation of a new ln2t_tools pipeline. During planification, ask the user all information you need to perform a full implementation as described below.

Make sure to ask the use:
- What is the desired name for the tool; use this as <tool_name> below
- The URL pointing to the documentation of the tool, if existing
- The default version <version> to use
- Processing scope: <participant-level> or <dataset-wide> (check also what's available in the documentation, maybe this is not ambiguous)
- Requires FreeSurfer license: <yes|no> (check this documentation to guide user in choice)
- Requires GPU: <yes|no> (check this documentation to guide user in choice)

Make sure also to read the documentation in full to check for specific requirements that might need user input before implementation.

Project context:
- Read README.md and docs/adding_new_tool.md before coding.
- Follow the architecture of existing tools in ln2t_tools/tools.

New pipeline specification:
- CLI name (snake_case): <tool_name>
- Default version tag: <version>

Implementation requirements:
1. First run the scaffold command before any code edits:
   - bash scripts/scaffold_tool.sh <tool_name>
   - Optional custom class name: bash scripts/scaffold_tool.sh <tool_name> <ClassName>
   - If scaffolding fails, stop and report the error before continuing.
2. Implement functional tool logic in ln2t_tools/tools/<tool_name>/tool.py.
3. Integrate across runtime:
   - ln2t_tools/utils/defaults.py
   - ln2t_tools/utils/utils.py
   - ln2t_tools/ln2t_tools.py
   - ln2t_tools/completion/ln2t_tools_completion.bash
4. Update docs in README.md and docs/index.md if needed.

Validation requirements:
- Confirm scaffold artifacts exist:
   - ln2t_tools/tools/<tool_name>/__init__.py
   - ln2t_tools/tools/<tool_name>/tool.py
   - apptainer_recipes/<tool_name>.def
- Run ln2t_tools --help
- Run ln2t_tools <tool_name> --help
- Explain any assumptions from webpage ambiguity

Output format:
- Summary of what was implemented
- File-by-file changes
- Any remaining manual tasks

Constraints:
- Keep changes minimal and consistent with existing style.
- Do not refactor unrelated code.

Additional information:

For a complete integration, make sure to touch all required wiring points:

- `ln2t_tools/tools/<tool_name>/__init__.py`
- `ln2t_tools/tools/<tool_name>/tool.py`
- `ln2t_tools/utils/defaults.py`
- `ln2t_tools/utils/utils.py`
- `ln2t_tools/ln2t_tools.py`
- `ln2t_tools/completion/ln2t_tools_completion.bash` (recommended)
- `README.md` and optionally `docs/index.md`

This is needed because `ln2t_tools` uses auto-discovery for CLI registration, but runtime execution still includes explicit tool handling. So adding a new folder under `ln2t_tools/tools/` is necessary but not sufficient; the integration points above must be updated.

Before launching implementation, make sure you have all information you need. In case of doubt, do not hesitate to ask user input. Pay particular attention to preserve the modular structure of the code to make sure other tools are not broken.