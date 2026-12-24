"""Just enough ELF to find out which shared libraries a program needs."""

import struct

PT_LOAD, PT_DYNAMIC, PT_INTERP = 1, 2, 3
DT_NEEDED, DT_STRTAB = 1, 5


def read_needs(path):
    """Return (needed library names, interpreter or None) for a 64-bit ELF file."""
    with open(path, "rb") as f:
        header = f.read(64)
        if header[:4] != b"\x7fELF" or header[4] != 2 or header[5] != 1:
            raise ValueError(f"{path} is not a 64-bit little-endian ELF file")
        table_offset = struct.unpack_from("<Q", header, 32)[0]
        entry_size, count = struct.unpack_from("<HH", header, 54)
        f.seek(table_offset)
        table = f.read(entry_size * count)
        segments = []
        for i in range(count):
            kind, _, offset, vaddr, _, size = struct.unpack_from("<IIQQQQ", table, i * entry_size)
            segments.append((kind, offset, vaddr, size))

        interpreter, dynamic = None, b""
        for kind, offset, _, size in segments:
            f.seek(offset)
            if kind == PT_INTERP:
                interpreter = f.read(size).rstrip(b"\0").decode()
            elif kind == PT_DYNAMIC:
                dynamic = f.read(size)

        needed_offsets, strings_vaddr = [], None
        for tag, value in struct.iter_unpack("<QQ", dynamic[: len(dynamic) // 16 * 16]):
            if tag == 0:
                break
            if tag == DT_NEEDED:
                needed_offsets.append(value)
            elif tag == DT_STRTAB:
                strings_vaddr = value
        if strings_vaddr is None:
            return [], interpreter
        for kind, offset, vaddr, size in segments:
            if kind == PT_LOAD and vaddr <= strings_vaddr < vaddr + size:
                strings = strings_vaddr - vaddr + offset
                break
        else:
            raise ValueError(f"{path}: the string table is not in any segment")
        names = []
        for value in needed_offsets:
            f.seek(strings + value)
            names.append(f.read(256).split(b"\0", 1)[0].decode())
        return names, interpreter
