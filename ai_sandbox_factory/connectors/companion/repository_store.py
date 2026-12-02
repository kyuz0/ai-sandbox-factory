"""Persistent repository tokens inside the companion's private volume only."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import tempfile


def identity(record):
    url = record['url'].casefold() if record['forge'] == 'github' else record['url']
    return hashlib.sha256(json.dumps([record['forge'], url]).encode()).hexdigest()


def validate_token(token):
    # These tokens are placed in HTTP authentication headers, not arbitrary files.
    if (not isinstance(token, str) or not token or not token.isascii() or
            not token.isprintable() or any(character.isspace() for character in token)):
        raise ValueError('Enter an ASCII repository access token without whitespace. Do not include a header name or a URL.')


class Store:
    def __init__(self, path='/private/repository-tokens.json'):
        self.path = Path(path)
        self.records = self.read()

    def read(self):
        try:
            value = json.loads(self.path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return {}
        except json.JSONDecodeError as error:
            raise ValueError(f'Cannot read the private repository token store {self.path}: '
                             f'invalid JSON at line {error.lineno}, column {error.colno}. '
                             'Restore the private volume or set up the repository token again.') from None
        except UnicodeError:
            raise ValueError(f'Cannot read the private repository token store {self.path}: invalid UTF-8. '
                             'Restore the private volume or set up the repository tokens again.') from None
        except OSError as error:
            raise ValueError(f'Cannot read the private repository token store {self.path}: {error}. '
                             'Check the repository companion’s volume and its runtime user permissions.') from None
        if (not isinstance(value, dict) or set(value) != {'version', 'tokens'} or
                type(value['version']) is not int or value['version'] != 1 or not isinstance(value['tokens'], dict)):
            raise ValueError(f'The private repository token store {self.path} has an unsupported format. '
                             'Use the matching Factory version or set up the repository tokens again.')
        for identifier, record in value['tokens'].items():
            if (not isinstance(record, dict) or set(record) != {'url', 'forge', 'token', 'saved_at'} or
                    not isinstance(record['url'], str) or record['forge'] not in ('github', 'gitlab') or
                    not isinstance(record['saved_at'], str) or identifier != identity(record)):
                raise ValueError(f'The private repository token store {self.path} contains an invalid repository binding. '
                                 'Set up the affected repository token again.')
            validate_token(record['token'])
        return value['tokens']

    def write(self, records):
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.path.parent, prefix='.repository-tokens-', mode='w',
                                             encoding='utf-8', delete=False) as stream:
                temporary = Path(stream.name)
                os.fchmod(stream.fileno(), 0o600)
                json.dump({'version': 1, 'tokens': records}, stream, ensure_ascii=False)
                stream.write('\n')
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        except OSError as error:
            raise ValueError(f'Cannot save the private repository token store {self.path}: {error}. '
                             'Check free space and the companion’s private-volume permissions, then retry.') from None
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        # Publish only after the private file was replaced successfully.
        self.records = records

    def save(self, repository, token):
        validate_token(token)
        identifier = identity(repository)
        record = {'url': repository['url'], 'forge': repository['forge'], 'token': token,
                  'saved_at': datetime.now(timezone.utc).isoformat(timespec='seconds')}
        self.write({**self.records, identifier: record})
        return identifier

    def forget(self, identifier):
        if identifier not in self.records:
            return False
        self.write({key: record for key, record in self.records.items() if key != identifier})
        return True

    def metadata(self):
        return {key: {field: record[field] for field in ('url', 'forge', 'saved_at')}
                for key, record in self.records.items()}
