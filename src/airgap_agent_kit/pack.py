"""Build a bundle: a plain directory that installs without a network."""

import json
import re
import shlex
import shutil
import tarfile
from dataclasses import dataclass, field
from pathlib import Path

from . import __version__
from .fetch import download, hash_file, human_size
from .gguf import read_metadata
from .oci import Reference, Registry
from .server import fetch_server

HERE = Path(__file__).resolve().parent
WEIGHTS = "application/vnd.cncf.model.weight"
DOCUMENTS = "application/vnd.cncf.model.doc"
PERMISSIVE = {"apache-2.0", "mit", "bsd-2-clause", "bsd-3-clause", "cc0-1.0", "unlicense"}


class PackError(Exception):
    pass


@dataclass
class Model:
    name: str
    license: str = ""
    homepage: str = ""
    reference: str = ""
    file: Path = None
    size: int = 0
    chat_template_kwargs: dict = field(default_factory=dict)


def load_catalog():
    return json.loads((HERE / "catalog.json").read_text())


def choose_model(catalog, name=None, gguf=None):
    """Turn the command line's choice into a Model."""
    if gguf:
        path = Path(gguf)
        if not path.is_file():
            raise PackError(f"no such file: {gguf}")
        if re.search(r"-\d{5}-of-\d{5}\.gguf$", path.name):
            raise PackError("models split into several GGUF files work from a registry only; "
                            "merge the file with llama.cpp's llama-gguf-split first")
        return Model(name=_slug(path.stem), file=path, size=path.stat().st_size)
    name = name or catalog["default_model"]
    entry = catalog["models"].get(name)
    if entry:
        return Model(name=name, license=entry["license"], homepage=entry["homepage"],
                     reference=entry["reference"], size=entry["size"],
                     chat_template_kwargs=entry.get("chat_template_kwargs", {}))
    if "/" in name:
        ref = Reference.parse(name)
        return Model(name=_slug(f"{ref.repository.rsplit('/', 1)[-1]}-{ref.tag}"), reference=name)
    raise PackError(f"unknown model {name!r}. Run `airgap-kit models` for the list, or give a "
                    "registry reference such as ai/gpt-oss:20b")


def _slug(text):
    return re.sub(r"[^a-z0-9.]+", "-", text.lower()).strip("-")


