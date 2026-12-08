"""Read directory metadata for explicit host-folder selection, never file content."""
from pathlib import Path
import os

from . import host_platform

PAGE_SIZE = 100


def _open_directory(path):
    """Open checked canonical components without following replacement links."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    descriptor = os.open(path.anchor, flags)
    try:
        for part in path.parts[1:]:
            child = os.open(part, flags, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


def listing(state_root, body):
    if not isinstance(body, dict) or body.keys() - {'path', 'within', 'show_hidden', 'page'}:
        raise ValueError('Folder browsing accepts a path, optional workspace root, hidden-folder choice and page number.')
    value, within = body.get('path', ''), body.get('within', '')
    hidden, page = body.get('show_hidden', False), body.get('page', 0)
    if (not isinstance(value, str) or not isinstance(within, str)
            or any(ord(char) < 32 or ord(char) == 127 for char in value + within)):
        raise ValueError('Browse an ordinary host folder path without control characters. Enter the path again.')
    if type(hidden) is not bool or type(page) is not int or page < 0:
        raise ValueError('Folder browsing needs an on/off hidden-folder choice and a nonnegative page number.')
    requested = value or within or str(Path.home())
    try:
        try:
            boundary = host_platform.local_path(within).resolve(strict=True) if within else None
        except (OSError, RuntimeError) as error:
            raise ValueError(f'Cannot browse workspace root {within!r}: {error}. Restore the workspace folder before choosing a starting directory.') from error
        if boundary and not boundary.is_dir():
            raise ValueError(f'Workspace root {within!r} is not a directory. Restore the workspace folder before choosing a starting directory.')
        path = host_platform.local_path(requested)
        if boundary and not path.is_absolute():
            path = boundary / path
        path = path.resolve(strict=True)
        if boundary and not path.is_relative_to(boundary):
            raise ValueError(f'Folder {str(path)!r} is outside the workspace {str(boundary)!r}. Choose the workspace root or one of its subfolders.')
        # This endpoint describes directories only. Factory-managed private
        # state is never a project-folder browsing surface.
        private = Path(state_root).resolve()
        if path == private or private in path.parents:
            raise ValueError(f'Folder {str(path)!r} is Factory private state. Choose a project or data folder outside {str(private)!r}.')
        if not path.is_dir():
            raise ValueError(f'Cannot browse {str(path)!r}: it is not a directory. Enter a folder path.')
        descriptor = _open_directory(path)
        warnings = []
        try:
            with os.scandir(descriptor) as entries:
                children = []
                for entry in entries:
                    if not hidden and entry.name.startswith('.'):
                        continue
                    try:
                        if entry.is_dir():
                            children.append(entry.name)
                    except OSError as error:
                        warnings.append(f'Cannot check {entry.name!r}: {error}. Check its link target or permissions.')
                children.sort(key=lambda name: (name.casefold(), name))
        finally:
            os.close(descriptor)
        start = page * PAGE_SIZE
        rows = []
        for name in children[start:start + PAGE_SIZE]:
            try:
                outside = bool(boundary and not (path / name).resolve().is_relative_to(boundary))
            except (OSError, RuntimeError) as error:
                warnings.append(f'Cannot check folder {name!r}: {error}. Refresh after correcting its link target or permissions.')
                continue
            rows.append({'name': name, 'path': str(path / name), 'outside': outside})
        return {'path': str(path), 'value': path.relative_to(boundary).as_posix() if boundary else str(path),
                'parent': str(path.parent) if path.parent != path and path != boundary else None,
                'entries': rows, 'page': page, 'next_page': page + 1 if start + PAGE_SIZE < len(children) else None,
                'total': len(children), 'warnings': warnings}
    except (OSError, RuntimeError) as error:
        raise ValueError(f'Cannot browse folder {requested!r}: {error}. Check that it exists and is readable on the computer running Factory, or enter another path.') from error
