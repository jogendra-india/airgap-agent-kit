"""Take llama-server and the libraries it needs out of a container image.

The program is copied together with the image's own C library and dynamic
loader, and is started through that loader. That is what lets one bundle run on
distributions much older than the one the image was built on.
"""

import json
import re
from pathlib import Path

from .elf import read_needs
from .fetch import FetchError
from .oci import ImageFiles, Reference, Registry

LIBRARY_DIRS = ("usr/lib/{triplet}", "lib/{triplet}", "usr/lib64", "usr/lib", "usr/local/lib")
TRIPLETS = {"amd64": "x86_64-linux-gnu", "arm64": "aarch64-linux-gnu"}
# GPU backends need the driver of the machine they run on, so this kit leaves
# them out and uses the CPU backends only.
CPU_BACKEND = re.compile(r"libggml-cpu[-.\w]*\.so$")


def fetch_server(image, target: Path, licenses: Path, architecture="amd64"):
    """Fill `target` with a runnable llama-server. Return facts for the manifest."""
    ref = Reference.parse(image)
    registry = Registry(ref)
    manifest, digest = registry.image_manifest(architecture)
    for layer in manifest["layers"]:
        if not layer["mediaType"].endswith(("gzip", ".tar")):
            raise FetchError(f"{ref}: layers of type {layer['mediaType']} are not supported")
    layers = [registry.blob(layer, f"model server, layer {n} of {len(manifest['layers'])}")
              for n, layer in enumerate(manifest["layers"], 1)]
    config = registry.blob(manifest["config"], "model server, image config")
    files = ImageFiles(layers)
    sources = collect(files, target, architecture)
    packages = copy_licenses(files, sources, licenses)
    return {"image": str(ref), "digest": digest, "version": _version(config),
            "libraries_from": packages}


def collect(files: ImageFiles, target: Path, architecture="amd64"):
    """Extract llama-server and everything it loads. Return {name: path in image}."""
    servers = [p for p in files.entries if p.rsplit("/", 1)[-1] == "llama-server"]
    if not servers:
        raise FetchError("the image has no llama-server program in it")
    server = min(servers, key=len)
    home = server.rpartition("/")[0]
    triplet = TRIPLETS[architecture]
    search = [home] + [d.format(triplet=triplet) for d in LIBRARY_DIRS]

    found = {"llama-server": server}
    for path in files.entries:
        directory, _, name = path.rpartition("/")
        if directory == home and CPU_BACKEND.fullmatch(name):
            found[name] = path
    queue = list(found)
    target.mkdir(parents=True, exist_ok=True)
    while queue:
        files.extract({found[name]: target / name for name in queue})
        missing = {}
        for name in queue:
            needed, interpreter = read_needs(target / name)
            if interpreter:
                missing["ld.so"] = interpreter.lstrip("/")
            for library in needed:
                if library in found or library in missing or library.startswith("ld-linux"):
                    continue
                for directory in search:
                    if files.resolve(f"{directory}/{library}"):
                        missing[library] = f"{directory}/{library}"
                        break
                else:
                    raise FetchError(f"{name} needs {library}, which the image does not have")
        found.update(missing)
        queue = list(missing)
    if "ld.so" not in found:
        raise FetchError("llama-server in this image is not a dynamically linked program")
    return {name: files.resolve(path) for name, path in found.items()}


def copy_licenses(files: ImageFiles, sources, licenses: Path):
    """Copy the copyright file of each Debian/Ubuntu package we took a library from.

    Return {package: version}.
    """
    owners = set()
    wanted = {p.removeprefix("usr/") for p in sources.values()}
    lists = [p for p in files.entries if re.fullmatch(r"var/lib/dpkg/info/[^/]+\.list", p)]
    if not lists:
        return {}
    scratch = licenses / "dpkg-lists"
    scratch.mkdir(parents=True)
    names = {p: scratch / p.rsplit("/", 1)[-1] for p in lists}
    files.extract(names)
    for path, local in names.items():
        package = local.name[: -len(".list")].partition(":")[0]
        for line in local.read_text(errors="replace").splitlines():
            line = line.lstrip("/").removeprefix("usr/")
            if line in wanted:
                owners.add(package)
        local.unlink()
    scratch.rmdir()
    for package in owners:
        document = f"usr/share/doc/{package}/copyright"
        if files.resolve(document):
            files.extract({document: licenses / f"{package}.txt"})
    return _package_versions(files, sorted(owners), licenses)


def _package_versions(files: ImageFiles, packages, licenses: Path):
    status = licenses / "dpkg-status"
    files.extract({"var/lib/dpkg/status": status})
    versions = {}
    for paragraph in status.read_text(errors="replace").split("\n\n"):
        fields = dict(line.split(": ", 1) for line in paragraph.splitlines()
                      if ": " in line and not line.startswith(" "))
        if fields.get("Package") in packages:
            versions[fields["Package"]] = fields.get("Version", "unknown")
    status.unlink()
    return {package: versions.get(package, "unknown") for package in packages}


def _version(config_path):
    labels = json.loads(Path(config_path).read_text()).get("config", {}).get("Labels") or {}
    return labels.get("org.opencontainers.image.version", "unknown")
