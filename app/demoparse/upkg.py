"""Minimal reader for Unreal 1 packages (.u/.uxx/.unr/...): names, imports, exports, generations."""
import struct, os
from pathlib import Path

def rd_ci(d, o):
    b0 = d[o]; o += 1; neg = b0 & 0x80; v = b0 & 0x3f
    if b0 & 0x40:
        sh = 6
        for _ in range(4):
            b = d[o]; o += 1; v |= (b & 0x7f) << sh; sh += 7
            if not b & 0x80: break
    return (-v if neg else v), o

class Pkg:
    def __init__(self, path):
        self.path = str(path)
        d = self.d = open(path, "rb").read()
        tag, ver, lic, flags, nn, no, ne, eo, ni, io = struct.unpack_from("<IHHIIIIIII", d, 0)
        assert tag == 0x9E2A83C1, path
        self.ver = ver
        o = 36
        self.gens = []
        if ver < 68:
            hc, ho = struct.unpack_from("<II", d, o); self.guid = d[ho+16*(hc-1):ho+16*hc]; ng = 0
        else:
            self.guid = d[o:o+16]; o += 16
            ng = struct.unpack_from("<I", d, o)[0]; o += 4
        for _ in range(ng):
            ec, nc = struct.unpack_from("<II", d, o); o += 8; self.gens.append((ec, nc))
        # names
        self.names = []; o = no
        for _ in range(nn):
            if ver >= 64:
                ln, o = rd_ci(d, o); s = d[o:o+ln-1].decode("latin-1"); o += ln
            else:
                e = d.index(b"\0", o); s = d[o:e].decode("latin-1"); o = e + 1
            o += 4; self.names.append(s)
        self.imports = []; o = io
        for _ in range(ni):
            cp, o = rd_ci(d, o); cn, o = rd_ci(d, o); pk = struct.unpack_from("<i", d, o)[0]; o += 4; on, o = rd_ci(d, o)
            self.imports.append((self.names[cp], self.names[cn], pk, self.names[on]))
        self.exports = []; o = eo
        for _ in range(ne):
            cl, o = rd_ci(d, o); sup, o = rd_ci(d, o); pk = struct.unpack_from("<i", d, o)[0]; o += 4
            on, o = rd_ci(d, o); fl = struct.unpack_from("<I", d, o)[0]; o += 4
            sz, o = rd_ci(d, o); off = 0
            if sz > 0: off, o = rd_ci(d, o)
            self.exports.append([cl, sup, pk, self.names[on], fl, sz, off])
        self.name = Path(path).stem

    def find(self, outer, name, cls=None):
        """export index of the object called name inside outer (1-based, 0 = the package), or None.
        cls: its class; one name can stand for a class and a sound or group (Botpack.UDamage)"""
        m = getattr(self, "_find", None)
        if m is None:
            m = {}
            for j, e in enumerate(self.exports):
                k = (e[2], e[3].lower())
                m.setdefault(k, j); m.setdefault(k + ((self.ref_name(e[0]) or "Class").lower(),), j)
            self._find = m
        k = (outer, name.lower()); j = m.get(k + (cls.lower(),)) if cls else None
        return m.get(k) if j is None else j

    def ref_name(self, i):
        """object reference -> (class name, object name, outer chain) as text"""
        if i > 0:
            e = self.exports[i-1]; return e[3]
        if i < 0:
            return self.imports[-i-1][3]
        return None

    def ref_full(self, i):
        """'Package.Object' for a reference (imports resolve to their outermost package)."""
        if i == 0: return None
        if i > 0:
            return self.name + "." + self.exports[i-1][3]
        imp = self.imports[-i-1]; pk = imp[2]; outer = None
        while pk:
            outer = self.imports[-pk-1] if pk < 0 else None
            if outer is None: break
            pk = outer[2]
        return (outer[3] if outer else "?") + "." + imp[3]

    def class_of(self, i):
        e = self.exports[i]
        return self.ref_name(e[0]) or "Class"

    def export_count(self, gen):
        if gen and gen <= len(self.gens):
            return self.gens[gen-1][0]
        return len(self.exports)

