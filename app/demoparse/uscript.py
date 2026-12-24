"""Runs a message class's own GetString: the compiled UnrealScript in the packages the demo names,
with the class defaults (texts) next to it. So a message reads as the game shows it, also for mods.
Only what such functions use is known; anything else raises, and the caller keeps its own text."""
import struct
from upkg import rd_ci, prop_info, children, CPF_Parm, CPF_ReturnParm, CPF_OutParm

MAX_STEPS = 5000
ZERO = {"StrProperty": "", "StringProperty": "", "IntProperty": 0, "ByteProperty": 0, "BoolProperty": False,
        "FloatProperty": 0.0, "NameProperty": "None", "ObjectProperty": None, "ClassProperty": None}


class Unknown(Exception):
    pass


class Cls:
    """a class object: package and export index"""
    __slots__ = ("P", "i")

    def __init__(self, P, i): self.P, self.i = P, i
    def __eq__(self, o): return isinstance(o, Cls) and self.P is o.P and self.i == o.i
    def __hash__(self): return hash((id(self.P), self.i))


class Obj:
    """an actor: its class and the replicated values known by name (lower case). Only names in
    'sent' are looked after by the reader; another replicated one is unknown, not a default."""
    __slots__ = ("cls", "vals", "sent")

    def __init__(self, cls, vals, sent=()): self.cls, self.vals, self.sent = cls, vals, sent


def _tags(P, o):
    """tagged properties at o -> {(name, array index): value} (strings, numbers, bools, references)"""
    d = P.d; out = {}
    while True:
        nm, o = rd_ci(d, o); name = P.names[nm]
        if name == "None":
            return out
        info = d[o]; o += 1
        typ = info & 15; sc = (info >> 4) & 7; arr = info & 0x80
        if typ == 10:
            _, o = rd_ci(d, o)
        size = {0: 1, 1: 2, 2: 4, 3: 12, 4: 16}.get(sc)
        if sc == 5: size = d[o]; o += 1
        elif sc == 6: size = struct.unpack_from("<H", d, o)[0]; o += 2
        elif sc == 7: size = struct.unpack_from("<I", d, o)[0]; o += 4
        k = 0
        if arr and typ != 3:
            k = d[o]; o += 1
            if k & 0x80:
                if k & 0x40: k = ((k & 0x3f) << 24) | (d[o] << 16) | (d[o + 1] << 8) | d[o + 2]; o += 3
                else: k = ((k & 0x7f) << 8) | d[o]; o += 1
        if typ == 3:
            v = bool(arr); size = 0
        elif typ == 1: v = d[o]
        elif typ == 2: v = struct.unpack_from("<i", d, o)[0]
        elif typ == 4: v = struct.unpack_from("<f", d, o)[0]
        elif typ in (5, 8): v = ("ref", rd_ci(d, o)[0])
        elif typ == 6: v = P.names[rd_ci(d, o)[0]]
        elif typ == 13:
            n, q = rd_ci(d, o)
            v = d[q:q + n - 1].decode("latin-1") if n > 0 else d[q:q - 2 * n - 2].decode("utf-16-le")
        else: v = Unknown
        out[name.lower(), k] = v
        o += size


# ---- compiled code -> [(memory offset, node)]; a node is a tuple (what, ...)
_ONE = {0x04: "return", 0x0e: "eat", 0x2d: "same"}
_PLAIN = {0x08: "stop", 0x0b: "nop", 0x16: "end", 0x17: "self", 0x25: ("const", 0), 0x26: ("const", 1),
          0x27: ("const", True), 0x28: ("const", False), 0x2a: ("const", None), 0x30: "?", 0x31: "?"}


