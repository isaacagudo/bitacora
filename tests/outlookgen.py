"""Synthetic Outlook Express .dbx folders and Outlook .msg items, built byte by byte as those programs lay them out.
No real mail: every name, address and text is made up.

dbx(messages) builds a .dbx mail folder (OE 5/6) whose index tree has a left child, entries with children and a
message whose text was never downloaded; msg(...) builds a .msg compound file with recipients, plain and HTML
bodies, attachments and an attached Outlook item. compound(tree) is the compound file writer underneath.
"""

import struct

# ---------------------------------------------------------------- Outlook Express .dbx
DBX_SIG = struct.pack("<4I", 0xFE12ADCF, 0x6F74FDC5, 0x11D1E366, 0xC0004E9A)
FOLDERS_SIG = struct.pack("<4I", 0xFE12ADCF, 0x6F74FDC6, 0x11D1E366, 0xC0004E9A)
HEADER = 0x24BC
UNIX_TO_FILETIME = 11644473600


def _filetime(t):
    return int((t + UNIX_TO_FILETIME) * 10 ** 7)


def dbx(messages, folders=False):
    """messages: list of (raw bytes or None for "never downloaded", received epoch, flags). Returns the file."""
    out = bytearray(HEADER)
    out[:16] = FOLDERS_SIG if folders else DBX_SIG

    def put(data):
        off = len(out)
        out.extend(data)
        return off

    def text(raw):
        chunks = [raw[i:i + 0x200] for i in range(0, len(raw), 0x200)] or [b""]
        first = len(out)
        for k, c in enumerate(chunks):
            off = len(out)
            nxt = off + 16 + 0x200 if k + 1 < len(chunks) else 0
            out.extend(struct.pack("<IIHHI", off, 0x200, len(c), 0, nxt) + c.ljust(0x200, b"\0"))
        return first

    infos = []
    for i, (raw, received, flags) in enumerate(messages):
        msg_off = text(raw) if raw is not None else 0
        # values: 0x00 index (direct), 0x01 flags (direct), 0x84 offset (direct), 0x12 received (in data area)
        data = struct.pack("<Q", _filetime(received))
        values = [(0x80 | 0x00, i + 1), (0x80 | 0x01, flags), (0x80 | 0x04, msg_off), (0x12, 0)]
        body = b"".join(struct.pack("<I", (v << 8) | t) for t, v in values) + data
        off = len(out)
        out.extend(struct.pack("<IIHBB", off, len(body), len(body) + 12, len(values), 0) + body)
        infos.append(off)

    # The index tree: a root with a left child holding the first message, two entries, the second of which has a
    # child holding the rest. Each node: self, ?, left, parent, ?, count, ?, left count, then 12-byte entries.
    def node(ptrs_children, left=0, left_count=0):
        off = len(out)
        n = len(ptrs_children)
        head = struct.pack("<IIII", off, 0, left, 0) + bytes([0, n]) + b"\0\0" + struct.pack("<i", left_count)
        out.extend(head + b"".join(struct.pack("<IIi", p, c, cc) for p, c, cc in ptrs_children))
        return off

    # Up to 51 entries per node, as Outlook Express writes them: the root's entries each carry a child node.
    root = 0
    if infos:
        first, rest = infos[:1], infos[1:]
        left = node([(first[0], 0, 0)])
        entries = []
        while rest:
            mid, tail, rest = rest[0], rest[1:51], rest[51:]
            entries.append((mid, node([(p, 0, 0) for p in tail]) if tail else 0, len(tail)))
        if len(entries) > 51:
            raise ValueError("more messages than this builder lays out")
        root = node(entries or [(first[0], 0, 0)], left if entries else 0, 1 if entries else 0)
    struct.pack_into("<I", out, 0xC4, len(infos))
    struct.pack_into("<I", out, 0xE4, root)
    return bytes(out)


# ---------------------------------------------------------------- compound files
SECTOR = 512
MINI = 64
CUTOFF = 4096
END, FREE, FATSECT = 0xFFFFFFFE, 0xFFFFFFFF, 0xFFFFFFFD


