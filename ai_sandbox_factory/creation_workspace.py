"""Review a requested new workspace without creating project directories."""
import os
from pathlib import Path

from . import host_platform, sandbox


def requested(value, *, mkdir=False):
    if not isinstance(value, str) or not value.strip():
        raise ValueError('Choose a workspace folder.')
    if type(mkdir) is not bool:
        raise ValueError('Choose whether to create a missing workspace folder.')
    path = host_platform.resolve_path(value)
    if path.exists():
        return str(sandbox.directory(path)), None
    if not mkdir:
        raise ValueError('Choose an existing workspace folder or enable creation of the missing folder.')
    if any(c in str(path) for c in ':,\n\r'):
        raise ValueError('Mount paths must not contain colons, commas, or newlines.')
    ancestor = path.parent
    while not ancestor.exists():
        ancestor = ancestor.parent
    if not ancestor.is_dir():
        raise ValueError('The existing workspace parent must be a directory.')
    info = ancestor.stat()
    return str(path), {'ancestor': str(ancestor), 'identity': [info.st_dev, info.st_ino],
                       'components': list(path.relative_to(ancestor).parts)}


def check(path, receipt):
    canonical, current = requested(path, mkdir=True)
    if canonical != str(path) or current != receipt:
        raise ValueError('The proposed workspace or its parent changed. Review the current location before creating it.')


def create(path, receipt):
    """Create only reviewed missing components and preserve them through failures."""
    check(path, receipt)
    flags = getattr(os, 'O_SEARCH', getattr(os, 'O_PATH', os.O_RDONLY)) | os.O_DIRECTORY | os.O_NOFOLLOW
    descriptor = os.open(receipt['ancestor'], flags)
    try:
        parent = os.fstat(descriptor)
        if [parent.st_dev, parent.st_ino] != receipt['identity']:
            raise ValueError('The reviewed workspace parent was replaced. Choose its current location.')
        for component in receipt['components']:
            try:
                os.mkdir(component, dir_fd=descriptor)
            except FileExistsError:
                raise ValueError('A proposed workspace folder already exists. Review its current location and contents.') from None
            child = os.open(component, flags, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        if Path(path).resolve(strict=True) != Path(path) or not os.path.samestat(os.stat(path), os.fstat(descriptor)):
            raise ValueError('The workspace moved while its folders were created. Inspect the project folders before reviewing again.')
    finally:
        os.close(descriptor)
