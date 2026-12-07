"""Pure-Python XPress9 decoder (no native code: works on PCs locked by Device Guard / WDAC).

Power BI Desktop stores the data model of a .pbix (``DataModel`` entry) as an
Analysis Services backup (ABF) compressed with Microsoft's XPress9 algorithm
(LZ77 + canonical Huffman, LSB-first bitstream). This is a port of the decoder
published by Microsoft under the MIT licence (Xpress9DecLz77.c,
Xpress9DecHuffman.c, Xpress9Lz77Dec.i).

Stream layout
  * block header (8 x uint32): magic, original size, encoded size in bits
    (header included), flags, reserved, session signature, block index, crc
  * bitstream: [MTF state] + Huffman length tables + LZ77 symbols
  * the next block starts on the next byte; the LZ77 history (window) is kept
    across blocks of the same session.
"""
from __future__ import annotations

import struct

MAGIC = 0x4E86D72A
MAX_CODEWORD_LENGTH = 27
ENC_FILL = MAX_CODEWORD_LENGTH + 1
ENC_ZERO_REPT = MAX_CODEWORD_LENGTH + 2
ENC_PREV = MAX_CODEWORD_LENGTH + 3
ENC_ROW_0 = MAX_CODEWORD_LENGTH + 4
ENC_ROW_1 = MAX_CODEWORD_LENGTH + 5
ENC_TABLE_SIZE = MAX_CODEWORD_LENGTH + 6
ZERO_REPT_MIN = 5
SHORT_LENGTH_LOG = 4
SHORT_LENGTH = 1 << SHORT_LENGTH_LOG
MAX_WINDOW_LOG = 24
MAX_MTF = 4
LONG_ALPHABET = 1 << 8
MAX_LONG_LENGTH = LONG_ALPHABET - MAX_WINDOW_LOG
SHORT_ALPHABET = 256 + ((MAX_WINDOW_LOG + MAX_MTF) << SHORT_LENGTH_LOG)
ROOT_BITS = 11


class Xpress9Error(ValueError):
    pass


class _Bits:
    """LSB-first bit reader."""

    __slots__ = ("data", "pos", "buf", "cnt")

    def __init__(self, data: bytes, pos: int):
        self.data, self.pos, self.buf, self.cnt = data, pos, 0, 0

    def need(self, n: int) -> None:
        while self.cnt < n:
            chunk = self.data[self.pos:self.pos + 8]
            self.buf |= int.from_bytes(chunk, "little") << self.cnt
            self.pos += 8
            self.cnt += 64

    def read(self, n: int) -> int:
        if self.cnt < n:
            self.need(n)
        v = self.buf & ((1 << n) - 1)
        self.buf >>= n
        self.cnt -= n
        return v

    def consumed_bits(self, start: int) -> int:
        return (self.pos - start) * 8 - self.cnt


def _reverse(code: int, n: int) -> int:
    r = 0
    for _ in range(n):
        r = (r << 1) | (code & 1)
        code >>= 1
    return r


def build_table(lengths: list[int]) -> tuple[list[int], int, list]:
    """Canonical Huffman decode table.

    Returns (root, root_bits, subtables). root[i] >= 0: (symbol << 5) | length;
    root[i] < 0: subtable index ~root[i], entries (symbol << 5) | remaining length,
    indexed by the bits following the root bits.
    """
    syms = [(n, s) for s, n in enumerate(lengths) if n]
    if not syms:
        raise Xpress9Error("table de Huffman vide")
    maxlen = max(n for n, _ in syms)
    rb = min(maxlen, ROOT_BITS)
    size = 1 << rb
    if len(syms) == 1:  # the encoder emits one codeword of length n; every pattern maps to it
        n, s = syms[0]
        return [(s << 5) | n] * size, rb, []
    syms.sort()
    root = [-1] * size
    subs: list = []
    sub_of: dict[int, int] = {}
    code = 0
    prev = syms[0][0]
    kraft = 0
    for n, s in syms:
        code <<= n - prev
        prev = n
        kraft += 1 << (maxlen - n)
        rev = _reverse(code, n)
        if n <= rb:
            entry = (s << 5) | n
            for i in range(rev, size, 1 << n):
                root[i] = entry
        else:
            low = rev & (size - 1)
            k = sub_of.get(low)
            if k is None:
                k = sub_of[low] = len(subs)
                subs.append([maxlen - rb, [-1] * (1 << (maxlen - rb))])
                root[low] = ~k
            sb, tab = subs[k]
            r = n - rb
            entry = (s << 5) | r
            for i in range(rev >> rb, 1 << sb, 1 << r):
                tab[i] = entry
        code += 1
    if kraft != 1 << maxlen:
        raise Xpress9Error("table de Huffman invalide")
    return root, rb, subs


