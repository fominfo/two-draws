"""Look for a credential in everything a run wrote. It says where and what kind, never the value.

    python -m two_draws.scan PATH...      exit 0 clean, 3 a hit, 2 nothing to read

The subscription token, when the environment holds it, is looked for as it is and as base64, hex and URL-encoded
text; any other key of the vendor's is found by its prefix. A file or folder that cannot be read counts as a hit.
Gzip and zip files are read inside; another archive is reported as PACKED, which no scan can clear.
"""
import base64
import gzip
import io
import os
import pathlib
import re
import sys
import urllib.parse
import zipfile
import zlib

VARIABLE = "CLAUDE_CODE_OAUTH_TOKEN"
PACKED = "an archive, not read"
SHAPE = re.compile(rb"sk-" + rb"ant-[A-Za-z0-9]")


def spellings(value):
    raw = value.encode()
    out = {"token": raw, "token, hex": raw.hex().encode(), "token, reversed": raw[::-1],
           "token, url-encoded": urllib.parse.quote(value, safe="").encode()}
    for shift in range(3):     # base64 of text that holds the token reads differently at each byte offset
        coded = base64.b64encode(b"\0" * shift + raw)
        out[f"token, base64 at {shift}"] = coded[(0, 2, 3)[shift]:len(coded) - 4]
    return out


def walk(top):
    """(files, folders that did not open) under TOP; links are not followed."""
    files, shut = [], []
    for folder, _, names in os.walk(top, onerror=lambda err: shut.append(pathlib.Path(err.filename))):
        files += [pathlib.Path(folder, name) for name in names]
    return sorted(files), shut


def opened(data):
    """The bytes to search: the file's own and what a gzip or zip holds. None when an archive does not open."""
    if data.startswith((b"BZh", b"\xfd7zXZ", b"\x28\xb5\x2f\xfd", b"7z\xbc\xaf")):
        return None
    try:
        if data.startswith(b"\x1f\x8b"):
            return data + b"\n" + gzip.decompress(data)
        if data.startswith(b"PK\x03\x04"):
            with zipfile.ZipFile(io.BytesIO(data)) as box:
                return data + b"\n" + b"\n".join(box.read(name) for name in box.namelist())
    except (OSError, EOFError, ValueError, RuntimeError, NotImplementedError, zipfile.BadZipFile, zlib.error):
        return None
    return data


def scan(paths, value=None):
    """([(path, kind)], files read)."""
    wanted, hits, read = spellings(value) if value else {}, [], 0
    for top in map(pathlib.Path, paths):
        if not top.exists():
            hits.append((str(top), "missing"))
            continue
        files, shut = ([top], []) if top.is_file() else walk(top)
        hits += [(str(path), "unreadable") for path in shut]
        for path in files:
            if path.is_symlink() or not path.is_file():
                continue
            try:
                data = path.read_bytes()
            except OSError:
                hits.append((str(path), "unreadable"))
                continue
            read += 1
            if (inside := opened(data)) is None:
                hits.append((str(path), PACKED))
            data = inside or data
            name = str(path).encode(errors="replace")
            kinds = [kind for kind, text in wanted.items() if text in data or text in name]
            if kinds or SHAPE.search(data) or SHAPE.search(name):
                hits.append((str(path), kinds[0] if kinds else "key prefix"))
    return hits, read


def main(argv=None):
    paths = sys.argv[1:] if argv is None else argv
    if not paths:
        print(__doc__, file=sys.stderr)
        return 2
    hits, read = scan(paths, os.environ.get(VARIABLE))
    for path, kind in hits:
        print(f"{path}: {kind}")
    print(f"{read} files read, {len(hits)} hits" + ("" if os.environ.get(VARIABLE) else " (key prefix only)"))
    return 3 if hits else 0 if read else 2


if __name__ == "__main__":
    sys.exit(main())
