"""A read-only reader of Compound File Binary files (OLE2, "structured storage"): the container of Outlook
.msg items (ADR 0010). Standard library only; it reads the bytes it is given and nothing else.

Only what reading a .msg needs: the header, the FAT and its DIFAT, the mini FAT and mini stream, and the
directory tree (storages and streams by name). Every chain is bounded, so a damaged file raises CFBError
instead of looping.
"""

import struct

MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
ENDOFCHAIN, FREESECT, FATSECT, DIFSECT = 0xFFFFFFFE, 0xFFFFFFFF, 0xFFFFFFFD, 0xFFFFFFFC
NOSTREAM = 0xFFFFFFFF
STORAGE, STREAM, ROOT = 1, 2, 5


class CFBError(ValueError):
    pass


class Entry:
    __slots__ = ("sid", "name", "type", "left", "right", "child", "start", "size")

    def __init__(self, sid, raw, v3):
        n = struct.unpack_from("<H", raw, 0x40)[0]
        self.sid = sid
        self.name = raw[:max(0, min(n, 64) - 2)].decode("utf-16-le", "replace")
        self.type = raw[0x42]
        self.left, self.right, self.child = struct.unpack_from("<III", raw, 0x44)
        self.start = struct.unpack_from("<I", raw, 0x74)[0]
        self.size = struct.unpack_from("<Q", raw, 0x78)[0]
        if v3:
            self.size &= 0xFFFFFFFF      # version 3 files may leave garbage in the high half


def is_cfb(data):
    return data[:8] == MAGIC


class CompoundFile:
    """A compound file read from bytes. storage(entry) lists children by name; read(entry) returns a stream."""

    def __init__(self, data):
        if len(data) < 512 or not is_cfb(data):
            raise CFBError("not a compound file")
        self.data = data
        major, = struct.unpack_from("<H", data, 0x1A)
        shift, mshift = struct.unpack_from("<HH", data, 0x1E)
        if shift not in (9, 12) or mshift != 6:
            raise CFBError("unexpected sector sizes")
        self.ss = 1 << shift
        self.mss = 1 << mshift
        self.v3 = major == 3
        (n_fat, first_dir, _, self.cutoff, first_mfat, n_mfat, first_difat, n_difat) = \
            struct.unpack_from("<IIIIIIII", data, 0x2C)
        self.max_sectors = (len(data) + self.ss - 1) // self.ss
        # The FAT: its sectors are listed by the header's DIFAT and then by DIFAT sectors.
        fat_sectors = [s for s in struct.unpack_from("<109I", data, 0x4C) if s < FATSECT]
        s, seen = first_difat, 0
        per = self.ss // 4 - 1
        while s < FATSECT and seen <= n_difat:
            vals = struct.unpack_from("<%dI" % (per + 1), self._sector(s))
            fat_sectors += [v for v in vals[:per] if v < FATSECT]
            s = vals[per]
            seen += 1
        fat = b"".join(self._sector(x) for x in fat_sectors[:max(n_fat, len(fat_sectors))])
        self.fat = struct.unpack("<%dI" % (len(fat) // 4), fat)
        dir_bytes = self._chain(first_dir)
        self.entries = [Entry(i, dir_bytes[i * 128:(i + 1) * 128], self.v3) for i in range(len(dir_bytes) // 128)]
        if not self.entries or self.entries[0].type != ROOT:
            raise CFBError("no root entry")
        self.root = self.entries[0]
        mfat = self._chain(first_mfat) if first_mfat < FATSECT else b""
        self.mfat = struct.unpack("<%dI" % (len(mfat) // 4), mfat)
        self._mini = None

    def _sector(self, s):
        off = (s + 1) * self.ss
        if s >= self.max_sectors or off >= len(self.data):
            raise CFBError("sector %d out of the file" % s)
        return self.data[off:off + self.ss]

    def _chain(self, start, size=None):
        out, s, n = [], start, 0
        while s < FATSECT:
            if n > self.max_sectors or s >= len(self.fat):
                raise CFBError("broken sector chain")
            out.append(self._sector(s))
            s = self.fat[s]
            n += 1
        data = b"".join(out)
        return data if size is None else data[:size]

    def _mini_stream(self):
        if self._mini is None:
            self._mini = self._chain(self.root.start, self.root.size) if self.root.start < FATSECT else b""
        return self._mini

    def read(self, entry):
        """The bytes of a stream."""
        if entry.type != STREAM:
            raise CFBError("%s is not a stream" % entry.name)
        if entry.size == 0:
            return b""
        if entry.size >= self.cutoff:
            return self._chain(entry.start, entry.size)
        mini = self._mini_stream()
        out, s, n = [], entry.start, 0
        limit = len(mini) // self.mss + 1
        while s < FATSECT:
            if n > limit or s >= len(self.mfat):
                raise CFBError("broken mini stream chain")
            out.append(mini[s * self.mss:(s + 1) * self.mss])
            s = self.mfat[s]
            n += 1
        return b"".join(out)[:entry.size]

    def children(self, entry=None):
        """{name: Entry} of the storages and streams inside a storage (the root by default)."""
        entry = entry or self.root
        out, stack, seen = {}, [entry.child], set()
        while stack:
            sid = stack.pop()
            if sid == NOSTREAM or sid >= len(self.entries) or sid in seen:
                continue
            seen.add(sid)
            e = self.entries[sid]
            out[e.name] = e
            stack += [e.left, e.right]
        return out
