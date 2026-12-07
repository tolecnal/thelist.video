"""IP address minimisation (spec §12): logs and metrics never keep a full address."""

import ipaddress


def truncate_ip(ip: str) -> str:
    """Keep the network part only: /24 for IPv4, /48 for IPv6. Invalid input gives ""."""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return ""
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    prefix = 24 if addr.version == 4 else 48
    return str(ipaddress.ip_network(f"{addr}/{prefix}", strict=False).network_address)