# ---- fields of classes -------------------------------------------------------
CPF_Net, CPF_Parm, CPF_ReturnParm, CPF_OutParm = 0x20, 0x80, 0x400, 0x100
FUNC_Net = 0x40

def skip_tags(P, o):
    """skip a tagged property list (ends with the name 'None')"""
    d = P.d
    while True:
        nm, o = rd_ci(d, o)
        if nm < 0 or nm >= len(P.names) or P.names[nm] == "None":
            return o
        info = d[o]; o += 1
        typ = info & 0x0f; sc = (info >> 4) & 7; arr = info & 0x80
        if typ == 10:
            _, o = rd_ci(d, o)
        size = {0: 1, 1: 2, 2: 4, 3: 12, 4: 16}.get(sc)
        if sc == 5: size = d[o]; o += 1
        elif sc == 6: size = struct.unpack_from("<H", d, o)[0]; o += 2
        elif sc == 7: size = struct.unpack_from("<I", d, o)[0]; o += 4
        if arr and typ != 3:
            b = d[o]; o += 1
            if b & 0x80: o += 1 if not b & 0x40 else 3
        if typ != 3:
            o += size


def _field_head(P, i):
    """parse start of a UField export: returns (offset after Next, super, next)"""
    e = P.exports[i]; d = P.d; o = e[6]
    if P.class_of(i) != "Class":
        o = skip_tags(P, o)
    sup, o = rd_ci(d, o); nxt, o = rd_ci(d, o)
    return o, sup, nxt

def prop_info(P, i):
    e = P.exports[i]; d = P.d
    o, sup, nxt = _field_head(P, i)
    if P.ver >= 0:
        dim = struct.unpack_from("<i", d, o)[0]; o += 4
        # ElementSize? no: next is flags
    flags = struct.unpack_from("<I", d, o)[0]; o += 4
    cat, o = rd_ci(d, o)
    rep = None
    if flags & CPF_Net:
        rep = struct.unpack_from("<H", d, o)[0]; o += 2
    kind = P.class_of(i); extra = None; extra2 = None
    if kind in ("ByteProperty", "ObjectProperty", "StructProperty", "ClassProperty", "ArrayProperty", "FixedArrayProperty", "MapProperty"):
        extra, o = rd_ci(d, o)
        if kind == "ClassProperty": extra2, o = rd_ci(d, o)
    end = e[6] + e[5]
    return dict(kind=kind, dim=dim, flags=flags, rep=rep, extra=extra, extra2=extra2, nxt=nxt, left=end - o, name=e[3])

def func_info(P, i):
    e = P.exports[i]; d = P.d; end = e[6] + e[5]
    o, sup, nxt = _field_head(P, i)
    # flags at the tail: [iNative w][OperPrec b][FunctionFlags dw][RepOffset w if net]
    f6 = struct.unpack_from("<I", d, end - 6)[0]
    f4 = struct.unpack_from("<I", d, end - 4)[0]
    if f6 & FUNC_Net and not (f4 & FUNC_Net and False):
        flags = f6
    else:
        flags = f4
    return dict(kind="Function", flags=flags, nxt=nxt, name=e[3])

def children(P, outer_idx):
    """fields of struct/class/function export outer_idx (0-based) in UStruct.Children/Next order"""
    e = P.exports[outer_idx]; d = P.d; o = e[6]
    if P.class_of(outer_idx) != "Class":
        o = skip_tags(P, o)       # tagged properties (class objects have none)
    _, o = rd_ci(d, o); _, o = rd_ci(d, o)   # SuperField, Next
    _, o = rd_ci(d, o)            # ScriptText
    ch, o = rd_ci(d, o)           # Children
    out = []; seen = set(); j = ch - 1 if ch > 0 else None
    while j is not None and j not in seen and 0 <= j < len(P.exports):
        seen.add(j); out.append(j)
        try:
            _, _, n = _field_head(P, j)
        except Exception:
            break
        j = n - 1 if n > 0 else None
    return out, [ch - 1] if ch > 0 else []
