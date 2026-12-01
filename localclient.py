"""Is a browser on the PC that runs TotalTrainTool? (no UI imports, so it can be tested on its own)"""
import socket

_LOOPBACK = ("127.0.0.1", "::1", "localhost")
_own = {"addrs": None}


def own_addresses() -> set:
    """This PC's own IP addresses (cached), so a browser opened on the PC through its LAN address still counts as local."""
    if _own["addrs"] is None:
        found = set()
        try:
            for info in socket.getaddrinfo(socket.gethostname(), None):
                found.add(str(info[4][0]).split("%")[0])
        except OSError:
            pass
        _own["addrs"] = found
    return _own["addrs"]


def is_local_host(host: str) -> bool:
    host = str(host or "").split("%")[0]
    if host.startswith("::ffff:"):
        host = host[7:]
    return host in _LOOPBACK or host in own_addresses()
