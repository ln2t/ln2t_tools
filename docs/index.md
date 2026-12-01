# Advanced Documentation

This directory contains detailed documentation for `ln2t_tools` developers and advanced users.

## Quick Navigation

| Document | Purpose | Audience | Time |
|----------|---------|----------|------|
| [Data Import Guide](data_import.md) | BIDS conversion for all data types | Lab administrators, data managers | 30-45 min |
| [Adding a New Tool](adding_new_tool.md) | Extend `ln2t_tools` with new pipelines | Tool developers, contributors | 45-60 min |
| [Tool from Webpage Workflow](agent_workflows/tool_from_webpage.md) | Agent-first pipeline integration from URL | Developers using coding agents | 15-25 min |
| [Agent Prompt Template](agent_workflows/agent_prompt_add_tool.md) | Reusable prompt for agent implementation | Developers using coding agents | 5-10 min |
| [Instance Management](instance_management.md) | Control parallel processing limits | Administrators | 5-10 min |
| [MELD Graph Setup](meld_graph.md) | Advanced FCD lesion detection workflow | Researchers using MELD | 20-30 min |

## Documentation by Topic

### Data Management

#### [Data Import Guide](data_import.md)
Comprehensive guide to converting raw neuroimaging data to BIDS format. Covers:
- **DICOM**: Conversion with dcm2bids and optional defacing
- **MRS**: Magnetic Resonance Spectroscopy conversion with spec2nii
- **Physiological Data**: GE monitor data processing with phys2bids
- **MEG**: Complete MEG workflow including MaxFilter derivatives, calibration files, and head shape extraction
- Configuration file setup for each datatype
- Directory structure and naming conventions
- Participants mapping and session handling

**Use when**: Setting up data import pipelines for your lab

### Tool Development

#### [Adding a New Tool](adding_new_tool.md)
Step-by-step guide to developing and integrating new neuroimaging tools into `ln2t_tools`. Covers:
- Tool architecture and BaseTool interface
- CLI argument handling and validation
- Container image registration and configuration
- Creating custom Apptainer container recipes
- Best practices and advanced features
- HPC script generation and custom processing workflows

**Use when**: You want to add a new pipeline to `ln2t_tools`

#### [Tool from Webpage Workflow](agent_workflows/tool_from_webpage.md)
Structured process to delegate complete tool integration to a coding agent from a single webpage URL. Covers:
- Required user inputs and assumptions handling
- Copy/paste one-shot prompt structure
- Mandatory integration contract for this codebase
- Acceptance checklist to avoid partial integrations

**Use when**: You want the agent to implement end-to-end with minimal manual work

#### [Agent Prompt Template](agent_workflows/agent_prompt_add_tool.md)
Reusable prompt text for coding agents. Includes:
- Required integration targets
- Validation commands
- Output expectations for change reports

**Use when**: You need a standardized prompt that consistently produces complete integrations

### Administration

#### [Instance Management](instance_management.md)
Understanding and controlling parallel job limits. Learn about:
- Default limits and configuration
- Lock file system and metadata
- Automatic cleanup mechanisms
- Troubleshooting resource issues

**Use when**: Managing multiple concurrent processing jobs or debugging resource conflicts

#### [MELD Graph Setup](meld_graph.md)
Advanced configuration for MELD Graph lesion detection. Covers:
- Three-step workflow: Download weights → Harmonization → Prediction
- Scanner-specific harmonization
- FreeSurfer integration and precomputed outputs
- Feature extraction and reuse
- Demographics configuration
- Complete example workflows

**Use when**: Running MELD Graph for focal cortical dysplasia detection

## Getting Help

- **Main README**: Start with [../README.md](../README.md) for general usage
- **Specific tools**: Run `ln2t_tools <tool> --help` for tool-specific options
- **MRIQC levels**: Use `ln2t_tools mriqc --help` for `--participant-level` and `--group-level`
- **Issues**: Check the project repository for known issues and support
