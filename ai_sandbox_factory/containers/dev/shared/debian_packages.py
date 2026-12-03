"""Literal Debian package names accepted by Factory's APT install operation."""
import re

# Debian Policy 5.6.1: at least two characters, starting with a lower-case
# alphanumeric. APT interprets a trailing '-' as removal, so exclude that form.
PACKAGE_PATTERN = r'^[a-z0-9][a-z0-9+.-]*[a-z0-9+.]$'


def package_names(values):
    if not isinstance(values, list) or not values:
        raise ValueError('Enter at least one package name in a packages array.')
    rejected = [name for name in values if not isinstance(name, str) or not re.fullmatch(PACKAGE_PATTERN, name)]
    if rejected:
        raise ValueError(f'Invalid Debian package names: {", ".join(repr(name) for name in rejected)}. '
                         'Enter names such as jq. Leave out commands, versions, options, URLs and paths.')
    return sorted(set(values))
