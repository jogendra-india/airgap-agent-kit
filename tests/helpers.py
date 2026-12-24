"""Small stand-ins for the real downloads, built on the spot."""

import hashlib
import http.server
import io
import json
import struct
import tarfile
import threading


def gguf(metadata, padding=0):
    def string(s):
        return struct.pack("<Q", len(s.encode())) + s.encode()

    body = b"GGUF" + struct.pack("<IQQ", 3, 0, len(metadata))
    for key, value in metadata.items():
        body += string(key)
        if isinstance(value, str):
            body += struct.pack("<I", 8) + string(value)
        elif isinstance(value, list):
            body += struct.pack("<IIQ", 9, 8, len(value)) + b"".join(map(string, value))
        else:
            body += struct.pack("<II", 4, value)
    return body + b"\0" * padding


def layer(path, files=(), links=()):
    """Write a gzipped tar layer. `files` is {path: bytes}, `links` is {path: target}."""
    with tarfile.open(path, "w:gz") as tar:
        for name, data in dict(files).items():
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o755
            tar.addfile(info, io.BytesIO(data))
        for name, target in dict(links).items():
            info = tarfile.TarInfo(name)
            info.type, info.linkname = tarfile.SYMTYPE, target
            tar.addfile(info)
    return path


def sha256(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


class FakeRegistry:
    """A registry on loopback that asks for a token and supports resuming."""

    def __init__(self):
        self.blobs, self.manifests, self.requests, self.cut_next_blob = {}, {}, [], None
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                outer.requests.append((self.path, self.headers.get("Range")))
                if self.path.startswith("/token"):
                    return self.answer(200, b'{"token": "let-me-in"}')
                if self.headers.get("Authorization") != "Bearer let-me-in":
                    return self.answer(401, b"", {"WWW-Authenticate":
                                                  f'Bearer realm="{outer.url}/token",service="test"'})
                kind, _, name = self.path.rpartition("/")
                store = outer.manifests if kind.endswith("manifests") else outer.blobs
                if name not in store:
                    return self.answer(404, b"")
                data, start = store[name], 0
                if self.headers.get("Range"):
                    start = int(self.headers["Range"][6:-1])
                cut, outer.cut_next_blob = (outer.cut_next_blob, None) if store is outer.blobs else (None, outer.cut_next_blob)
                self.answer(206 if start else 200, data[start:], cut=cut)

            def answer(self, status, data, headers=None, cut=None):
                self.send_response(status)
                for key, value in (headers or {}).items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data[:cut])

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.host = f"127.0.0.1:{self.server.server_address[1]}"
        self.url = f"http://{self.host}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def add_model(self, tag, files, license_text=None):
        layers = []
        for name, data in files.items():
            layers.append(self._blob(data, "application/vnd.cncf.model.weight.v1.raw", name))
        if license_text:
            layers.append(self._blob(license_text, "application/vnd.cncf.model.doc.v1.raw", "LICENSE"))
        body = json.dumps({"schemaVersion": 2, "layers": layers}).encode()
        self.manifests[tag] = self.manifests[sha256(body)] = body
        return f"{self.host}/models/test:{tag}"

    def _blob(self, data, media_type, name):
        self.blobs[sha256(data)] = data
        return {"mediaType": media_type, "digest": sha256(data), "size": len(data),
                "annotations": {"org.cncf.model.filepath": name}}

    def close(self):
        self.server.shutdown()
        self.server.server_close()
