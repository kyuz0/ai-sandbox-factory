"""Exact destination rules shared by the gateway and settings requests."""
import ipaddress
import re


def parse_rules(text):
    rules = []
    seen = set()
    for number, line in enumerate(text.splitlines(), 1):
        words = line.split('#', 1)[0].split()
        if not words:
            continue
        # Accept the old suffix for existing policy files; it no longer changes
        # behavior. An explicitly allowed hostname may resolve to any address.
        if len(words) > 2 or (len(words) == 2 and words[1] != 'private'):
            raise ValueError(f'Allowlist line {number}: expected hostname:port')
        match = re.fullmatch(r'([a-zA-Z0-9.-]+):([0-9]+)', words[0])
        if not match:
            raise ValueError(f'Allowlist line {number}: use an exact hostname:port')
        host, port = match[1].lower(), int(match[2])
        if (len(host) > 253 or '.' not in host or not 1 <= port <= 65535
                or any(not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', p)
                       for p in host.split('.'))):
            raise ValueError(f'Allowlist line {number}: invalid hostname or port')
        try:
            ipaddress.ip_address(host)
        except ValueError:
            pass
        else:
            raise ValueError('Use DNS names, not literal IP addresses, in the allowlist')
        rule = (host, port)
        if rule not in seen:
            seen.add(rule)
            rules.append(rule)
    return rules