def _decode_symbol(bits: _Bits, table) -> int:
    root, rb, subs = table
    if bits.cnt < 32:
        bits.need(32)
    e = root[bits.buf & ((1 << rb) - 1)]
    if e < 0:
        sb, tab = subs[~e]
        bits.buf >>= rb
        bits.cnt -= rb
        e = tab[bits.buf & ((1 << sb) - 1)]
    if e < 0:
        raise Xpress9Error("code de Huffman invalide")
    n = e & 31
    bits.buf >>= n
    bits.cnt -= n
    return e >> 5


def _length_table(bits: _Bits, alphabet: int, fill: int) -> list[int]:
    k = bits.read(3)
    if k == 0:
        msb = alphabet.bit_length() - 1
        k = (1 << (msb + 1)) - alphabet
        return [msb] * k + [msb + 1] * (alphabet - k)
    if k != 1:
        raise Xpress9Error(f"encodage de table inconnu ({k})")
    small = []
    prev = 4
    for _ in range(ENC_TABLE_SIZE):
        if bits.read(1) == 0:
            small.append(prev)
        else:
            k = bits.read(3)
            if k >= prev:
                k += 1
            small.append(k)
            prev = k
    table = build_table(small)
    out = [0] * alphabet
    prev = 8
    i = 0
    while i < alphabet:
        sym = _decode_symbol(bits, table)
        if sym <= MAX_CODEWORD_LENGTH:
            out[i] = sym
            i += 1
            if sym:
                prev = sym
        elif sym == ENC_FILL:
            i += 1
            while i & (fill - 1) and i < alphabet:
                i += 1
        elif sym == ENC_ZERO_REPT:
            k = bits.read(2)
            count = k + ZERO_REPT_MIN
            if k == 3:
                while True:
                    k = bits.read(3)
                    count += k
                    if k != 7:
                        break
            if i + count > alphabet:
                raise Xpress9Error("table de longueurs corrompue")
            i += count
        elif sym == ENC_PREV:
            out[i] = prev
            i += 1
        elif sym in (ENC_ROW_0, ENC_ROW_1):
            if i < fill:
                raise Xpress9Error("table de longueurs corrompue")
            v = out[i - fill] + (sym == ENC_ROW_1)
            if v == 0 or v > MAX_CODEWORD_LENGTH:
                raise Xpress9Error("table de longueurs corrompue")
            out[i] = prev = v
            i += 1
        else:
            raise Xpress9Error("table de longueurs corrompue")
    return out