def compound(tree):
    """A version 3 compound file from {name: bytes | dict} (dict = storage). Streams under 4096 bytes go to the
    mini stream, as Outlook writes them."""
    entries = []     # [name, type, data, children ids]

    def add(name, value):
        i = len(entries)
        if isinstance(value, dict):
            entries.append([name, 1, None, []])
            for k in sorted(value):
                entries[i][3].append(add(k, value[k]))
        else:
            entries.append([name, 2, value, []])
        return i

    entries.append(["Root Entry", 5, None, []])
    for k in sorted(tree):
        entries[0][3].append(add(k, tree[k]))

    # mini stream
    mini, mini_fat, starts = bytearray(), [], {}
    for i, e in enumerate(entries):
        if e[1] == 2 and len(e[2]) < CUTOFF and e[2]:
            n = (len(e[2]) + MINI - 1) // MINI
            first = len(mini) // MINI
            starts[i] = first
            mini.extend(e[2].ljust(n * MINI, b"\0"))
            mini_fat += [first + k + 1 for k in range(n - 1)] + [END]
    sectors, fat = [], []

    def place(data):
        if not data:
            return END
        n = (len(data) + SECTOR - 1) // SECTOR
        first = len(sectors)
        for k in range(n):
            sectors.append(data[k * SECTOR:(k + 1) * SECTOR].ljust(SECTOR, b"\0"))
            fat.append(first + k + 1 if k + 1 < n else END)
        return first

    for i, e in enumerate(entries):
        if e[1] == 2 and len(e[2]) >= CUTOFF:
            starts[i] = place(e[2])
    mini_start = place(bytes(mini))
    mfat_bytes = b"".join(struct.pack("<I", x) for x in mini_fat)
    mfat_start = place(mfat_bytes) if mini_fat else END

    # directory: children of a storage as a chain of right siblings (all black, a valid degenerate tree)
    def dirent(i):
        name, typ, data, kids = entries[i]
        enc = name.encode("utf-16-le") + b"\0\0"
        child = kids[0] if kids else FREE
        right = FREE
        for parent in entries:
            if i in parent[3]:
                sib = parent[3]
                k = sib.index(i)
                right = sib[k + 1] if k + 1 < len(sib) else FREE
        if typ == 5:
            start, size = mini_start, len(mini)
        elif typ == 2:
            start, size = starts.get(i, END), len(data)
        else:
            start, size = 0, 0
        return (enc.ljust(64, b"\0") + struct.pack("<HBB", len(enc), typ, 1) +
                struct.pack("<III", FREE, right, child) + b"\0" * 16 + b"\0" * 4 + b"\0" * 16 +
                struct.pack("<IQ", start, size))

    dir_bytes = b"".join(dirent(i) for i in range(len(entries)))
    dir_bytes += b"\0" * ((-len(dir_bytes)) % SECTOR)
    dir_start = place(dir_bytes)
    # FAT sectors (enough to cover themselves)
    n_fat = 1
    while (len(sectors) + n_fat) > n_fat * (SECTOR // 4):
        n_fat += 1
    fat_first = len(sectors)
    fat += [FATSECT] * n_fat
    fat += [FREE] * (n_fat * (SECTOR // 4) - len(fat))
    fat_bytes = b"".join(struct.pack("<I", x) for x in fat)
    for k in range(n_fat):
        sectors.append(fat_bytes[k * SECTOR:(k + 1) * SECTOR])
    difat = [fat_first + k for k in range(n_fat)] + [FREE] * (109 - n_fat)
    header = (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 16 + struct.pack("<HHHHH", 0x3E, 3, 0xFFFE, 9, 6) +
              b"\0" * 6 + struct.pack("<IIIIIIIII", 0, n_fat, dir_start, 0, CUTOFF, mfat_start,
                                      1 if mini_fat else 0, END, 0) +
              b"".join(struct.pack("<I", x) for x in difat))
    return header + b"".join(sectors)


# ---------------------------------------------------------------- Outlook .msg
PT_LONG, PT_UNICODE, PT_SYSTIME, PT_BINARY, PT_OBJECT = 0x0003, 0x001F, 0x0040, 0x0102, 0x000D


def _props(values, header):
    """(property streams, __properties_version1.0) for {pid: (type, value)}."""
    streams, fixed = {}, b""
    for pid, (typ, value) in sorted(values.items()):
        tag = struct.pack("<I", (pid << 16) | typ)
        if typ == PT_LONG:
            fixed += tag + struct.pack("<I", 6) + struct.pack("<iI", value, 0)
        elif typ == PT_SYSTIME:
            fixed += tag + struct.pack("<I", 6) + struct.pack("<Q", _filetime(value))
        elif typ == PT_OBJECT:
            streams["__substg1.0_%04X%04X" % (pid, typ)] = value
            fixed += tag + struct.pack("<I", 6) + struct.pack("<II", 0xFFFFFFFF, 0)
        else:
            data = value.encode("utf-16-le") if typ == PT_UNICODE else value
            streams["__substg1.0_%04X%04X" % (pid, typ)] = data
            fixed += tag + struct.pack("<I", 6) + struct.pack("<II", len(data) + (2 if typ == PT_UNICODE else 0), 0)
    streams["__properties_version1.0"] = header + fixed
    return streams


def item(subject, sender=None, recipients=(), body=None, html=None, sent=None, received=None, message_id=None,
         headers=None, attachments=(), flags=1):
    """The properties of one Outlook item as storages: {name: bytes | dict}, without the property header.
    recipients: (kind 1 To/2 Cc/3 Bcc, name, address); attachments: (filename, mime, bytes) or
    (filename, item dict) for an attached Outlook item, or ("ole", None) for an embedded OLE object."""
    v = {0x001A: (PT_UNICODE, "IPM.Note"), 0x0037: (PT_UNICODE, subject), 0x0E07: (PT_LONG, flags)}
    if sender:
        v[0x0C1A] = (PT_UNICODE, sender[0])
        v[0x0C1F] = (PT_UNICODE, sender[1])
        v[0x0C1E] = (PT_UNICODE, "SMTP")
    if body is not None:
        v[0x1000] = (PT_UNICODE, body)
    if html is not None:
        v[0x1013] = (PT_BINARY, html.encode("utf-8"))
        v[0x3FDE] = (PT_LONG, 65001)
    if sent:
        v[0x0039] = (PT_SYSTIME, sent)
    if received:
        v[0x0E06] = (PT_SYSTIME, received)
    if message_id:
        v[0x1035] = (PT_UNICODE, message_id)
    if headers:
        v[0x007D] = (PT_UNICODE, headers)
    tree = {"values": v, "recipients": [], "attachments": []}
    for kind, name, addr in recipients:
        tree["recipients"].append({0x0C15: (PT_LONG, kind), 0x3001: (PT_UNICODE, name),
                                   0x3002: (PT_UNICODE, "SMTP"), 0x3003: (PT_UNICODE, addr),
                                   0x39FE: (PT_UNICODE, addr)})
    for a in attachments:
        if a[0] == "ole":
            tree["attachments"].append(({0x3705: (PT_LONG, 6)}, {"\x01Ole": b"\x01\x00\x00\x02" + b"\0" * 16}))
        elif isinstance(a[1], dict):
            tree["attachments"].append(({0x3705: (PT_LONG, 5), 0x3707: (PT_UNICODE, a[0])}, a[1]))
        else:
            tree["attachments"].append(({0x3705: (PT_LONG, 1), 0x3707: (PT_UNICODE, a[0]),
                                         0x370E: (PT_UNICODE, a[1]), 0x3701: (PT_BINARY, a[2])}, None))
    return tree


def _storage(it, header):
    out = _props(it["values"], header)
    for k, r in enumerate(it["recipients"]):
        out["__recip_version1.0_#%08X" % k] = _props(r, b"\0" * 8)
    for k, (values, sub) in enumerate(it["attachments"]):
        a = _props(values, b"\0" * 8)
        if sub is not None:
            a["__substg1.0_3701000D"] = sub if "values" not in sub else _storage(sub, b"\0" * 24)
        out["__attach_version1.0_#%08X" % k] = a
    out["__nameid_version1.0"] = {"__substg1.0_00020102": b"", "__substg1.0_00030102": b"", "__substg1.0_00040102": b""}
    return out


def msg(*args, **kw):
    """A .msg file (bytes) for item(*args, **kw)."""
    it = item(*args, **kw)
    header = b"\0" * 8 + struct.pack("<IIII", len(it["recipients"]), len(it["attachments"]),
                                     len(it["recipients"]), len(it["attachments"])) + b"\0" * 8
    return compound(_storage(it, header))
