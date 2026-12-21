"""Exact destination rules shared by the gateway and settings requests."""
import ipaddress
import re


def literal_address(host):
    """Return the address of an exact IP rule, leaving DNS names untouched."""
    if host.startswith('['):
        return ipaddress.IPv6Address(host[1:-1])
    if re.fullmatch(r'[0-9.]+', host):
        return ipaddress.IPv4Address(host)
    return None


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
            raise ValueError(f'Allowlist line {number}: expected host:port')
        match = re.fullmatch(r'([a-zA-Z0-9.-]+|\[[0-9a-fA-F:.]+\]):([0-9]+)', words[0])
        if not match:
            raise ValueError(f'Allowlist line {number}: use hostname:port, IPv4:port or [IPv6]:port')
        host, port = match[1].lower(), int(match[2])
        if not 1 <= port <= 65535:
            raise ValueError(f'Allowlist line {number}: invalid hostname or port')
        try:
            address = literal_address(host)
        except ValueError:
            raise ValueError(f'Allowlist line {number}: invalid IP address') from None
        if address is not None:
            # A literal loopback destination targets the gateway's own private listeners.
            target = getattr(address, 'ipv4_mapped', None) or address
            if target.is_loopback or target.is_unspecified:
                raise ValueError(f'Allowlist line {number}: this address points back to the gateway. '
                                 'For a service on the host computer, try host.docker.internal with its port.')
            host = f'[{address}]' if address.version == 6 else str(address)
        elif (len(host) > 253 or '.' not in host
              or any(not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', p)
                     for p in host.split('.'))):
            raise ValueError(f'Allowlist line {number}: invalid hostname or port')
        rule = (host, port)
        if rule not in seen:
            seen.add(rule)
            rules.append(rule)
    return rules

