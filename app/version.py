APP_VERSION = "1.0.1"


def parse_version(raw: str) -> tuple[int, ...]:
    """Parse version strings like 'v1.2.3' into integer tuples for comparison."""
    cleaned = (raw or "").strip().lstrip("vV")
    core = cleaned.split("-", 1)[0].split("+", 1)[0]
    parts: list[int] = []
    for piece in core.split("."):
        digits = "".join(ch for ch in piece if ch.isdigit())
        if not digits:
            return (0,)
        parts.append(int(digits))
    return tuple(parts) if parts else (0,)


def is_newer_version(latest: str, current: str = APP_VERSION) -> bool:
    """Return True when latest represents a strictly newer version than current."""
    a = parse_version(latest)
    b = parse_version(current)
    width = max(len(a), len(b))
    a_pad = a + (0,) * (width - len(a))
    b_pad = b + (0,) * (width - len(b))
    return a_pad > b_pad
