"""Public GPU identity syntax; no device paths or host configuration."""
import re

GPU_ID_PATTERN = (r'^(?:nvidia:GPU-[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}'
                  r'|(?:amd|intel):[0-9a-fA-F]{4}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-7]:[0-9a-fA-F]{4})$')


def gpu_identifiers(value):
    if not isinstance(value, list) or any(not isinstance(item, str) or not re.fullmatch(GPU_ID_PATTERN, item) for item in value):
        raise ValueError('GPU access must list GPU identifiers shown by Factory. Device paths, indices and all-GPU selectors are not accepted.')
    if len(value) != len(set(value)):
        raise ValueError('Select each GPU once.')
    return sorted(value)
