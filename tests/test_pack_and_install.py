"""Packs and installs a real bundle layout with tiny stand-in programs.

The agent, search tool and server here are shell scripts, so the whole path
from `pack` to `uninstall` runs in seconds and needs no network.
`tests/full_check.sh` does the same with the real programs and a real model.
"""

import contextlib
import io
import os
import platform
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from airgap_agent_kit import cli, fetch, pack
from airgap_agent_kit.gguf import read_metadata

from .helpers import FakeRegistry, gguf, layer

AGENT = b"""#!/bin/sh
[ "$1" != --version ] || { echo 0.0.0; exit; }
echo "agent got: $*"
echo "config: $(cat "$OPENCODE_CONFIG")"
command -v rg
"""


def run(command, env=None, **kwargs):
    return subprocess.run([str(c) for c in command], capture_output=True, text=True, env=env, timeout=60, **kwargs)


class PackCase(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.dir = Path(scratch.name)
        self.registry = FakeRegistry()
        self.addCleanup(self.registry.close)
        self.model = gguf({"general.name": "Tiny", "general.license": "apache-2.0"}, padding=5000)
        self.reference = self.registry.add_model("ok", {"tiny.gguf": self.model, "mmproj-F16.gguf": b"x"})

        archives = self.dir / "archives"
        archives.mkdir()
        programs = {"opencode": AGENT, "rg": b"#!/bin/sh\necho fake rg\n"}
        self.archives = {}
        for name, body in programs.items():
            self.archives[name] = layer(archives / name, {f"package/bin/{name}": body, "package/LICENSE": b"MIT"})

        def fake_download(url, digest, headers=None, label=None):
            if "registry.npmjs.org" in url:
                return self.archives["rg" if "ripgrep" in url else "opencode"]
            return real_download(url, digest, headers=headers, label=label)

        def fake_server(image, target, licenses):
            target.mkdir()
            for name in ("ld.so", "llama-server"):
                (target / name).write_text("#!/bin/sh\nexit 0\n")
            return {"image": image, "digest": "sha256:0", "version": "test", "libraries_from": {}}

        from airgap_agent_kit import oci
        real_download = fetch.download
        for patch in (mock.patch.dict(os.environ, {"AIRGAP_KIT_CACHE": str(self.dir / "cache")}),
                      mock.patch.object(pack, "download", fake_download),
                      mock.patch.object(oci, "download", real_download),
                      mock.patch.object(pack, "fetch_server", fake_server),
                      mock.patch.object(fetch, "_say")):
            patch.start()
            self.addCleanup(patch.stop)

    def pack(self, *options, name="bundle"):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            status = cli.main(["pack", "-o", str(self.dir / name), *map(str, options)])
        return status, out.getvalue()


class PackTest(PackCase):
    def test_same_inputs_give_the_same_fingerprint(self):
        _, first = self.pack("-m", self.reference, name="one")
        _, second = self.pack("-m", self.reference, name="two")
        fingerprint = first.split("--expect ")[1]
        self.assertEqual(fingerprint, second.split("--expect ")[1])
        self.assertRegex(fingerprint, r"^[0-9a-f]{64}\n$")

    def test_bundle_lists_what_is_inside(self):
        self.pack("-m", self.reference)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["inspect", str(self.dir / "bundle")]), 0)
        for text in ("opencode", "ripgrep", "llama.cpp", "apache-2.0", self.reference):
            self.assertIn(text, out.getvalue())
        self.assertFalse(list((self.dir / "bundle").rglob("mmproj*")))

    def test_inspect_finds_damage(self):
        self.pack("-m", self.reference)
        bundle = self.dir / "bundle"
        (bundle / "files/agent/rg").write_text("changed")
        (bundle / "files/extra").write_text("added")
        (bundle / "README.txt").unlink()
        self.assertEqual(pack.verify(bundle), ["missing: README.txt", "changed: files/agent/rg",
                                               "not on the list: files/extra"])

    def test_unusual_licence_needs_a_decision(self):
        path = self.dir / "own.gguf"
        path.write_bytes(gguf({"general.license": "other", "general.license.name": "special-terms"}))
        status, out = self.pack("--gguf", path)
        self.assertEqual(status, 1)
        self.assertIn("special-terms", out)
        self.assertEqual(self.pack("--gguf", path, "--accept-license", "other", name="b2")[0], 0)

    def test_model_without_a_licence_is_refused(self):
        path = self.dir / "own.gguf"
        path.write_bytes(gguf({"general.name": "x"}))
        self.assertIn("'unknown'", self.pack("--gguf", path)[1])

    def test_not_a_model(self):
        path = self.dir / "own.gguf"
        path.write_bytes(b"PK\3\4")
        self.assertIn("not a GGUF", self.pack("--gguf", path)[1])

    def test_does_not_overwrite(self):
        (self.dir / "bundle").mkdir()
        (self.dir / "bundle/mine").write_text("x")
        self.assertIn("not empty", self.pack("-m", self.reference)[1])

    def test_can_run_again_after_a_failure(self):
        with mock.patch.object(pack, "_checksums", side_effect=fetch.FetchError("connection lost")):
            self.assertEqual(self.pack("-m", self.reference)[0], 1)
        self.assertFalse((self.dir / "bundle").exists())
        self.assertEqual(self.pack("-m", self.reference)[0], 0)
        self.assertEqual(pack.verify(self.dir / "bundle"), [])

    def test_metadata_skips_arrays(self):
        path = self.dir / "m.gguf"
        path.write_bytes(gguf({"tokens": ["a", "bc"], "n": 7, "after": "x"}))
        self.assertEqual(read_metadata(path), {"n": 7, "after": "x"})

    def test_sizes(self):
        self.assertEqual(cli.parse_size("3900M"), 3_900_000_000)
        self.assertEqual(cli.parse_size("4gb"), 4_000_000_000)


