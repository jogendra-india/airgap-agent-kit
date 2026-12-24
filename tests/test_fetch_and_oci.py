import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from airgap_agent_kit import fetch
from airgap_agent_kit.fetch import FetchError
from airgap_agent_kit.oci import ImageFiles, Reference, Registry

from .helpers import FakeRegistry, layer, sha256


class ReferenceTest(unittest.TestCase):
    def test_parse(self):
        cases = {
            "ai/qwen3.5:4b": ("docker.io", "ai/qwen3.5", "4b", ""),
            "ubuntu": ("docker.io", "library/ubuntu", "latest", ""),
            "ghcr.io/a/b/c:x@sha256:12": ("ghcr.io", "a/b/c", "x", "sha256:12"),
            "localhost:5000/a": ("localhost:5000", "a", "latest", ""),
        }
        for text, expected in cases.items():
            with self.subTest(text):
                ref = Reference.parse(text)
                self.assertEqual((ref.registry, ref.repository, ref.tag, ref.digest), expected)

    def test_rejects_nonsense(self):
        with self.assertRaises(ValueError):
            Reference.parse("Not A Reference")


class DownloadTest(unittest.TestCase):
    def setUp(self):
        self.registry = FakeRegistry()
        self.addCleanup(self.registry.close)
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        for patch in (mock.patch.dict(os.environ, {"AIRGAP_KIT_CACHE": scratch.name}),
                      mock.patch.object(fetch.time, "sleep"), mock.patch.object(fetch, "_say")):
            patch.start()
            self.addCleanup(patch.stop)
        self.data = os.urandom(3_000_000)
        self.ref = Reference.parse(self.registry.add_model("v1", {"m.gguf": self.data}))

    def blob(self):
        registry = Registry(self.ref)
        manifest, _ = registry.manifest()
        return registry.blob(manifest["layers"][0], "blob")

    def test_token_download_and_cache(self):
        self.assertEqual(self.blob().read_bytes(), self.data)
        before = len([r for r in self.registry.requests if "/blobs/" in r[0]])
        self.blob()
        after = len([r for r in self.registry.requests if "/blobs/" in r[0]])
        self.assertEqual(before, after, "the second call should come from the cache")

    def test_resumes_a_broken_download(self):
        self.registry.cut_next_blob = 1_000_000
        self.assertEqual(self.blob().read_bytes(), self.data)
        ranges = [r[1] for r in self.registry.requests if "/blobs/" in r[0]]
        self.assertEqual(ranges, [None, "bytes=1000000-"])

    def test_rejects_changed_content(self):
        self.registry.blobs[sha256(self.data)] = b"x" + self.data[1:]
        with self.assertRaisesRegex(FetchError, "checksum mismatch"):
            self.blob()
        self.assertEqual(list(Path(os.environ["AIRGAP_KIT_CACHE"]).iterdir()), [])

    def test_rejects_changed_manifest(self):
        _, digest = Registry(self.ref).manifest()
        self.registry.manifests[digest] = b"{}"
        with self.assertRaisesRegex(FetchError, "wrong digest"):
            Registry(Reference.parse(f"{self.ref}@{digest}")).manifest()


class ImageFilesTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.dir = Path(scratch.name)

    def test_layers_links_and_deletions(self):
        lower = layer(self.dir / "1", {"usr/lib/liba.so.1.2": b"old", "gone/x": b"x", "data/keep": b"k",
                                       "etc/old": b"o"},
                      {"usr/lib/liba.so.1": "liba.so.1.2", "lib": "usr/lib", "etc/abs": "/data/keep"})
        upper = layer(self.dir / "2", {"usr/lib/liba.so.1.2": b"new", ".wh.gone": b"", "etc/.wh.old": b""})
        files = ImageFiles([lower, upper])
        self.assertEqual(files.resolve("lib/liba.so.1"), "usr/lib/liba.so.1.2")
        self.assertEqual(files.resolve("etc/abs"), "data/keep")
        self.assertIsNone(files.resolve("gone/x"))
        self.assertIsNone(files.resolve("etc/old"))
        files.extract({"lib/liba.so.1": self.dir / "out"})
        self.assertEqual((self.dir / "out").read_bytes(), b"new")

    def test_a_link_loop_ends(self):
        files = ImageFiles([layer(self.dir / "1", {}, {"a": "b", "b": "a"})])
        self.assertIsNone(files.resolve("a"))


if __name__ == "__main__":
    unittest.main()
