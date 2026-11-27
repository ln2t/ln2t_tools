import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from ln2t_tools import code_sync as sync
from ln2t_tools import ln2t_tools as cli


class Model:
    response_text = json.dumps({"message": "Update analysis threshold"})
    prompt = None
    prompts = []
    responses = []

    def open(self, request, timeout):
        Model.prompt = json.loads(request.data)
        Model.prompts.append(Model.prompt)
        response = Model.responses.pop(0) if Model.responses else Model.response_text
        return io.BytesIO(json.dumps({"done": True, "response": response}).encode())


class SyncTests(unittest.TestCase):
    def test_ln2t_tools_code_sync_forwards_arguments_and_status(self):
        arguments = ['--dataset', '2026-Happy_Dog-abc123', '--dry-run']
        with patch.object(sys, 'argv', ['ln2t_tools', 'code-sync', *arguments]), \
                patch.object(sync, 'main', return_value=1) as code_sync_main:
            self.assertEqual(cli.main(), 1)
        code_sync_main.assert_called_once_with(arguments, prog='ln2t-code-sync')

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.dataset = '2026-Happy_Dog-abc123'
        self.repo = self.root / (self.dataset + '-code')
        self.repo.mkdir()
        self.remote = self.root / 'remote.git'
        self.git('init', '-b', 'main')
        self.git('config', 'user.name', 'Test')
        self.git('config', 'user.email', 'test@example.org')
        (self.repo / 'analysis.py').write_text('threshold = 1\n')
        self.git('add', '.')
        self.git('commit', '-m', 'Initial')
        subprocess.run(['git', 'init', '--bare', str(self.remote)], capture_output=True, check=True)
        self.git('push', str(self.remote), 'main')
        self.git('remote', 'add', 'origin', 'git@gitlab.ulb.be:ln2t/test.git')
        Model.response_text = json.dumps({'message': 'Update analysis threshold'})
        Model.prompts = []
        Model.responses = []
        self.real_git = sync.git

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args):
        return subprocess.run(['git', '-C', str(self.repo), *args], capture_output=True, check=True).stdout

    def local_git(self, repo, *args, **kwargs):
        args = tuple(str(self.remote) if x == 'git@gitlab.ulb.be:ln2t/test.git' else x for x in args)
        return self.real_git(repo, *args, **kwargs)

    def run_sync(self, *extra, git_fn=None):
        out = io.StringIO()
        with patch.object(sync, 'git', side_effect=git_fn or self.local_git), patch.object(sync, 'build_opener', return_value=Model()), contextlib.redirect_stdout(out):
            status = sync.main(['--dataset', self.dataset, '--code-dir', str(self.root),
                                '--report-dir', str(self.root / 'reports'), '--ollama-url',
                                'http://127.0.0.1:11434', *extra])
        self.assertTrue(list((self.root / 'reports').glob('*.txt')))
        return status, out.getvalue()

    def change(self):
        (self.repo / 'analysis.py').write_text('threshold = 2\n')

    def test_snapshot_push_and_log_exclusion(self):
        self.change()
        (self.repo / 'new.py').write_text('print(42)\n')
        logs = self.repo / 'ln2t_watchdog/logs'
        logs.mkdir(parents=True)
        (logs / 'run.log').write_text('do not commit\n')
        status, output = self.run_sync()
        self.assertEqual(status, 0, output)
        self.assertIn('Push succeeded', output)
        self.assertIn('+threshold = 2', Model.prompts[0]['prompt'])
        self.assertIn('+print(42)', Model.prompt['prompt'])
        self.assertEqual(self.git('log', '-1', '--format=%s').strip(), b'Update analysis threshold')
        self.assertNotIn(b'logs/', self.git('ls-tree', '-r', '--name-only', 'HEAD'))
        self.assertEqual(self.git('diff'), b'')
        self.assertEqual(self.git('diff', '--cached'), b'')

    def test_one_commit_and_message_per_file(self):
        self.change()
        (self.repo / 'config.yaml').write_text('threshold: 2\n')
        Model.responses = [json.dumps({'message': 'Adjust script threshold'}),
                           json.dumps({'message': 'Add threshold configuration'})]
        status, output = self.run_sync()
        self.assertEqual(status, 0, output)
        commits = self.git('rev-list', '--reverse', 'HEAD~2..HEAD').decode().splitlines()
        self.assertEqual(len(commits), 2)
        self.assertEqual(self.git('diff-tree', '--no-commit-id', '--name-only', '-r', commits[0]).strip(), b'analysis.py')
        self.assertEqual(self.git('diff-tree', '--no-commit-id', '--name-only', '-r', commits[1]).strip(), b'config.yaml')
        self.assertEqual(self.git('show', '-s', '--format=%s', commits[0]).strip(), b'Adjust script threshold')
        self.assertEqual(self.git('show', '-s', '--format=%s', commits[1]).strip(), b'Add threshold configuration')
        self.assertNotIn('config.yaml', Model.prompts[0]['prompt'])
        self.assertNotIn('analysis.py', Model.prompts[1]['prompt'])

    def test_trash_metadata_excluded_at_any_depth(self):
        for name in ['.Trash-1019/files/huge.bin', 'nested/.Trash-1020/info/item.trashinfo',
                     '.Trash/item', '.Trashes/item', 'nested/.DS_Store', 'Thumbs.db', 'desktop.ini']:
            file = self.repo / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(b'x' * 2000)
        self.change()
        status, output = self.run_sync('--max-file-mb', '0.001')
        self.assertEqual(status, 0, output)
        self.assertIn('Excluded 7 files (trash/desktop metadata)', output)
        self.assertEqual(self.git('ls-tree', '-r', '--name-only', 'HEAD').strip(), b'analysis.py')
        self.assertTrue((self.repo / '.Trash-1019/files/huge.bin').exists())

    def test_tracked_trash_changes_are_left_untouched(self):
        trash = self.repo / '.Trash-1019/item'
        trash.parent.mkdir()
        trash.write_text('old')
        self.git('add', '.')
        self.git('commit', '-m', 'Previously tracked trash')
        self.git('push', str(self.remote), 'main')
        trash.write_text('new')
        self.change()
        status, output = self.run_sync()
        self.assertEqual(status, 0, output)
        self.assertEqual(self.git('show', 'HEAD:.Trash-1019/item'), b'old')
        self.assertEqual(trash.read_text(), 'new')

    def test_late_model_failure_publishes_no_commits(self):
        self.change()
        (self.repo / 'config.yaml').write_text('threshold: 2\n')
        head = self.git('rev-parse', 'HEAD')
        Model.responses = [json.dumps({'message': 'Adjust threshold'}), 'invalid json']
        status, output = self.run_sync()
        self.assertEqual(status, 1)
        self.assertIn("Message generation failed for 'config.yaml'", output)
        self.assertIn('Expecting value', output)
        self.assertIn('Ollama message response', output)
        self.assertIn("Model 'qwen2.5-coder:7b'", output)
        self.assertEqual(self.git('rev-parse', 'HEAD'), head)
        self.assertEqual(self.git('diff', '--cached'), b'')

    def test_long_subject_is_retried(self):
        self.change()
        Model.responses = [json.dumps({'message': 'Add new processing log for subject 007, import data, run FreeSurfer, fMRIPrep, trialix, and statcraft analyses'}),
                           json.dumps({'message': 'Document processing for subject 007\n\nRecord import and analysis steps.'})]
        status, output = self.run_sync()
        self.assertEqual(status, 0, output)
        self.assertEqual(len(Model.prompts), 2)
        self.assertIn('previous subject was too long', Model.prompts[1]['prompt'])
        self.assertIn('+threshold = 2', Model.prompts[1]['prompt'])
        self.assertEqual(self.git('log', '-1', '--format=%s').strip(), b'Document processing for subject 007')

    def test_persistent_long_subject_preserves_details_in_body(self):
        self.change()
        original = 'Document processing steps for subject 007 including FreeSurfer fMRIPrep trialix and statcraft analyses'
        Model.response_text = json.dumps({'message': original + '\n\nOriginal body.'})
        status, output = self.run_sync()
        self.assertEqual(status, 0, output)
        self.assertEqual(len(Model.prompts), 3)
        message = self.git('log', '-1', '--format=%B').decode()
        self.assertLessEqual(len(message.splitlines()[0]), 72)
        self.assertIn(original, message.split('\n\n', 1)[1])
        self.assertIn('Original body.', message)

    def test_response_context_is_omitted_from_diagnostics(self):
        self.change()
        class NoisyModel:
            def open(self, request, timeout):
                return io.BytesIO(json.dumps({'done': True, 'response': 'bad message JSON',
                                              'context': ['TOKEN_DUMP'] * 20000}).encode())
        with patch.object(Model, 'open', NoisyModel.open):
            status, output = self.run_sync()
        self.assertEqual(status, 1)
        self.assertIn('bad message JSON', output)
        self.assertNotIn('TOKEN_DUMP', output)

    def test_control_character_diagnostics(self):
        self.change()
        Model.response_text = json.dumps({'message': 'Adjust threshold\x01'})
        status, output = self.run_sync()
        self.assertEqual(status, 1)
        self.assertIn('U+0001', output)

    def test_patch_limit_is_per_file(self):
        self.change()
        (self.repo / 'new.py').write_text('print(42)\n')
        self.git('add', '.')
        total = len(self.git('diff', '--cached', '--binary'))
        self.git('reset')
        status, output = self.run_sync('--max-diff-bytes', str(total - 1))
        self.assertEqual(status, 0, output)
        self.assertEqual(len(Model.prompts), 2)

    def test_general_dataset_names_commit_and_push(self):
        for name in ['2022-Naughty_Partridge-b79e-b04bded29e18', 'ds000030', 'study.v2_pilot-01']:
            with self.subTest(dataset=name):
                new_repo = self.root / (name + '-code')
                self.repo.rename(new_repo)
                self.repo = new_repo
                self.dataset = name
                (self.repo / 'analysis.py').write_text(f'dataset = {name!r}\n')
                status, output = self.run_sync()
                self.assertEqual(status, 0, output)
                self.assertIn('Push succeeded', output)

    def test_unsafe_dataset_names_rejected_before_sync(self):
        for name in ['', '.', '..', '../other', 'a/b', 'a\\b', '/tmp/repo',
                     '-option', '.hidden', 'two words', 'dataset\n']:
            with self.subTest(dataset=name), patch.object(sync, 'sync') as run, \
                    contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as error:
                    sync.main(['--dataset=' + name])
                self.assertEqual(error.exception.code, 2)
                run.assert_not_called()

    @unittest.skipIf(os.geteuid() == 0, 'Requires an inaccessible directory for this user')
    def test_symlink_into_private_home_is_not_followed(self):
        private = self.root / 'private-home'
        private.mkdir()
        target = private / 'dataset-code'
        target.mkdir()
        link = self.repo / 'dataset-code'
        link.symlink_to(target, target_is_directory=True)
        private.chmod(0)
        self.change()
        try:
            status, output = self.run_sync()
        finally:
            private.chmod(0o700)
        self.assertEqual(status, 0, output)
        self.assertIn('Push succeeded', output)
        self.assertTrue(link.is_symlink())
        self.assertEqual(self.git('show', 'HEAD:dataset-code').decode(), str(target))
        self.assertIn(b'120000 blob', self.git('ls-tree', 'HEAD', 'dataset-code'))

    def test_dangling_symlink_and_deleted_file_remain_supported(self):
        target = self.root / 'missing'
        (self.repo / 'broken-link').symlink_to(target)
        (self.repo / 'analysis.py').unlink()
        status, output = self.run_sync()
        self.assertEqual(status, 0, output)
        self.assertEqual(self.git('show', 'HEAD:broken-link').decode(), str(target))
        self.assertNotIn(b'analysis.py', self.git('ls-tree', '-r', '--name-only', 'HEAD'))

    def test_large_untracked_skipped_while_small_changes_push(self):
        self.change()
        large = self.repo / 'scan.nii'
        large.write_bytes(b'x' * 2000)
        status, output = self.run_sync('--max-file-mb', '0.001')
        self.assertEqual(status, 0, output)
        self.assertIn('Skipped 1 oversized files', output)
        self.assertIn("'scan.nii'", output)
        self.assertIn('Push succeeded', output)
        self.assertNotIn(b'scan.nii', self.git('ls-tree', '-r', '--name-only', 'HEAD'))
        self.assertEqual(large.read_bytes(), b'x' * 2000)
        self.assertEqual(self.git('diff', '--cached'), b'')
        self.assertNotIn('scan.nii', Model.prompt['prompt'])

    def test_only_large_untracked_files_is_successful_noop(self):
        (self.repo / 'scan.nii').write_bytes(b'x' * 2000)
        old = self.git('rev-parse', 'HEAD')
        status, output = self.run_sync('--max-file-mb', '0.001')
        self.assertEqual(status, 0, output)
        self.assertIn('Skipped 1 oversized files', output)
        self.assertIn('Already synchronized', output)
        self.assertEqual(self.git('rev-parse', 'HEAD'), old)
        self.assertEqual(Model.prompts, [])

    def test_large_tracked_modification_retains_original_blob(self):
        original = self.git('show', 'HEAD:analysis.py')
        (self.repo / 'analysis.py').write_bytes(b'x' * 2000)
        (self.repo / 'config.yaml').write_text('threshold: 2\n')
        status, output = self.run_sync('--max-file-mb', '0.001')
        self.assertEqual(status, 0, output)
        self.assertEqual(self.git('show', 'HEAD:analysis.py'), original)
        self.assertEqual(self.git('show', 'HEAD:config.yaml'), b'threshold: 2\n')
        self.assertEqual((self.repo / 'analysis.py').read_bytes(), b'x' * 2000)
        self.assertEqual(self.git('diff', '--cached'), b'')

    def test_existing_large_remote_blob_does_not_block_small_changes(self):
        (self.repo / 'old.bin').write_bytes(b'x' * 2000)
        self.git('add', '.')
        self.git('commit', '-m', 'Existing remote data')
        self.git('push', str(self.remote), 'main')
        self.change()
        status, output = self.run_sync('--max-file-mb', '0.001')
        self.assertEqual(status, 0, output)
        self.assertIn('Push succeeded', output)
        self.assertEqual(self.git('show', 'HEAD:old.bin'), b'x' * 2000)

    def test_staged_blob_size_checked_after_clean_filter(self):
        (self.repo / '.gitattributes').write_text('expanded.txt filter=expand\n')
        self.git('config', 'filter.expand.clean', "python3 -c 'print(\"x\" * 2000)' ")
        (self.repo / 'expanded.txt').write_text('small input\n')
        self.change()
        status, output = self.run_sync('--max-file-mb', '0.001')
        self.assertEqual(status, 0, output)
        self.assertIn("'expanded.txt'", output)
        self.assertNotIn(b'expanded.txt', self.git('ls-tree', '-r', '--name-only', 'HEAD'))
        self.assertEqual((self.repo / 'expanded.txt').read_text(), 'small input\n')

    def test_oversized_warning_in_dry_run_and_repeated_run(self):
        self.change()
        (self.repo / 'scan.nii').write_bytes(b'x' * 2000)
        old = self.git('rev-parse', 'HEAD')
        status, output = self.run_sync('--max-file-mb', '0.001', '--dry-run')
        self.assertEqual(status, 0, output)
        self.assertIn('Skipped 1 oversized files', output)
        self.assertEqual(self.git('rev-parse', 'HEAD'), old)
        for _ in range(2):
            status, output = self.run_sync('--max-file-mb', '0.001')
            self.assertEqual(status, 0, output)
            self.assertIn('Skipped 1 oversized files', output)
        self.assertNotIn('Created commit', output)

    def test_large_pending_history_blocks_push(self):
        (self.repo / 'scan.nii').write_bytes(b'x' * 2000)
        self.git('add', '.')
        self.git('commit', '-m', 'Accidental data')
        status, output = self.run_sync('--max-file-mb', '0.001')
        self.assertEqual(status, 1)
        self.assertIn('outgoing history; push blocked', output)

    def test_invalid_model_preserves_index(self):
        self.change()
        old = self.git('rev-parse', 'HEAD')
        Model.response_text = 'not json'
        status, output = self.run_sync()
        self.assertEqual(status, 1)
        self.assertEqual(self.git('rev-parse', 'HEAD'), old)
        self.assertEqual(self.git('diff', '--cached'), b'')
        self.assertFalse((self.repo / '.git/index.lock').exists())

    def test_dry_run(self):
        self.change()
        old = self.git('rev-parse', 'HEAD')
        status, output = self.run_sync('--dry-run')
        self.assertEqual(status, 0, output)
        self.assertEqual(self.git('rev-parse', 'HEAD'), old)
        self.assertIn('Commit message', output)

    def test_staged_work_refused(self):
        self.change()
        self.git('add', '.')
        index = (self.repo / '.git/index').read_bytes()
        status, output = self.run_sync()
        self.assertEqual(status, 1)
        self.assertIn('staged changes', output)
        self.assertEqual((self.repo / '.git/index').read_bytes(), index)

    def test_failed_push_retries_without_new_commit(self):
        self.change()
        def fail_push(repo, *args, **kwargs):
            if args[0] == 'push':
                raise sync.SyncError('Simulated remote outage')
            return self.local_git(repo, *args, **kwargs)
        status, output = self.run_sync(git_fn=fail_push)
        self.assertEqual(status, 1)
        self.assertIn('Created commit', output)
        head = self.git('rev-parse', 'HEAD')
        status, output = self.run_sync()
        self.assertEqual(status, 0, output)
        self.assertIn('Push succeeded', output)
        self.assertEqual(self.git('rev-parse', 'HEAD'), head)

    def test_remote_divergence(self):
        self.change()
        self.git('add', '.')
        self.git('commit', '-m', 'Remote change')
        self.git('push', str(self.remote), 'main')
        self.git('reset', '--hard', 'HEAD~1')
        status, output = self.run_sync()
        self.assertEqual(status, 1)
        self.assertIn('ahead or diverged', output)

    def test_deletion_and_binary_patch(self):
        (self.repo / 'analysis.py').unlink()
        (self.repo / 'small.bin').write_bytes(b'\x00\x01\xff')
        status, output = self.run_sync()
        self.assertEqual(status, 0, output)
        self.assertIn('D\tanalysis.py', output)
        self.assertIn('GIT binary patch', Model.prompt['prompt'])

    def test_patch_limit_does_not_truncate(self):
        self.change()
        head = self.git('rev-parse', 'HEAD')
        status, output = self.run_sync('--max-diff-bytes', '1')
        self.assertEqual(status, 1)
        self.assertIn('no truncation', output)
        self.assertEqual(self.git('rev-parse', 'HEAD'), head)

    def test_missing_repository_and_wrong_remote(self):
        self.git('remote', 'set-url', 'origin', 'git@example.org:dataset.git')
        status, output = self.run_sync()
        self.assertEqual(status, 1)
        self.assertIn('gitlab.ulb.be', output)
        self.repo.rename(self.root / 'moved')
        status, output = self.run_sync()
        self.assertEqual(status, 1)
        self.assertIn('not a repository root', output)

    def test_unfinished_merge(self):
        (self.repo / '.git/MERGE_HEAD').write_text(self.git('rev-parse', 'HEAD').decode())
        status, output = self.run_sync()
        self.assertEqual(status, 1)
        self.assertIn('Unfinished Git operation', output)

    def test_index_lock_is_preserved(self):
        lock = self.repo / '.git/index.lock'
        lock.write_text('other process')
        status, output = self.run_sync()
        self.assertEqual(status, 1)
        self.assertEqual(lock.read_text(), 'other process')

    def test_concurrent_edit_remains_uncommitted(self):
        self.change()
        original = sync.message_for
        def concurrent(diff, args):
            message = original(diff, args)
            (self.repo / 'analysis.py').write_text('threshold = 3\n')
            return message
        with patch.object(sync, 'message_for', side_effect=concurrent):
            status, output = self.run_sync()
        self.assertEqual(status, 0, output)
        self.assertIn(b'threshold = 2', self.git('show', 'HEAD:analysis.py'))
        self.assertIn(b'+threshold = 3', self.git('diff'))


if __name__ == '__main__':
    unittest.main()
