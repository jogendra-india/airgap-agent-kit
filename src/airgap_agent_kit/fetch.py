"""Downloads: resumable, checked against a digest, and cached."""

import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import __version__

CHUNK = 1 << 20
USER_AGENT = "airgap-agent-kit/" + __version__


class FetchError(Exception):
    pass


class _DropAuthOnRedirect(urllib.request.HTTPRedirectHandler):
    """Registries redirect blobs to a CDN that must not see the token."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and new.host != req.host:
            new.remove_header("Authorization")
        return new


_opener = urllib.request.build_opener(_DropAuthOnRedirect)


def open_url(url, headers=None, timeout=60):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **(headers or {})})
    return _opener.open(request, timeout=timeout)


def get_json(url, headers=None):
    try:
        with open_url(url, headers) as r:
            return json.load(r)
    except urllib.error.URLError as e:
        raise FetchError(f"could not read {url}: {e}") from e


def cache_dir() -> Path:
    base = os.environ.get("AIRGAP_KIT_CACHE")
    if not base:
        base = os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"),
                            "airgap-agent-kit")
    path = Path(base)
    path.mkdir(parents=True, exist_ok=True)
    return path


def hash_file(path, algorithm="sha256") -> str:
    h = hashlib.new(algorithm)
    with open(path, "rb") as f:
        while block := f.read(CHUNK):
            h.update(block)
    return h.hexdigest()


def human_size(n) -> str:
    size = float(n)
    for unit in ("B", "kB", "MB", "GB"):
        if size < 1000:
            return f"{size:.0f} {unit}" if unit in ("B", "kB") else f"{size:.1f} {unit}"
        size /= 1000
    return f"{size:.1f} TB"


def download(url, digest, headers=None, label=None, attempts=5) -> Path:
    """Fetch `url` into the cache and return its path.

    `digest` is "algorithm:hex". It is required: nothing enters a bundle
    without being checked. An interrupted download resumes where it stopped.
    """
    algorithm, expected = digest.split(":", 1)
    target = cache_dir() / f"{algorithm}-{expected[:64]}"
    label = label or url.rsplit("/", 1)[-1]
    if target.exists():
        if hash_file(target, algorithm) == expected:
            _say(f"  {label}: cached")
            return target
        target.unlink()

    partial = target.with_suffix(".part")
    for attempt in range(1, attempts + 1):
        have = partial.stat().st_size if partial.exists() else 0
        request_headers = dict(headers() if callable(headers) else headers or {})
        if have:
            request_headers["Range"] = f"bytes={have}-"
        try:
            with open_url(url, request_headers) as r:
                if have and r.status != 206:
                    have = 0  # the server ignored the range, so start again
                length = r.headers.get("Content-Length")
                total = have + int(length) if length else None
                with open(partial, "ab" if have else "wb") as f:
                    _copy(r, f, have, total, label)
            if total is not None and partial.stat().st_size < total:
                raise ConnectionError("connection closed early")
            break
        except urllib.error.HTTPError as e:
            if e.code == 416:  # the partial file is already complete, or wrong
                break
            if e.code in (401, 403, 404) or attempt == attempts:
                raise FetchError(f"{label}: {url} answered HTTP {e.code}") from e
        except (OSError, urllib.error.URLError) as e:
            if attempt == attempts:
                raise FetchError(f"{label}: download failed: {e}") from e
        time.sleep(min(2 ** attempt, 20))

    actual = hash_file(partial, algorithm)
    if actual != expected:
        partial.unlink()
        raise FetchError(f"{label}: checksum mismatch\n  expected {expected}\n  got      {actual}")
    partial.rename(target)
    return target


def _copy(source, target, done, total, label):
    show = sys.stderr.isatty()
    last = 0.0
    while block := source.read(CHUNK):
        target.write(block)
        done += len(block)
        if show and time.monotonic() - last > 0.2:
            last = time.monotonic()
            of = f" of {human_size(total)}" if total else ""
            print(f"\r  {label}: {human_size(done)}{of}\033[K", end="", file=sys.stderr, flush=True)
    if show:
        print("\r\033[K", end="", file=sys.stderr)
    _say(f"  {label}: {human_size(done)}")


def _say(text):
    print(text, file=sys.stderr, flush=True)
