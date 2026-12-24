"""Unreal 1 bit stream reader (bits LSB first). Reads whole fields at once from the bytes."""
from_bytes = int.from_bytes


class BR:
    __slots__ = ("d", "pos", "end", "v")

    def __init__(self, data, nbits=None, v=None):
        self.d = data; self.pos = 0
        self.v = from_bytes(data, "little") if v is None else v
        if nbits is None:  # the last set bit of a packet marks its end
            last = data[-1]
            nbits = (len(data) - 1) * 8 + last.bit_length() - 1
        self.end = nbits

    def bit(self):
        p = self.pos
        if p >= self.end:
            raise IndexError("past the end")
        self.pos = p + 1
        return (self.v >> p) & 1

    def bits(self, n):
        if n <= 0:
            return 0
        p = self.pos; e = p + n
        if e > self.end:
            raise IndexError("past the end")
        self.pos = e
        return (self.v >> p) & ((1 << n) - 1)

    def int(self, mx):
        """SerializeInt(Value, Max): the low bits always, the top bit only if it can still fit"""
        if mx <= 1:
            return 0
        k = (mx - 1).bit_length() - 1
        top = 1 << k
        p = self.pos; e = p + k
        if e > self.end:
            raise IndexError("past the end")
        x = self.v >> p
        v = x & (top - 1)
        if v + top < mx:
            if e >= self.end:
                raise IndexError("past the end")
            e += 1
            if (x >> k) & 1:
                v |= top
        self.pos = e
        return v

    def byte(self):
        return self.bits(8)

    def bytes_(self, n):
        p = self.pos
        if p & 7 == 0:
            if p + 8 * n > self.end:
                raise IndexError("past the end")
            self.pos = p + 8 * n
            return bytes(self.d[p >> 3:(p >> 3) + n])
        v = self.bits(8 * n)
        return v.to_bytes(n, "little")

    def left(self):
        return self.end - self.pos

    def compact(self):  # FCompactIndex
        b0 = self.byte(); neg = b0 & 0x80; v = b0 & 0x3f
        if b0 & 0x40:
            sh = 6
            for _ in range(4):
                b = self.byte(); v |= (b & 0x7f) << sh; sh += 7
                if not b & 0x80:
                    break
        return -v if neg else v

    def string(self):
        n = self.compact()
        if n == 0:
            return ""
        if n < 0:
            raw = self.bytes_(-n * 2); return raw.decode("utf-16-le", "replace").rstrip("\0")
        if n > 4096:
            raise ValueError("string too long")
        return self.bytes_(n).decode("latin-1").rstrip("\0")