@unittest.skipUnless(platform.system() == "Linux" and platform.machine() == "x86_64", "installs on Linux x86_64 only")
class InstallTest(PackCase):
    def setUp(self):
        super().setUp()
        self.home = self.dir / "home"
        self.home.mkdir()
        self.env = {"HOME": str(self.home), "PATH": os.environ["PATH"]}

    def install(self, *options, bundle="bundle"):
        return run([self.dir / bundle / "install.sh", "--prefix", self.dir / "app dir", "--bin", self.home / "bin", *options],
                   env=self.env)

    def test_install_run_uninstall(self):
        _, out = self.pack("--no-model")
        fingerprint = out.split("--expect ")[1].strip()
        result = self.install("--expect", fingerprint, "--endpoint", "http://10.0.0.5:8000/v1",
                              "--endpoint-model", 'odd "name"')
        self.assertEqual(result.returncode, 0, result.stderr)
        result = run([self.home / "bin/airgap-agent", "run", "fix it"], env=self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("agent got: run fix it", result.stdout)
        self.assertIn("http://10.0.0.5:8000/v1", result.stdout)
        self.assertIn(r'"id": "odd \"name\""', result.stdout)
        self.assertIn(str(self.dir / "app dir/agent/rg"), result.stdout)
        self.assertEqual((self.home / ".config/opencode/.npmrc").read_text(), "offline=true\n")
        result = run([self.home / "bin/airgap-agent", "uninstall"], env=self.env, stdin=subprocess.DEVNULL)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.dir / "app dir").exists())
        self.assertFalse((self.home / "bin/airgap-agent").is_symlink())

    def test_split_files_are_joined(self):
        self.pack("-m", self.reference, "--split", "2k")
        self.assertEqual(len(list((self.dir / "bundle/files/model").iterdir())), 3)
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.dir / "app dir/model/tiny.gguf").read_bytes(), self.model)

    def test_refuses_a_damaged_bundle(self):
        self.pack("-m", self.reference)
        with open(self.dir / "bundle/files/model/tiny.gguf", "r+b") as f:
            f.seek(2000)
            f.write(b"!")
        result = self.install()
        self.assertEqual(result.returncode, 1)
        self.assertIn("damaged", result.stderr)
        self.assertFalse((self.dir / "app dir").exists())

    def test_refuses_an_unexpected_bundle(self):
        self.pack("-m", self.reference)
        result = self.install("--expect", "0" * 64)
        self.assertEqual(result.returncode, 1)
        self.assertIn("not the bundle you expected", result.stderr)

    def test_never_replaces_an_unrelated_directory(self):
        self.pack("--no-model")
        (self.dir / "app dir").mkdir()
        (self.dir / "app dir/work").write_text("mine")
        self.assertEqual(self.install().returncode, 1)
        self.assertEqual((self.dir / "app dir/work").read_text(), "mine")

    def test_works_when_the_drive_loses_permissions(self):
        self.pack("--no-model")
        for path in (self.dir / "bundle").rglob("*"):
            if path.is_file():
                path.chmod(0o644)
        result = run(["bash", self.dir / "bundle/install.sh", "--prefix", self.dir / "app", "--bin", self.home / "bin"],
                     env=self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(run([self.home / "bin/airgap-agent", "help"], env=self.env).returncode, 0)


if __name__ == "__main__":
    unittest.main()
