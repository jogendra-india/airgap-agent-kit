"""Read the metadata at the front of a GGUF model file."""

import struct

_SCALARS = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i", 6: "f", 7: "?", 10: "Q", 11: "q", 12: "d"}
_STRING, _ARRAY = 8, 9


def read_metadata(path):
    """Return the metadata as a dict. Arrays (vocabularies, mostly) are skipped."""
    with open(path, "rb") as f:
        def number(code):
            size = struct.calcsize("<" + code)
            data = f.read(size)
            if len(data) < size:
                raise ValueError(f"{path} ends in the middle of its header")
            return struct.unpack("<" + code, data)[0]

        def string():
            return f.read(number("Q")).decode("utf-8", "replace")

        def value(kind):
            if kind == _STRING:
                return string()
            if kind != _ARRAY:
                if kind not in _SCALARS:
                    raise ValueError(f"{path} has a metadata type this kit does not know: {kind}")
                return number(_SCALARS[kind])
            item, count = number("I"), number("Q")
            if item in _SCALARS:
                f.seek(count * struct.calcsize("<" + _SCALARS[item]), 1)
            else:
                for _ in range(count):
                    value(item)
            return None

        if f.read(4) != b"GGUF":
            raise ValueError(f"{path} is not a GGUF model file")
        if number("I") < 2:
            raise ValueError(f"{path} uses GGUF version 1, which llama.cpp no longer reads")
        number("Q")  # tensor count
        metadata = {}
        for _ in range(number("Q")):
            key = string()
            item = value(number("I"))
            if item is not None:
                metadata[key] = item
        return metadata