def _node(P, o, m):
    d = P.d; op = d[o]; o += 1; m += 1
    u16 = lambda q: d[q] | d[q + 1] << 8
    if op in (0x00, 0x01, 0x02, 0x29):
        r, o = rd_ci(d, o); return ({0: "local", 1: "inst", 2: "default", 0x29: "?"}[op], r), o, m + 4
    if op in _ONE:
        x, o, m = _node(P, o, m); return (_ONE[op], x), o, m
    if op in _PLAIN:
        x = _PLAIN[op]; return (x if isinstance(x, tuple) else (x,)), o, m
    if op == 0x05:
        x, o, m = _node(P, o + 1, m + 1); return ("switch", x), o, m
    if op == 0x06: return ("jump", u16(o)), o + 2, m + 2
    if op == 0x18:
        x, o, m = _node(P, o + 2, m + 2); return ("same", x), o, m       # skip offset of && and ||
    if op == 0x07:
        x, o2, m = _node(P, o + 2, m + 2); return ("ifnot", u16(o), x), o2, m
    if op == 0x09:
        x, o, m = _node(P, o + 2, m + 2); return ("nop",), o, m
    if op == 0x0a:
        to = u16(o)
        if to == 0xffff: return ("case", None, None), o + 2, m + 2
        x, o, m = _node(P, o + 2, m + 2); return ("case", to, x), o, m
    if op == 0x0c:                                                       # label table of a state
        while True:
            n, o = rd_ci(d, o); o += 4; m += 8
            if P.names[n] == "None": return ("nop",), o, m
    if op in (0x0f, 0x14, 0x32, 0x33, 0x1a, 0x10):
        if op in (0x32, 0x33): _, o = rd_ci(d, o); m += 4
        a, o, m = _node(P, o, m)
        b, o, m = _node(P, o, m)
        return ({0x0f: "let", 0x14: "let", 0x1a: "elem", 0x10: "elem"}.get(op, "?"), a, b), o, m
    if op == 0x11:
        for _ in range(4): _x, o, m = _node(P, o, m)
        return ("?",), o, m
    if op in (0x12, 0x19):
        a, o, m = _node(P, o, m); b, o, m = _node(P, o + 3, m + 3)
        return ("of", a, b), o, m
    if op in (0x13, 0x2e):
        r, o = rd_ci(d, o); x, o, m = _node(P, o, m + 4)
        return ("cast", r, x, op == 0x13), o, m
    if op in (0x1b, 0x1c, 0x38) or op >= 0x60:
        if 0x60 <= op < 0x70: f = ("native", (op - 0x60) << 8 | d[o]); o += 1; m += 1
        elif op >= 0x70: f = ("native", op)
        else:
            r, o = rd_ci(d, o); m += 4; f = ("final", r) if op == 0x1c else ("virtual", P.names[r])
        args = []
        while True:
            x, o, m = _node(P, o, m)
            if x[0] == "end": return ("call", f, args), o, m
            args.append(x)
    if op == 0x1d: return ("const", struct.unpack_from("<i", d, o)[0]), o + 4, m + 4
    if op == 0x1e: return ("const", struct.unpack_from("<f", d, o)[0]), o + 4, m + 4
    if op == 0x1f:
        e = d.index(b"\0", o); return ("const", d[o:e].decode("latin-1")), e + 1, m + e + 1 - o
    if op == 0x34:
        e = o
        while d[e] or d[e + 1]: e += 2
        return ("const", d[o:e].decode("utf-16-le")), e + 2, m + e + 2 - o
    if op == 0x20:
        r, o = rd_ci(d, o); return ("ref", r), o, m + 4
    if op == 0x21:
        r, o = rd_ci(d, o); return ("const", P.names[r]), o, m + 4
    if op in (0x22, 0x23): return ("?",), o + 12, m + 12
    if op in (0x24, 0x2c): return ("const", d[o]), o + 1, m + 1
    if op == 0x2f:
        x, o, m = _node(P, o, m); return ("?",), o + 2, m + 2
    if op == 0x36:
        r, o = rd_ci(d, o); x, o, m = _node(P, o, m + 4); return ("?",), o, m
    if op == 0x0d:
        x, o, m = _node(P, o, m); return ("?",), o, m
    if 0x39 <= op <= 0x5f:
        x, o, m = _node(P, o, m); return ("conv", op, x), o, m
    raise Unknown(f"opcode {op:#x}")


def _code(P, i):
    """statements of a function/class export and the offset behind its code"""
    from upkg import skip_tags
    d = P.d; o = P.exports[i][6]
    if P.class_of(i) != "Class":
        o = skip_tags(P, o)
    for _ in range(5): _x, o = rd_ci(d, o)               # super, next, script text, children, name
    size = struct.unpack_from("<I", d, o + 8)[0]; o += 12
    m = 0; out = []
    while m < size:
        at = m; x, o, m = _node(P, o, m); out.append((at, x))
    return out, o


def _fmt(v): return ("True" if v else "False") if isinstance(v, bool) else str(v)


def _same(a, b): return (a or "").lower() == (b or "").lower()


NATIVE = {112: lambda a, b: a + b, 168: lambda a, b: a + " " + b, 122: lambda a, b: a == b, 123: lambda a, b: a != b,
          124: _same, 125: len, 126: lambda a, b: a.find(b),
          127: lambda s, i, n=1 << 30: s[max(i, 0):max(i, 0) + max(n, 0)], 128: lambda s, n: s[:max(n, 0)],
          234: lambda s, n: s[-n:] if n > 0 else "", 235: str.upper, 236: chr, 237: lambda s: ord(s[0]) if s else 0,
          115: lambda a, b: a < b, 116: lambda a, b: a > b, 120: lambda a, b: a <= b, 121: lambda a, b: a >= b,
          129: lambda a: not a, 131: lambda a, b: bool(a) != bool(b), 242: lambda a, b: bool(a) == bool(b),
          243: lambda a, b: bool(a) != bool(b), 154: lambda a, b: a == b, 155: lambda a, b: a != b,
          150: lambda a, b: a < b, 151: lambda a, b: a > b, 152: lambda a, b: a <= b, 153: lambda a, b: a >= b,
          146: lambda a, b: a + b, 147: lambda a, b: a - b, 144: lambda a, b: a * b, 143: lambda a: -a,
          114: lambda a, b: a == b, 119: lambda a, b: a != b, 254: _same, 255: lambda a, b: not _same(a, b)}


