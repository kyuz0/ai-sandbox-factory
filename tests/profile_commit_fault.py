"""One commit-publication fault shared by fast and real profile transactions."""
from contextlib import contextmanager
import errno
import json
from pathlib import Path
from unittest.mock import patch

from ai_sandbox_factory import profile_replacement


@contextmanager
def fail_profile_commit(state):
    record = Path(state) / 'profile-preparation/record.json'
    writer = profile_replacement.write_record
    failures = []

    def publish(path, value):
        if Path(path) == record and value.get('committed'):
            previous = json.loads(record.read_text())
            assert not previous.get('committed'), 'The rollback decision must still be durable'
            failures.append(record)
            raise OSError(errno.ENOSPC, 'No space left while committing profile settings')
        return writer(path, value)

    with patch.object(profile_replacement, 'write_record', autospec=True, side_effect=publish):
        yield failures
