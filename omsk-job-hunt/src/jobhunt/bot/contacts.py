from __future__ import annotations

import re
from urllib.parse import urlsplit


def contact_kind(value: str) -> str | None:
    if re.fullmatch(r"@[A-Za-z][A-Za-z0-9_]{4,31}", value):
        return "telegram"
    if re.fullmatch(r"\+?[0-9(][0-9() -]*[0-9]", value):
        return "phone" if 10 <= sum(char.isdigit() for char in value) <= 15 else None
    if any(char.isspace() or ord(char) < 32 for char in value) or "\\" in value:
        return None
    try:
        url = urlsplit(value)
        host = url.hostname or ""
        if (
            url.scheme in {"https", "http"}
            and url.username is None
            and url.port in {None, 80, 443}
            and (host == "hh.ru" or host.endswith(".hh.ru"))
        ):
            return "hh"
    except ValueError:
        pass
    return None