class Script:
    """functions and defaults of the classes of one demo's packages (C: dem.Classes)"""

    def __init__(self, C):
        self.C = C; self.fn = {}

    def chain(self, P, i):
        n = 0
        while P is not None and P.class_of(i) == "Class" and n < 40:
            yield P, i
            P, i = self.C.super_of(P, i); n += 1

    def find(self, P, i, name):
        """(package, export) of the function a call by name reaches in class P/i"""
        k = (id(P), i, name.lower()); r = self.fn.get(k)
        if r is None:
            r = next(((Q, j) for Q, c in self.chain(P, i) for j, e in enumerate(Q.exports)
                      if e[2] == c + 1 and e[3].lower() == k[2] and Q.class_of(j) == "Function"), None)
            if r is None: raise Unknown("function " + name)
            self.fn[k] = r
        return r

    def func(self, P, j):
        kept = P.__dict__.setdefault("_code", {})       # the same for every demo that uses the package
        r = kept.get(j)
        if r is None:
            params = []
            for c in children(P, j)[0]:
                if P.class_of(c).endswith("Property"):
                    pi = prop_info(P, c)
                    params.append((c, P.class_of(c), pi["flags"], pi["dim"]))
            code = _code(P, j)[0]
            r = kept[j] = (code, {at: n for n, (at, _x) in enumerate(code)}, params)
        return r

    def defaults(self, P, i):
        """{(name, index): value} set in this class itself"""
        kept = P.__dict__.setdefault("_defaults", {}); r = kept.get(i)
        if r is None:
            d = P.d; o = _code(P, i)[1]
            o += 8 + 8 + 2 + 4 + 4 + 16                 # state (probe, ignore, labels, flags), class flags, guid
            n, o = rd_ci(d, o)
            for _ in range(n): _x, o = rd_ci(d, o); o += 8
            n, o = rd_ci(d, o)
            for _ in range(n): _x, o = rd_ci(d, o)
            if P.ver >= 62: _x, o = rd_ci(d, o); _x, o = rd_ci(d, o)
            r = kept[i] = _tags(P, o)
        return r

    def default(self, cls, name, idx, kind):
        for Q, c in self.chain(cls.P, cls.i):
            v = self.defaults(Q, c).get((name, idx))
            if v is not None:
                if v is Unknown: raise Unknown(name)
                return self.ref(Q, v[1]) if isinstance(v, tuple) else v
        if kind not in ZERO: raise Unknown(kind)
        return ZERO[kind]

    def ref(self, P, r):
        if not r: return None
        Q, j = self.C.resolve(P, r)
        if Q is None: raise Unknown("object")
        return Cls(Q, j)

    def call(self, P, j, me, args):
        code, at, params = self.func(P, j)
        loc = {}; outs = []; n = 0
        for c, kind, fl, dim in params:
            if fl & (CPF_Parm | CPF_ReturnParm) == CPF_Parm:
                if n < len(args) and args[n] is not None:
                    v, back = args[n]; loc[c, 0] = v
                    if fl & CPF_OutParm and back: outs.append((c, back))
                    n += 1; continue
                n += 1
            for x in range(dim if dim > 0 else 1): loc[c, x] = ZERO.get(kind, Unknown)
        fr = (P, me, loc); pc = 0; sw = None; ret = None
        while pc < len(code):
            self.steps += 1
            if self.steps > MAX_STEPS: raise Unknown("too long")
            x = code[pc][1]; w = x[0]; pc += 1
            if w == "return": ret = None if x[1][0] == "nop" else self.ev(fr, x[1]); break
            if w == "jump": pc = at[x[1]]
            elif w == "ifnot":
                if not self.ev(fr, x[2]): pc = at[x[1]]
            elif w == "switch":
                sw = self.ev(fr, x[1]); c = code[pc][1]
                while c[0] == "case" and c[1] is not None:
                    v = self.ev(fr, c[2])
                    if _same(v, sw) if isinstance(v, str) else v == sw: break
                    pc = at[c[1]]; c = code[pc][1]
            elif w == "case": pass                          # reached from the case above it
            elif w == "let": self.put(fr, x[1], self.ev(fr, x[2]))
            elif w not in ("nop", "stop"): self.ev(fr, x)
        for c, back in outs: self.put(back[0], back[1], loc[c, 0])
        return ret

    def put(self, fr, x, v):
        idx = 0
        while x[0] in ("same", "elem"):
            if x[0] == "elem": idx = self.ev(fr, x[1]); x = x[2]
            else: x = x[1]
        if x[0] != "local": raise Unknown("write")
        fr[2][x[1] - 1, idx] = v

    def var(self, fr, x, idx=0):
        w = x[0]; P, me, loc = fr
        if w == "same": return self.var(fr, x[1], idx)
        if w == "of":
            o = self.ev(fr, x[1])
            Q = (P, o, {})
            if o is None: return self.ev((P, None, {}), x[2])
            return self.var(Q, x[2], idx) if x[2][0] in ("inst", "default", "same") else self.ev((P, o, {}), x[2])
        if w == "local":
            v = loc.get((x[1] - 1, idx), Unknown)
            if v is Unknown: raise Unknown("local")
            return v
        if w not in ("inst", "default"): raise Unknown(w)
        Q, j = self.C.resolve(P, x[1])
        if Q is None: raise Unknown("variable")
        name = Q.exports[j][3].lower(); kind = Q.class_of(j)
        if me is None: return ZERO.get(kind)                # None.X reads as nothing, as in the game
        if w == "inst" and isinstance(me, Obj):
            if (name, idx) in me.vals: return me.vals[name, idx]
            if name not in me.sent: raise Unknown(name)
        elif w == "inst": raise Unknown(name)
        return self.default(me.cls if isinstance(me, Obj) else me, name, idx, kind)

    def ev(self, fr, x):
        w = x[0]
        if w == "const": return x[1]
        if w in ("local", "inst", "default", "of"):
            if w == "of" and x[2][0] == "call":
                o = self.ev(fr, x[1])
                if o is None: raise Unknown("call on None")
                return self.do(fr, x[2], o)
            return self.var(fr, x)
        if w == "same": return self.ev(fr, x[1])
        if w == "elem": return self.var(fr, x[2], self.ev(fr, x[1]))
        if w == "self": return fr[1]
        if w == "ref": return self.ref(fr[0], x[1])
        if w == "call": return self.do(fr, x, fr[1])
        if w == "cast":
            v = self.ev(fr, x[2])
            if v is None: return None
            if x[3] != isinstance(v, Cls): return None
            Q, j = self.C.resolve(fr[0], x[1])
            if Q is None: raise Unknown("class")
            c = v if x[3] else v.cls
            return v if any(R is Q and i == j for R, i in self.chain(c.P, c.i)) else None
        if w == "conv":
            v = self.ev(fr, x[2]); op = x[1]
            if op in (0x3a, 0x40, 0x41): return int(v)
            if op in (0x3d, 0x43): return int(v) & 255
            if op in (0x3b, 0x3e, 0x45, 0x47): return bool(v)
            if op in (0x3c, 0x3f, 0x42): return float(v)
            if op == 0x44: return int(v)
            if op in (0x52, 0x53, 0x54, 0x57): return _fmt(v)
            if op == 0x55: return f"{v:.2f}"
        raise Unknown(w)

    def do(self, fr, x, me):
        kind, f = x[1]; a = x[2]
        if kind == "native":
            if f == 130: return bool(self.ev(fr, a[0]) and self.ev(fr, a[1]))
            if f == 132: return bool(self.ev(fr, a[0]) or self.ev(fr, a[1]))
            if f not in NATIVE: raise Unknown(f"native {f}")
            return NATIVE[f](*[self.ev(fr, y) for y in a if y[0] != "nop"])
        if kind == "final":
            Q, j = self.C.resolve(fr[0], f)
        else:
            c = me.cls if isinstance(me, Obj) else me
            Q, j = self.find(c.P, c.i, f)
        if Q is None: raise Unknown("function")
        if Q.exports[j][3] == "ParseKillMessage" and Q.name.lower() == "engine":     # native in Engine
            who, vic, weapon, s = (self.ev(fr, y) for y in a[:4])
            return s.replace("%k", who, 1).replace("%o", vic, 1).replace("%w", weapon, 1)
        return self.call(Q, j, me, [None if y[0] == "nop" else (self.ev(fr, y), (fr, y)) for y in a])

    def text(self, P, i, switch, pri1, pri2, opt):
        """what class P/i's GetString returns, or None when that can't be worked out"""
        self.steps = 0
        try:
            r = self.call(*self.find(P, i, "GetString"), Cls(P, i), [(v, None) for v in (switch, pri1, pri2, opt)])
        except (Unknown, IndexError, KeyError, ValueError, TypeError, struct.error, AttributeError, RecursionError):
            return None
        return r if isinstance(r, str) else ""