class Decoder:
    """One XPress9 session (keeps the LZ77 history across blocks / chunks)."""

    def __init__(self) -> None:
        self.hist = bytearray()
        self.block_index = 0
        self.session = None
        self.params = None

    def decompress(self, data: bytes, expected: int | None = None) -> bytes:
        start_len = len(self.hist)
        pos = 0
        while pos + 32 <= len(data):
            pos = self._block(data, pos)
        out = bytes(self.hist[start_len:])
        # keep at most the max window (16 MiB) of history
        if len(self.hist) > (1 << (MAX_WINDOW_LOG + 1)):
            del self.hist[: len(self.hist) - (1 << MAX_WINDOW_LOG)]
        if expected is not None and len(out) != expected:
            raise Xpress9Error(f"taille décompressée {len(out)} au lieu de {expected}")
        return out

    def _block(self, data: bytes, pos: int) -> int:
        magic, orig, enc_bits, flags, reserved, session, index, _crc = struct.unpack_from("<8I", data, pos)
        if magic != MAGIC or reserved != 0:
            raise Xpress9Error("en-tête de bloc XPress9 invalide")
        if self.session is None:
            self.session = session
        if session != self.session or index != self.block_index:
            raise Xpress9Error("bloc XPress9 hors séquence")
        self.block_index += 1
        huff_bits = flags & 0x1FFF
        params = ((flags >> 16) & 3) << 1, ((flags >> 18) & 1) + 3, ((flags >> 19) & 1) + 2
        if self.params is None:
            self.params = params
        mtf_count, ptr_min, mtf_min = params
        bits = _Bits(data, pos + 32)
        mtf_last = 0
        mtf = [0, 0, 0, 0]
        if mtf_count:
            mtf_last = bits.read(1)
            for i in range(mtf_count):
                msb = bits.read(5)
                mtf[i] = bits.read(msb) + (1 << msb)
        short = build_table(_length_table(bits, SHORT_ALPHABET, SHORT_LENGTH))
        long_ = build_table(_length_table(bits, LONG_ALPHABET, SHORT_LENGTH))
        if bits.consumed_bits(pos + 32) != huff_bits:
            raise Xpress9Error("tables de Huffman corrompues")
        self._lz77(bits, short, long_, orig, mtf_count, ptr_min, mtf_min, mtf_last, mtf)
        if bits.consumed_bits(pos) != enc_bits:
            raise Xpress9Error("fin de bloc XPress9 incohérente")
        return pos + (enc_bits + 7) // 8

    def _lz77(self, bits, short, long_, orig, mtf_count, ptr_min, mtf_min, mtf_last, mtf):
        out = self.hist
        target = len(out) + orig
        s_root, s_rb, s_subs = short
        l_root, l_rb, l_subs = long_
        s_mask = (1 << s_rb) - 1
        o0, o1, o2, o3 = mtf
        data = bits.data
        p = bits.pos
        buf = bits.buf
        cnt = bits.cnt
        append = out.append
        n = len(out)
        while n < target:
            if cnt < 56:
                buf |= int.from_bytes(data[p:p + 8], "little") << cnt
                p += 8
                cnt += 64
            e = s_root[buf & s_mask]
            if e < 0:
                buf >>= s_rb
                cnt -= s_rb
                sb, tab = s_subs[~e]
                e = tab[buf & ((1 << sb) - 1)]
                if e < 0:
                    raise Xpress9Error("code de Huffman invalide")
            k = e & 31
            buf >>= k
            cnt -= k
            sym = (e >> 5) - 256
            if sym < 0:
                append(sym + 256)
                n += 1
                mtf_last = 0
                continue
            length = sym & 15
            slot = sym >> 4
            if length == 15:
                if cnt < 56:
                    buf |= int.from_bytes(data[p:p + 8], "little") << cnt
                    p += 8
                    cnt += 64
                e = l_root[buf & ((1 << l_rb) - 1)]
                if e < 0:
                    buf >>= l_rb
                    cnt -= l_rb
                    sb, tab = l_subs[~e]
                    e = tab[buf & ((1 << sb) - 1)]
                    if e < 0:
                        raise Xpress9Error("code de Huffman invalide")
                k = e & 31
                buf >>= k
                cnt -= k
                length = e >> 5
                if length >= MAX_LONG_LENGTH:
                    nb = length - MAX_LONG_LENGTH
                    if cnt < nb:
                        buf |= int.from_bytes(data[p:p + 8], "little") << cnt
                        p += 8
                        cnt += 64
                    length = (buf & ((1 << nb) - 1)) + (1 << nb) + MAX_LONG_LENGTH - 1
                    buf >>= nb
                    cnt -= nb
                length += 15
            if slot < mtf_count:
                length += mtf_min
                if mtf_last:
                    if slot == 0:
                        off = o1
                    elif slot == 1 and mtf_count > 2:
                        off, o2 = o2, o1
                    elif slot == 2 and mtf_count > 2:
                        off, o3, o2 = o3, o2, o1
                    else:
                        raise Xpress9Error("référence MTF invalide")
                    o1, o0 = o0, off
                else:
                    if slot == 0:
                        off = o0
                    elif slot == 1:
                        off = o1
                        o1, o0 = o0, off
                    elif slot == 2:
                        off = o2
                        o2, o1, o0 = o1, o0, off
                    else:
                        off = o3
                        o3, o2, o1, o0 = o2, o1, o0, off
            else:
                length += ptr_min
                slot -= mtf_count
                if cnt < slot:
                    buf |= int.from_bytes(data[p:p + 8], "little") << cnt
                    p += 8
                    cnt += 64
                off = (buf & ((1 << slot) - 1)) + (1 << slot)
                buf >>= slot
                cnt -= slot
                o3, o2, o1, o0 = o2, o1, o0, off
            mtf_last = 1
            if off > n:
                raise Xpress9Error("référence LZ77 hors de l'historique")
            start = n - off
            if off >= length:
                out += out[start:start + length]
            else:  # overlapping copy: repeat the pattern
                pat = out[start:n]
                out += (pat * (length // off + 1))[:length]
            n += length
        if n != target:
            raise Xpress9Error("bloc XPress9 trop long")
        bits.pos, bits.buf, bits.cnt = p, buf, cnt