def build(output: Path, model: Model = None, server_image=None, split=None,
          accept_license=None, say=print):
    """Write a bundle to `output`. Return (manifest, fingerprint)."""
    catalog = load_catalog()
    if output.exists() and any(output.iterdir()):
        raise PackError(f"{output} already exists and is not empty")
    # Work next to it and rename at the end, so a bundle is never half finished.
    finished, output = output, output.with_name(output.name + ".unfinished")
    if output.exists():
        shutil.rmtree(output)
    files = output / "files"
    licenses = files / "LICENSES"
    licenses.mkdir(parents=True)
    components = []

    say("Agent")
    components.append(_add_npm_program(catalog["agent"], "opencode", files / "agent", licenses))
    components.append(_add_npm_program(catalog["search"], "rg", files / "agent", licenses))

    env = {"KIT_VERSION": __version__, "MODEL_FILE": "", "MODEL_NAME": "", "CHAT_TEMPLATE_KWARGS": ""}
    if model:
        say("Model server")
        components.append(_add_server(catalog, server_image, files, licenses))
        say("Model")
        component, first_file = _add_model(model, files / "model", licenses, accept_license)
        components.append(component)
        env.update(MODEL_FILE=first_file, MODEL_NAME=model.name)
        if model.chat_template_kwargs:
            env["CHAT_TEMPLATE_KWARGS"] = json.dumps(model.chat_template_kwargs)

    say("Writing the bundle")
    _add_kit(output, files, env)
    manifest = {"kit": "airgap-agent-kit", "version": __version__, "platform": "linux/amd64",
                "components": components}
    _write(files / "manifest.json", json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    _write(files / "INSTALLED.sha256", _checksums(files))
    if split:
        _split_large_files(files, split)
    _write(output / "SHA256SUMS", _checksums(output))
    if finished.exists():
        finished.rmdir()
    output.rename(finished)
    return manifest, hash_file(finished / "SHA256SUMS")


def _add_npm_program(entry, program, target: Path, licenses: Path):
    label = f"{entry['name']} {entry['version']}"
    archive = download(entry["url"], entry["digest"], label=label)
    target.mkdir(parents=True, exist_ok=True)
    _extract_one(archive, f"package/bin/{program}", target / program, 0o755)
    license_archive = archive
    if "license_url" in entry:
        license_archive = download(entry["license_url"], entry["license_digest"], label=f"{label} licence")
    _extract_one(license_archive, "package/LICENSE", licenses / f"{entry['name']}.txt")
    return {"name": entry["name"], "version": entry["version"], "license": entry["license"],
            "homepage": entry["homepage"], "source": entry["url"], "digest": entry["digest"]}


def _extract_one(archive, member, destination: Path, mode=0o644):
    with tarfile.open(archive) as tar, tar.extractfile(member) as source:
        with open(destination, "wb") as out:
            shutil.copyfileobj(source, out, 1 << 20)
    destination.chmod(mode)


def _add_server(catalog, image, files: Path, licenses: Path):
    entry = catalog["server"]
    facts = fetch_server(image or entry["image"], files / "server", licenses)
    shutil.copyfile(HERE / "notices" / "llama.cpp.txt", licenses / "llama.cpp.txt")
    return {"name": entry["name"], "version": facts["version"], "license": entry["license"],
            "homepage": entry["homepage"], "source": facts["image"], "digest": facts["digest"],
            "system_libraries": facts["libraries_from"]}


def _add_model(model: Model, target: Path, licenses: Path, accept_license):
    target.mkdir(parents=True)
    digests = {}
    if model.file:
        sources = [(model.file, model.file.name)]
        digest = "sha256:" + hash_file(model.file)
    else:
        registry = Registry(Reference.parse(model.reference))
        manifest, digest = registry.manifest()
        sources = []
        for layer in manifest["layers"]:
            name = layer.get("annotations", {}).get("org.cncf.model.filepath", "").rsplit("/", 1)[-1]
            if layer["mediaType"].startswith(DOCUMENTS) and name.upper().startswith("LICENSE"):
                shutil.copyfile(registry.blob(layer, "model licence"), licenses / f"{model.name}.txt")
            # mmproj files add image input, which a coding agent does not use
            if (layer["mediaType"].startswith(WEIGHTS) and name.endswith(".gguf")
                    and not name.startswith("mmproj")):
                sources.append((registry.blob(layer, name), name))
        if not sources:
            raise PackError(f"{model.reference} has no GGUF model in it")
    sources.sort(key=lambda s: s[1])

    try:
        metadata = read_metadata(sources[0][0])
    except ValueError as e:
        raise PackError(str(e)) from e
    license_id = check_license(model, metadata, accept_license)
    text = licenses / f"{model.name}.txt"
    if not text.exists():
        _write(text, _model_notice(model, metadata, license_id))
        if license_id == "apache-2.0":
            shutil.copyfile(HERE / "notices" / "apache-2.0.txt", licenses / "apache-2.0.txt")

    needed = sum(Path(path).stat().st_size for path, _ in sources)
    if shutil.disk_usage(target).free < needed:
        raise PackError(f"not enough free space for the model ({human_size(needed)})")
    for path, name in sources:
        shutil.copyfile(path, target / name)
        digests[name] = "sha256:" + hash_file(target / name)
    return {"name": model.name, "version": metadata.get("general.name", ""), "license": license_id,
            "homepage": model.homepage or metadata.get("general.base_model.0.repo_url", ""),
            "source": model.reference or model.file.name, "digest": digest,
            "files": digests}, sources[0][1]


def check_license(model: Model, metadata, accepted):
    """Return the licence id, or refuse when it is one a person should read first."""
    found = str(metadata.get("general.license") or model.license or "unknown").lower()
    if found in PERMISSIVE or (accepted and accepted.lower() == found):
        return found
    link = metadata.get("general.license.link") or metadata.get("general.license.name") or ""
    raise PackError(
        f"the licence of this model is {found!r}{f' ({link})' if link else ''}, not one of the "
        f"common permissive ones. Read it, then add --accept-license {found} if it allows your use")


def _model_notice(model, metadata, license_id):
    lines = [f"Model: {metadata.get('general.name', model.name)}",
             f"Licence, as stated in the model file: {license_id}"]
    for key in ("general.license.link", "general.organization", "general.base_model.0.organization",
                "general.base_model.0.repo_url", "general.quantized_by", "general.repo_url"):
        if metadata.get(key):
            lines.append(f"{key}: {metadata[key]}")
    return "\n".join(lines) + "\n"


def _add_kit(output: Path, files: Path, env):
    kit = files / "kit"
    kit.mkdir()
    for name in ("egress.py", "scripted_model.py", "prompt.md"):
        shutil.copyfile(HERE / "bundle" / name, kit / name)
    for name, target in (("airgap-agent", files), ("install.sh", output)):
        shutil.copyfile(HERE / "bundle" / name, target / name)
        (target / name).chmod(0o755)
    shutil.copyfile(HERE / "bundle" / "README.txt", output / "README.txt")
    _write(kit / "bundle.env", "".join(f"{k}={shlex.quote(v)}\n" for k, v in env.items()))


def _split_large_files(root: Path, limit):
    """Cut files over `limit` bytes into numbered parts, for FAT32 and similar media."""
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        if path.stat().st_size <= limit:
            continue
        with open(path, "rb") as source:
            number, done = 0, False
            while not done:
                part = path.with_name(f"{path.name}.part-{number:03d}")
                left = limit
                with open(part, "wb") as out:
                    while left and (block := source.read(min(1 << 20, left))):
                        out.write(block)
                        left -= len(block)
                done = left > 0
                if part.stat().st_size == 0:
                    part.unlink()
                number += 1
        path.unlink()


def _checksums(root: Path):
    """A `sha256sum -c` list of every file under `root`, in a stable order."""
    lines = [f"{hash_file(p)}  {p.relative_to(root).as_posix()}\n"
             for p in sorted(root.rglob("*")) if p.is_file()]
    return "".join(lines)


def _write(path: Path, text):
    path.write_bytes(text.encode("utf-8"))


def verify(bundle: Path):
    """Check a bundle against its own checksum list. Return a list of problems."""
    sums = bundle / "SHA256SUMS"
    if not sums.is_file():
        raise PackError(f"{bundle} is not a bundle: it has no SHA256SUMS")
    problems, listed = [], set()
    for line in sums.read_text().splitlines():
        expected, _, name = line.partition("  ")
        listed.add(name)
        path = bundle / name
        if not path.is_file():
            problems.append(f"missing: {name}")
        elif hash_file(path) != expected:
            problems.append(f"changed: {name}")
    for path in sorted(bundle.rglob("*")):
        name = path.relative_to(bundle).as_posix()
        if path.is_file() and name != "SHA256SUMS" and name not in listed:
            problems.append(f"not on the list: {name}")
    return problems
