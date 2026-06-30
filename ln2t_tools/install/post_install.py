import os
import shutil
import logging
from pathlib import Path
from typing import List

logger = logging.getLogger(__name__)


def _get_completion_source() -> Path:
    pkg_dir = Path(__file__).parent.parent
    return pkg_dir / 'completion/ln2t_tools_completion.bash'


def _candidate_completion_dirs() -> List[Path]:
    """Return completion directories in preferred install order.

    For admin installs, system paths come first so all users get completion.
    For regular users, fallback path under ~/.local is always available.
    """
    system_dirs = [
        Path('/usr/share/bash-completion/completions'),
        Path('/etc/bash_completion.d'),
    ]
    user_dir = Path.home() / '.local/share/bash-completion/completions'
    return system_dirs + [user_dir]


def _install_to_directory(completion_source: Path, target_dir: Path) -> Path:
    target_dir.mkdir(parents=True, exist_ok=True)
    completion_dest = target_dir / 'ln2t_tools'
    shutil.copy2(completion_source, completion_dest)
    os.chmod(completion_dest, 0o755)
    return completion_dest

def install_completion():
    """Install bash completion script during package installation."""
    try:
        completion_source = _get_completion_source()
        
        if not completion_source.exists():
            logger.warning(f"Completion script not found at {completion_source}")
            return

        installed_path = None
        install_mode = None
        for candidate_dir in _candidate_completion_dirs():
            try:
                installed_path = _install_to_directory(completion_source, candidate_dir)
                install_mode = 'system' if str(candidate_dir).startswith('/usr') or str(candidate_dir).startswith('/etc') else 'user'
                break
            except PermissionError:
                continue

        if not installed_path:
            raise PermissionError(
                'Could not install completion script to any known directory. '
                'Try running install as admin for system-wide completion.'
            )

        logger.info("✓ Installed completion script to %s", installed_path)
        if install_mode == 'system':
            logger.info("✓ System-wide bash completion installed (available for all users)")
            logger.info("\nUsers may need to start a new login shell (or run: source /etc/bash.bashrc).")
        else:
            # For user-level fallback installs, source from .bashrc if needed.
            bashrc = Path.home() / '.bashrc'
            source_line = f"\n# ln2t_tools completion\nsource {installed_path}\n"
            if bashrc.exists():
                with open(bashrc, 'r') as f:
                    if str(installed_path) not in f.read():
                        with open(bashrc, 'a') as f:
                            f.write(source_line)
            logger.info("✓ Added sourcing to %s", bashrc)
            logger.info("\nTo enable bash completion immediately, run:")
            logger.info("  source ~/.bashrc")
        
    except Exception as e:
        logger.warning("Warning: Failed to install completion script: %s", e)
        logger.warning("You can manually install it by running:")
        logger.warning("  python -m ln2t_tools.install.post_install")
        # Don't raise the exception - allow installation to continue

if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(levelname)s: %(message)s')
    install_completion()
