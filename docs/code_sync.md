# Dataset code synchronization

`ln2t-code-sync` snapshots `~/code/<dataset>-code`, generates a separate commit message
from each changed file’s complete patch using a local Ollama model, commits each file, and
pushes to the same branch on `gitlab.ulb.be`. It never scans raw data or derivatives.
It can also be invoked as `ln2t_tools code-sync`.

Dataset names need not follow the year/nickname convention: `ds000030`,
`2022-Naughty_Partridge-b79e-b04bded29e18`, and `study.v2_pilot-01` are accepted.
Pass the name without the folder’s final `-code` suffix. Names must begin with an
ASCII letter or digit, followed by letters, digits, dots, underscores or hyphens.
Path separators, whitespace and leading dots/hyphens are rejected. Watchdog uses
the same naming rules when discovering `<dataset>-code` folders.

Install/update `ln2t_tools` in the environment used by watchdog
(`/opt/ln2t/venv/ln2t_tools`). Start Ollama locally and download the chosen model
under the account running Ollama, for example `ollama pull qwen2.5-coder:7b`.
Configure Git author name/email and unattended SSH credentials for the worker
account. The repository must already have a commit, a named branch, and that
branch must exist on the remote. The default remote is `origin`.

```bash
ln2t-code-sync --dataset 2020-Big_Dog-e7765b3826bd --dry-run
ln2t-code-sync --dataset 2020-Big_Dog-e7765b3826bd
ln2t_tools code-sync --dataset 2020-Big_Dog-e7765b3826bd --dry-run
```

Dry run fetches remote metadata and calls Ollama to show the proposed messages,
but does not change HEAD or the real index, commit, or push. Temporary Git objects
and a report may be created. Each eligible changed file gets a separate commit,
including untracked files and deletions, respecting `.gitignore`. Renames are
represented as separate deletion and addition commits. All messages are validated
before any new commits are published; a message failure leaves HEAD and the real
index unchanged. All successful per-file commits are pushed together. Existing staged changes
require manual attention and are left untouched. Working edits made during
message generation remain uncommitted for a later run.

Options (`--help` lists all):

| Option | Default | Meaning |
| --- | --- | --- |
| `--code-dir` | `~/code` | Parent of dataset code directories |
| `--remote` | `origin` | Existing institutional Git remote |
| `--model` | `qwen2.5-coder:7b` | Model already downloaded in Ollama |
| `--ollama-url` | `http://127.0.0.1:11434` | HTTP loopback address only; redirects/proxies disabled |
| `--timeout` | `180` | Model request timeout in seconds |
| `--max-file-mb` | `10` | Skip files/blobs above this size in MiB |
| `--max-diff-bytes` | `48000` | Per-file complete patch size limit; never silently truncated |
| `--report-dir` | `~/.local/state/ln2t-code-sync` | Reports, outside code repositories |

The tool uses Ollama's nonstreaming [generate API](https://github.com/ollama/ollama/blob/main/docs/api.md)
with JSON output. The prompt treats file contents as untrusted data and requires
an evidence-based subject and optional body. Overlong subjects trigger up to two
automatic requests for a shorter subject with details in the body. If the third
response still has an overlong subject, the tool shortens the subject at a word
boundary (72 characters maximum) and preserves the complete model message in
the body. It does not discard those details. Other invalid responses stop the run;
there is no generic fallback message. Errors identify the file, model, endpoint,
validation reason (including the actual subject length or control-character code),
and up to 2000 characters of the message response, escaped for safe display.
Ollama token-context arrays are omitted from diagnostics. API responses up to
4 MiB are accepted to accommodate those arrays; the message itself remains
limited to 4000 characters.
These excerpts also appear in saved reports. Review model-generated messages when
choosing a model and input limits; generated descriptions can be imperfect.

Safety behavior:

- Oversized working files are skipped, with a warning listing their count, the
  size limit and example paths/sizes. Eligible changes still commit and push.
  Files are not deleted, moved, or added to `.gitignore`. Oversized untracked files
  remain untracked; oversized modifications to tracked files remain in the working
  tree while the snapshot retains the version from HEAD. Sizes are checked again
  after staging to catch Git filters or concurrent growth. Unchanged large blobs
  already on the remote do not prevent syncing other changes, and deletions of
  tracked large files can still be committed.
- Oversized blobs **already committed in outgoing history** still block the push:
  skipping a working file cannot remove it from an existing commit. Repair that
  history manually; the tool never rewrites commits or force-pushes automatically.
- Conflicts, unfinished merge/rebase/cherry-pick, detached/unborn HEAD, missing or
  noninstitutional remotes, unavailable remote branches, and remote divergence
  stop the operation. No automatic pull, merge, rebase, or force push occurs.
- Index and per-repository locks prevent overlapping snapshots. A temporary index
  and immutable tree keep the generated message tied to the committed patch.
  Commit creation uses Git plumbing (`commit-tree` and conditional `update-ref`),
  so local commit hooks and automatic commit signing are **not run**. Do not use
  this workflow where those are required. Git author/committer identity comes
  from the worker's Git configuration.
- Trash paths (`.Trash`, `.Trash-*`, `.Trashes`) at any depth and desktop metadata
  (`.DS_Store`, `Thumbs.db`, `desktop.ini`) are excluded automatically, even when
  already tracked. Existing tracked contents remain in history; this does not
  delete files or rewrite history. Oversized blobs already in
  outgoing history still block the push.
- `ln2t_watchdog/logs/` and `.ln2t_watchdog/logs/` changes are excluded, even if
  tracked, to avoid committing the job's own logs. Other logs should be ignored
  explicitly in `.gitignore`. Exclusions are summarized by count with up to three
  example paths, keeping reports short. Submodules/embedded repositories require manual review.
- Failed pushes leave the created commits intact and report their hashes. The next
  successful run retries unpushed history, even with no new file changes. Pushes
  name the exact validated commit and use ordinary fast-forward protection.

Every invocation prints and saves a short report with file changes, messages,
commit hashes, push status, and warnings. Successful runs, including those with
skipped oversized files or no eligible changes, and dry runs return 0. Failures
return 1, including blocked pushes due to oversized outgoing history. Reports do not contain the full patch. No scheduled job is
enabled by installing this command alone.

For nightly runs, place this YAML in the dataset's `ln2t_watchdog/` or
`.ln2t_watchdog/` directory:

```yaml
ln2t_tools:
  code-sync:
    options: '--model qwen2.5-coder:7b --max-file-mb 10'
```

Watchdog launches `ln2t-code-sync` from its normal tools environment and passes
the discovered code directory, including for a custom watchdog `--code-dir`.
Use `ln2t-watchdog run --dry-run` to preview scheduling. Only datasets explicitly
configured with `code-sync` are synchronized. Other pipelines launch independently;
this snapshot is not guaranteed to occur after those pipelines finish writing code.
