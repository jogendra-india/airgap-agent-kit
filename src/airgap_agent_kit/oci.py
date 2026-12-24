"""Read images and model files from a container registry. No Docker needed."""

import hashlib
import json
import posixpath
import re
import tarfile
import urllib.error
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

from .fetch import FetchError, download, get_json, open_url

INDEX_TYPES = ("application/vnd.oci.image.index.v1+json",
               "application/vnd.docker.distribution.manifest.list.v2+json")
MANIFEST_TYPES = ("application/vnd.oci.image.manifest.v1+json",
                  "application/vnd.docker.distribution.manifest.v2+json")


@dataclass(frozen=True)
class Reference:
    registry: str
    repository: str
    tag: str = "latest"
    digest: str = ""

    @classmethod
    def parse(cls, text):
        """Parse references the way Docker does: `ai/qwen3.5:4b`, `ghcr.io/a/b@sha256:...`."""
        rest, _, digest = text.partition("@")
        first, slash, remainder = rest.partition("/")
        if slash and ("." in first or ":" in first or first == "localhost"):
            registry, path = first, remainder
        else:
            registry, path = "docker.io", rest
        path, _, tag = path.partition(":")
        if registry == "docker.io" and "/" not in path:
            path = "library/" + path
        if not re.fullmatch(r"[a-z0-9]+([._/-]+[a-z0-9]+)*", path):
            raise ValueError(f"not an image reference: {text}")
        return cls(registry, path, tag or "latest", digest)

    def __str__(self):
        text = f"{self.registry}/{self.repository}:{self.tag}"
        return f"{text}@{self.digest}" if self.digest else text


class Registry:
    def __init__(self, ref: Reference):
        self.ref = ref
        host = "registry-1.docker.io" if ref.registry == "docker.io" else ref.registry
        scheme = "http" if host.split(":")[0] in ("localhost", "127.0.0.1") else "https"
        self.base = f"{scheme}://{host}/v2/{ref.repository}"
        self._token = None

    def _headers(self, fresh=False):
        """Anonymous pull token, found through the registry's own challenge."""
        if self._token is None or fresh:
            self._token = ""
            try:
                open_url(f"{self.base}/tags/list").close()
            except urllib.error.HTTPError as e:
                challenge = e.headers.get("WWW-Authenticate", "")
                fields = dict(re.findall(r'(\w+)="([^"]*)"', challenge))
                if e.code == 401 and "realm" in fields:
                    query = urllib.parse.urlencode({
                        "service": fields.get("service", ""),
                        "scope": f"repository:{self.ref.repository}:pull"})
                    answer = get_json(f"{fields['realm']}?{query}")
                    self._token = answer.get("token") or answer.get("access_token", "")
            except urllib.error.URLError as e:
                raise FetchError(f"could not reach {self.ref.registry}: {e.reason}") from e
        return {"Authorization": f"Bearer {self._token}"} if self._token else {}

    def manifest(self, reference=None):
        """Return (manifest, digest)."""
        reference = reference or self.ref.digest or self.ref.tag
        url = f"{self.base}/manifests/{reference}"
        headers = {**self._headers(), "Accept": ",".join(INDEX_TYPES + MANIFEST_TYPES)}
        try:
            with open_url(url, headers) as r:
                body = r.read()
        except urllib.error.URLError as e:
            raise FetchError(f"could not read {self.ref}: {e}") from e
        digest = "sha256:" + hashlib.sha256(body).hexdigest()
        if reference.startswith("sha256:") and digest != reference:
            raise FetchError(f"{self.ref}: the registry returned a manifest with the wrong digest")
        return json.loads(body), digest

    def image_manifest(self, architecture):
        """Resolve a multi-platform index to one Linux manifest."""
        manifest, digest = self.manifest()
        if "manifests" in manifest:
            for entry in manifest["manifests"]:
                platform = entry.get("platform", {})
                if platform.get("os") == "linux" and platform.get("architecture") == architecture:
                    return self.manifest(entry["digest"])
            raise FetchError(f"{self.ref} has no linux/{architecture} image")
        return manifest, digest

    def blob(self, descriptor, label) -> Path:
        return download(f"{self.base}/blobs/{descriptor['digest']}", descriptor["digest"],
                        headers=lambda: self._headers(fresh=True), label=label)


class ImageFiles:
    """The merged file tree of an image, read straight from its layers."""

    def __init__(self, layers):
        self.entries = {}  # path -> (layer path, TarInfo)
        for layer in layers:
            with tarfile.open(layer) as tar:
                for member in tar:
                    path = member.name.removeprefix("./").lstrip("/")
                    parent, _, name = path.rpartition("/")
                    if name == ".wh..wh..opq":
                        self._remove_under(parent)
                    elif name.startswith(".wh."):
                        gone = f"{parent}/{name[4:]}".lstrip("/")
                        self.entries.pop(gone, None)
                        self._remove_under(gone)
                    elif not member.isdir():
                        self.entries[path] = (layer, member)

    def _remove_under(self, directory):
        for path in [p for p in self.entries if p.startswith(directory + "/")]:
            del self.entries[path]

    def resolve(self, path, depth=0):
        """Follow links until a regular file. Return its path, or None."""
        path = path.lstrip("/")
        if path not in self.entries:
            return self._resolve_through_linked_directory(path, depth)
        member = self.entries[path][1]
        if member.isreg():
            return path
        if depth > 20 or not (member.issym() or member.islnk()):
            return None
        return self.resolve(self._link_target(path, member), depth + 1)

    def _resolve_through_linked_directory(self, path, depth):
        """Handle paths such as lib64/x where lib64 itself is a link."""
        if depth > 20:
            return None
        parts = path.split("/")
        for n in range(1, len(parts)):
            directory = "/".join(parts[:n])
            if directory in self.entries and self.entries[directory][1].issym():
                target = self._link_target(directory, self.entries[directory][1])
                return self.resolve("/".join([target] + parts[n:]), depth + 1)
        return None

    @staticmethod
    def _link_target(path, member):
        if not member.issym():  # hard links name a path from the root
            return member.linkname.removeprefix("./")
        base = "/" if member.linkname.startswith("/") else "/" + path.rpartition("/")[0]
        return posixpath.normpath(posixpath.join(base, member.linkname)).lstrip("/")

    def extract(self, wanted):
        """Write files out. `wanted` maps a path in the image to a destination."""
        by_layer = {}
        for path, destination in wanted.items():
            real = self.resolve(path)
            if real is None:
                raise FetchError(f"the image has no file {path}")
            layer, member = self.entries[real]
            by_layer.setdefault(layer, []).append((member, destination))
        for layer, items in by_layer.items():
            with tarfile.open(layer) as tar:
                for member, destination in sorted(items, key=lambda item: item[0].offset):
                    with tar.extractfile(member) as source, open(destination, "wb") as out:
                        while block := source.read(1 << 20):
                            out.write(block)
                    Path(destination).chmod(0o755 if member.mode & 0o111 else 0o644)
