# SPDX-License-Identifier: Apache-2.0
"""Addresses of data symbols from an ELF file, 32 or 64 bit, either byte order, without an external tool."""

from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path

_ET_DYN = 3
_SHT_SYMTAB = 2
_SHT_NOTE = 7
_SHF_ALLOC = 2
_NT_GNU_BUILD_ID = 3
_STT_OBJECT = 1


@dataclass(frozen=True)
class Image:
    """One program or firmware image. A position independent program adds its load base to every address."""

    path: Path
    pie: bool
    little: bool
    symbols: dict[str, set[tuple[int, int]]]
    build_id: tuple[int, bytes] | None = None  # (address, bytes) of a GNU build identifier that is loaded with the program

    def lookup(self, name: str) -> tuple[int, int]:
        """(address, size) of a data symbol; a name with none or several places is an error."""
        places = self.symbols.get(name)
        if not places:
            raise ValueError(f"{self.path.name} has no data symbol {name!r}")
        if len(places) > 1:
            raise ValueError(f"{self.path.name} has {len(places)} data symbols {name!r}: the name is not unique")
        return next(iter(places))


def read(path: str | Path) -> Image:
    path = Path(path)
    data = path.read_bytes()
    if data[:4] != b"\x7fELF":
        raise ValueError(f"{path} is not an ELF file")
    wide, little = data[4] == 2, data[5] == 1
    order = "<" if little else ">"
    head = struct.unpack_from(order + ("HHIQQQIHHHHHH" if wide else "HHIIIIIHHHHHH"), data, 16)
    kind, table, entry_size, count = head[0], head[5], head[10], head[11]
    layout = order + ("IIQQQQIIQQ" if wide else "IIIIIIIIII")
    sections = [struct.unpack_from(layout, data, table + index * entry_size) for index in range(count)]
    symbols: dict[str, set[tuple[int, int]]] = {}
    for section in sections:
        if section[1] == _SHT_SYMTAB:
            _symbols(data, order, wide, section, sections[section[6]][4], symbols)
    build_id = None
    for section in sections:
        _name, kind_of, flags, address, offset, size = section[:6]
        if kind_of == _SHT_NOTE and flags & _SHF_ALLOC:
            build_id = build_id or _build_id(data[offset:offset + size], order, address)
    return Image(path, kind == _ET_DYN, little, symbols, build_id)


def _build_id(notes: bytes, order: str, address: int) -> tuple[int, bytes] | None:
    at = 0
    while at + 12 <= len(notes):
        name_size, size, kind = struct.unpack_from(order + "III", notes, at)
        value = at + 12 + (name_size + 3 & ~3)
        if kind == _NT_GNU_BUILD_ID and notes[at + 12:at + 12 + name_size] == b"GNU\0" and size:
            return address + value, notes[value:value + size]
        at = value + (size + 3 & ~3)
    return None


def _symbols(data: bytes, order: str, wide: bool, section: tuple, names: int,
             found: dict[str, set[tuple[int, int]]]) -> None:
    offset, size, entry = section[4], section[5], section[9]
    for at in range(offset, offset + size, entry):
        if wide:
            name, info, _other, index, value, length = struct.unpack_from(order + "IBBHQQ", data, at)
        else:
            name, value, length, info, _other, index = struct.unpack_from(order + "IIIBBH", data, at)
        if info & 0xF != _STT_OBJECT or index == 0 or not length:
            continue
        text = data[names + name:data.index(b"\0", names + name)].decode(errors="replace")
        found.setdefault(text, set()).add((value, length))
