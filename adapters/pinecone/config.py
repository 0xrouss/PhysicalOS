"""Read KEY=value configuration without evaluating shell commands."""

import os


def read_config(path, *, prefer_file=False):
    values = {}
    if path.is_file():
        for line in path.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            key, sep, value = line.partition("=")
            if not sep:
                raise ValueError(f"Expected KEY=value in {path}")
            value = value.strip()
            if len(value) >= 2 and value[0] in ("'", '"') and value[-1] == value[0]:
                value = value[1:-1]
            values[key.strip()] = value
    return {**os.environ, **values} if prefer_file else {**values, **os.environ}
