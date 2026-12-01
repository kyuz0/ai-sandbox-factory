"""Checks shared by editor installation and dependency maintenance."""
import hashlib
from pathlib import Path
import subprocess
import sys


WORKSPACE_PATCH = Path(__file__).parent / 'containers/dev/patch-code-server-workspace.py'


def verify_archive(path, checksum):
    digest = hashlib.sha256()
    with Path(path).open('rb') as source:
        while block := source.read(1024 * 1024):
            digest.update(block)
    actual = digest.hexdigest()
    if actual != checksum:
        raise ValueError(f'Browser editor archive {path} failed SHA-256 checksum verification: '
                         f'got {actual}; expected {checksum}. '
                         'Download the pinned code-server release again and retry.')


def prepare_extracted_editor(installation, *, verify_only=False):
    """Prepare a test-owned extraction, or read-only check a supplied extraction."""
    mode = ['--verify'] if verify_only else []
    result = subprocess.run([sys.executable, str(WORKSPACE_PATCH), *mode, str(installation)],
                            text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if result.returncode:
        raise ValueError(f'Could not {"verify" if verify_only else "prepare"} extracted browser editor '
                         f'{installation} (exit {result.returncode}):\n{result.stdout}')
