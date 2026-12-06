"""Build small synthetic .pbix files for the offline .pbix reader tests.

* ``xpress9_compress``: minimal XPress9 *encoder* (flat Huffman tables, literals and
  LZ77 pointers, no MTF) producing streams the real format decoder accepts.
* ``make_pbix``: a .pbix whose DataModel is an Analysis Services backup holding a
  ``metadata.sqlitedb`` like Power BI Desktop writes it (subset of columns).
"""
from __future__ import annotations

import json
import sqlite3
import struct
import tempfile
import zipfile
from pathlib import Path

MAGIC = 0x4E86D72A


class _BitWriter:
    def __init__(self):
        self.acc, self.n, self.out = 0, 0, bytearray()

    def write(self, value: int, nbits: int):
        self.acc |= value << self.n
        self.n += nbits

    def bits(self) -> int:
        return self.n

    def getvalue(self) -> bytes:
        return self.acc.to_bytes((self.n + 7) // 8, "little")


def _rev(code: int, n: int) -> int:
    return int(format(code, f"0{n}b")[::-1], 2) if n else 0


def _flat_codes(alphabet: int) -> list[tuple[int, int]]:
    msb = alphabet.bit_length() - 1
    k = (1 << (msb + 1)) - alphabet
    lengths = [msb] * k + [msb + 1] * (alphabet - k)
    codes, code, prev = [], 0, lengths[0]
    for n in lengths:  # already sorted by (length, symbol)
        code <<= n - prev
        prev = n
        codes.append((_rev(code, n), n))
        code += 1
    return codes


SHORT = _flat_codes(256 + (28 << 4))
LONG = _flat_codes(256)


def _tokens(data: bytes, history: bytes):
    """Greedy LZ77 over history+data (window 64 KiB)."""
    buf = history + data
    i = len(history)
    while i < len(buf):
        best_len, best_off = 0, 0
        lo = max(0, i - 65535)
        for j in range(i - 1, lo - 1, -1):
            if buf[j] != buf[i]:
                continue
            k = 0
            while i + k < len(buf) and buf[j + k] == buf[i + k] and k < 2000:
                k += 1
            if k > best_len:
                best_len, best_off = k, i - j
                if k >= 300:
                    break
            if i - j > 4096 and best_len >= 3:
                break
        if best_len >= 3:
            yield ("ptr", best_len, best_off)
            i += best_len
        else:
            yield ("lit", buf[i])
            i += 1


def _block(data: bytes, history: bytes, session: int, index: int) -> bytes:
    w = _BitWriter()
    w.write(0, 3)  # short table: flat
    w.write(0, 3)  # long table: flat
    huff_bits = w.bits()
    for tok in _tokens(data, history):
        if tok[0] == "lit":
            w.write(*SHORT[tok[1]])
            continue
        _, length, off = tok
        lf = length - 3
        slot = off.bit_length() - 1
        w.write(*SHORT[256 + (slot << 4) + min(lf, 15)])
        if lf >= 15:
            long_ = lf - 15
            if long_ < 232:
                w.write(*LONG[long_])
            else:
                nb = (long_ - 231).bit_length() - 1
                w.write(*LONG[232 + nb])
                w.write(long_ - 231 - (1 << nb), nb)
        w.write(off - (1 << slot), slot)
    body = w.getvalue()
    enc_bits = 256 + w.bits()
    head = struct.pack("<8I", MAGIC, len(data), enc_bits, huff_bits, 0, session, index, 0)
    return head + body


def xpress9_stream(payload: bytes, chunk: int = 3000) -> bytes:
    """DataModel bytes: signature + (uncompressed size, compressed size, block) chunks."""
    sig = "This backup was created using XPress9 compression.".encode("utf-16-le").ljust(102, b"\0")
    out = bytearray(sig)
    for i, start in enumerate(range(0, len(payload), chunk)):
        part = payload[start:start + chunk]
        comp = _block(part, payload[max(0, start - 60000):start], 0x1234, i)
        out += struct.pack("<II", len(part), len(comp)) + comp
    return bytes(out)


# ---------------------------------------------------------------------------
SCHEMA = {
    "Model": "ID, Name, Culture, DiscourageImplicitMeasures, DefaultPowerBIDataSourceVersion",
    "Table": "ID, Name, IsHidden, SystemFlags, IsPrivate, ShowAsVariationsOnly, LineageTag",
    "Column": "ID, TableID, ExplicitName, InferredName, ExplicitDataType, InferredDataType, IsHidden, "
              "SummarizeBy, Type, SourceColumn, Expression, FormatString, SortByColumnID, DisplayOrdinal, "
              "ColumnStorageID, DisplayFolder",
    "Measure": "ID, TableID, Name, Expression, FormatString, IsHidden, DisplayFolder",
    "Partition": "ID, TableID, Name, QueryDefinition, Type, Mode",
    "Relationship": "ID, Name, IsActive, CrossFilteringBehavior, FromTableID, FromColumnID, FromCardinality, "
                    "ToTableID, ToColumnID, ToCardinality",
    "Hierarchy": "ID, TableID, Name, IsHidden",
    "Level": "ID, HierarchyID, Ordinal, Name, ColumnID",
    "Annotation": "ID, ObjectID, ObjectType, Name, Value",
    "Expression": "ID, Name, Kind, Expression",
    "Role": "ID, Name, ModelPermission",
    "TablePermission": "ID, RoleID, TableID, FilterExpression",
    "StorageFile": "ID, FileName",
    "ColumnStorage": "ID, ColumnID, DictionaryStorageID",
    "DictionaryStorage": "ID, StorageFileID",
    "ColumnPartitionStorage": "ID, ColumnStorageID, StorageFileID",
    "AttributeHierarchy": "ID, ColumnID, AttributeHierarchyStorageID",
    "AttributeHierarchyStorage": "ID, StorageFileID",
}

M_SALES = 'let\n    Source = Csv.Document(File.Contents("C:\\\\data\\\\sales.csv"))\nin\n    Source'
ROWS = {
    "Model": [(1, "Model", "fr-FR", 0, 2)],
    "Table": [(10, "Sales", 0, 0, 0, 0, "t-sales"), (11, "Product", 0, 0, 0, 0, "t-prod"),
              (12, "H$Sales (10)$Amount", 1, 1, 0, 0, None)],
    "Column": [
        (100, 10, "Amount", None, 8, 8, 0, 3, 1, "Amount", None, "#,0.00", None, 1, 500, None),
        (101, 10, "ProductKey", None, 6, 6, 1, 2, 1, "ProductKey", None, None, None, 2, 501, None),
        (102, 10, "Old Col", None, 2, 2, 0, 2, 1, "Old Col", None, None, None, 3, 502, None),
        (103, 10, None, "RowNumber-2662979B", 6, 6, 1, 2, 3, None, None, None, None, 0, None, None),
        (110, 11, "ProductKey", None, 6, 6, 1, 2, 1, "ProductKey", None, None, None, 1, 510, None),
        (111, 11, "Name", None, 2, 2, 0, 2, 1, "Name", None, None, 112, 2, 511, "Libellés"),
        (112, 11, "Sort", None, 6, 6, 1, 2, 1, "Sort", None, None, None, 3, 512, None),
        (113, 11, "Upper", None, 1, 2, 0, 2, 2, None, "UPPER([Name])", None, None, 4, 513, None),
    ],
    "Measure": [(200, 10, "Total", "SUM(Sales[Amount])", "#,0", 0, "KPI"),
                (201, 10, "Dead", "[Total] * 2", None, 0, None)],
    "Partition": [(300, 10, "Sales", M_SALES, 4, 0), (301, 11, "Product", "let\n    Source = Sales\nin\n    Source", 4, 0)],
    "Relationship": [(400, "rel-1", 1, 1, 10, 101, 2, 11, 110, 1)],
    "Hierarchy": [(600, 11, "Products", 0)],
    "Level": [(601, 600, 0, "Name", 111)],
    "Annotation": [(700, 1, 1, "PBI_QueryOrder", '["Sales","Product"]'),
                   (701, 100, 4, "SummarizationSetBy", "Automatic")],
    "Expression": [(800, "Folder", 0, '"C:\\data" meta [IsParameterQuery=true, Type="Text"]')],
    "Role": [(900, "Lecteurs", 2)],
    "TablePermission": [(901, 900, 11, "[Name] <> \"X\"")],
    "StorageFile": [(1, "1.Sales (10).Amount (100).0.idf"), (2, "1.H$Sales (10)$Amount.dictionary")],
    "ColumnStorage": [(500, 100, 50)],
    "DictionaryStorage": [(50, 2)],
    "ColumnPartitionStorage": [(1, 500, 1)],
    "AttributeHierarchy": [],
    "AttributeHierarchyStorage": [],
}


def make_sqlite(path: Path) -> None:
    cn = sqlite3.connect(path)
    for t, cols in SCHEMA.items():
        cn.execute(f"CREATE TABLE [{t}] ({cols})")
        for row in ROWS[t]:
            cn.execute(f"INSERT INTO [{t}] VALUES ({','.join('?' * len(row))})", row)
    cn.commit()
    cn.close()


def make_abf(sqlite_bytes: bytes, extra_files: dict[str, bytes]) -> bytes:
    root = "C:\\Users\\x\\Data\\abc.0.db"
    files = {root + "\\metadata.sqlitedb": sqlite_bytes,
             root + ".xml": b'<Load xmlns="http://schemas.microsoft.com/analysisservices/2003/engine">'
                            b"<ddl200:CompatibilityLevel>1567</ddl200:CompatibilityLevel></Load>"}
    for name, data in extra_files.items():
        files[root + "\\" + name] = data
    body = bytearray()
    page = 0x1000
    entries = []
    pos = page
    for i, (path, data) in enumerate(files.items()):
        entries.append((path, f"{i}.bin", pos, len(data)))
        body += data
        pos += len(data)
    log = "<BackupLog><FileGroups><FileGroup><Name>g</Name><PersistLocationPath>" + root + "</PersistLocationPath><FileList>"
    log += "".join(f"<BackupFile><Path>{p}</Path><StoragePath>{s}</StoragePath><Size>{n}</Size></BackupFile>"
                   for p, s, _, n in entries)
    log += "</FileList></FileGroup></FileGroups></BackupLog>"
    log_bytes = log.encode("utf-16")
    log_off = pos
    body += log_bytes
    pos += len(log_bytes)
    vd = "<VirtualDirectory>" + "".join(
        f"<BackupFile><Path>{s}</Path><Size>{n}</Size><m_cbOffsetHeader>{o}</m_cbOffsetHeader></BackupFile>"
        for _, s, o, n in entries)
    vd += f"<BackupFile><Path>log</Path><Size>{len(log_bytes)}</Size><m_cbOffsetHeader>{log_off}</m_cbOffsetHeader></BackupFile>"
    vd += "</VirtualDirectory>"
    vd_bytes = vd.encode("utf-8")
    hdr = (f"<BackupLogHeader><ErrorCode>false</ErrorCode><m_cbOffsetHeader>{pos}</m_cbOffsetHeader>"
           f"<DataSize>{len(vd_bytes)}</DataSize></BackupLogHeader>").encode("utf-16")
    sig = "\ufeffSTREAM_STORAGE_SIGNATURE_)!@#$%^&*(".encode("utf-16-le")
    head = (sig + hdr).ljust(page, b"\0")
    return head + bytes(body) + vd_bytes


def make_pbix(path: Path, compressed: bool = True) -> Path:
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "m.db"
        make_sqlite(db)
        abf = make_abf(db.read_bytes(), {"Sales (10).tbl\\1.Sales (10).Amount (100).0.idf": b"\1" * 700,
                                         "1.H$Sales (10)$Amount.dictionary": b"\2" * 300})
    layout = {"sections": [{"name": "s1", "displayName": "P1", "visualContainers": [{"config": json.dumps({
        "name": "v1", "singleVisual": {"visualType": "card", "prototypeQuery": {
            "From": [{"Name": "s", "Entity": "Sales"}, {"Name": "p", "Entity": "Product"}],
            "Select": [{"Measure": {"Expression": {"SourceRef": {"Source": "s"}}, "Property": "Total"}},
                       {"Column": {"Expression": {"SourceRef": {"Source": "p"}}, "Property": "Name"}}]}}})}]}]}
    ct = ('<?xml version="1.0" encoding="utf-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/'
          'content-types"><Override PartName="/DataModel" ContentType="" /><Override PartName="/Report/Layout" '
          'ContentType="" /></Types>')
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml", ct)
        z.writestr("Report/Layout", json.dumps(layout).encode("utf-16-le"))
        z.writestr("DataModel", xpress9_stream(abf) if compressed else abf, compress_type=zipfile.ZIP_STORED)
    return path
