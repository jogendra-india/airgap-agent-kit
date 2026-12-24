"""Command line of the packing side."""

import argparse
import json
import re
import sys
from pathlib import Path

from . import __version__
from .bundle import egress
from .fetch import FetchError, hash_file, human_size
from .pack import PackError, build, choose_model, load_catalog, verify

UNITS = {"": 1, "k": 10**3, "m": 10**6, "g": 10**9}


def parse_size(text):
    match = re.fullmatch(r"(\d+)([kmg]?)b?", text.lower())
    if not match or int(match[1]) == 0:
        raise argparse.ArgumentTypeError(f"not a size: {text} (try 3900M)")
    return int(match[1]) * UNITS[match[2]]


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="airgap-kit",
        description="Pack a coding agent, an open model and everything they need into one "
                    "directory that installs on a Linux machine with no internet.")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    pack = commands.add_parser("pack", help="download, check and pack a bundle")
    pack.add_argument("-o", "--output", default="airgap-agent-bundle", metavar="DIR",
                      help="where to write the bundle (default: %(default)s)")
    source = pack.add_mutually_exclusive_group()
    source.add_argument("-m", "--model", metavar="NAME",
                        help="a name from `airgap-kit models`, or a registry reference such as ai/gpt-oss:20b")
    source.add_argument("--gguf", metavar="FILE", help="use a GGUF model file you already have")
    source.add_argument("--no-model", action="store_true",
                        help="pack the agent only, for a site that already runs an OpenAI-compatible server")
    pack.add_argument("--split", type=parse_size, metavar="SIZE",
                      help="cut files larger than this, for example 3900M for a FAT32 drive")
    pack.add_argument("--server-image", metavar="IMAGE",
                      help="take llama-server from another image, such as ghcr.io/ggml-org/llama.cpp:server")
    pack.add_argument("--accept-license", metavar="ID",
                      help="accept a model licence outside the common permissive ones, after reading it")

    commands.add_parser("models", help="list the models this kit knows by name")
    inspect = commands.add_parser("inspect", help="check a bundle and show what is in it")
    inspect.add_argument("bundle", metavar="DIR")
    watch = commands.add_parser(
        "watch", help="run any command with no network and list every host it tried to reach")
    watch.add_argument("rest", nargs=argparse.REMAINDER, metavar="-- command ...")

    args = parser.parse_args(argv)
    try:
        return globals()["_" + args.command](args)
    except (PackError, FetchError, ValueError) as e:
        print(f"airgap-kit: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nStopped. Run the same command again to resume the download.", file=sys.stderr)
        return 130


def _models(args):
    catalog = load_catalog()
    print(f"{'NAME':<17} {'DOWNLOAD':>9}  {'LICENCE':<11} NOTE")
    for name, model in catalog["models"].items():
        print(f"{name:<17} {human_size(model['size']):>9}  {model['license']:<11} {model['note']}")
    print("\nAny other GGUF model: --gguf FILE, or --model with a registry reference (hub.docker.com/u/ai).")
    return 0


def _pack(args):
    catalog = load_catalog()
    model = None if args.no_model else choose_model(catalog, args.model, args.gguf)
    output = Path(args.output)
    plan = [catalog["agent"], catalog["search"]] + ([] if model is None else [catalog["server"]])
    rows = [(p["name"], p["license"], p["homepage"]) for p in plan]
    if model:
        rows.append((model.name, model.license or "read from the file",
                     model.homepage or model.reference or str(model.file)))
    print("This bundle will contain:")
    for name, license_id, homepage in rows:
        print(f"  {name:<17} {license_id:<18} {homepage}")
    print()
    manifest, fingerprint = build(output, model, args.server_image, args.split, args.accept_license)
    size = sum(p.stat().st_size for p in output.rglob("*") if p.is_file())
    print(f"""
Bundle ready: {output} ({human_size(size)})
Fingerprint:  {fingerprint}

Copy the whole directory to the offline machine, then run there:
  ./install.sh --expect {fingerprint}""")
    return 0


def _inspect(args):
    bundle = Path(args.bundle)
    problems = verify(bundle)
    manifest = json.loads((bundle / "files" / "manifest.json").read_text())
    print(f"Made with airgap-agent-kit {manifest['version']} for {manifest['platform']}\n")
    for c in manifest["components"]:
        print(f"{c['name']}  {c['version']}\n  licence  {c['license']}\n  source   {c['source']}\n  digest   {c['digest']}")
        for package, version in c.get("system_libraries", {}).items():
            print(f"  library  {package} {version}")
    print(f"\nFingerprint: {hash_file(bundle / 'SHA256SUMS')}")
    if problems:
        print("\nThis bundle is damaged:\n  " + "\n  ".join(problems))
        return 1
    print("Every file matches the checksum list.")
    return 0


def _watch(args):
    return egress.main(args.rest)
