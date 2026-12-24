"""Read a UT99 client demo (.dem) directly: packets -> bunches -> actor channels -> replicated
properties and RPCs, using the class layouts from the packages the demo names (by GUID).
No game, no rendering: a demo is parsed at disk/CPU speed."""
import struct, math, sys, time
from upkg import Pkg, rd_ci, prop_info, func_info, children, CPF_Net, CPF_Parm, CPF_ReturnParm, FUNC_Net
from bits import BR
from pkgfind import index as guid_index

MAX_PACKETID, MAX_CHANNELS, MAX_CHSEQ, CHTYPE_MAX, MAX_BUNCH_BITS = 16384, 1023, 1024, 8, 4096


def packets(d):
    o = 0; n = len(d)
    while o + 16 <= n:
        fr, b, c, ln = struct.unpack_from("<iIII", d, o)
        t = 0.0 if not c else (1 + (b & 0x7fffff) / 8388608.0) * 2.0 ** ((c >> 20) - 127)
        yield fr, t, d[o + 16:o + 16 + ln]
        o += 16 + ln


import os
_F32 = struct.Struct('<f')
PLANE_MODE = os.environ.get("PLANE", "s16")
def _sint(r, n):
    v = r.bits(n); return v - (1 << n) if v >> (n - 1) else v
PLANE_READERS = {
    "s16": lambda r: tuple(_sint(r, 16) for _ in range(4)),
    "u16": lambda r: tuple(r.bits(16) for _ in range(4)),
    "s32i": lambda r: tuple(_sint(r, 32) for _ in range(4)),
    "vec+16": lambda r: (r.int(20), ),
}
SUPER_RULE = os.environ.get("SUPER", "any")
MAX_PACKETS = int(os.environ.get("MAXPK", "0"))

def ceil_log2(n):
    return max(0, (n - 1).bit_length())


class NetField:
    __slots__ = ("name", "kind", "dim", "bits", "struct", "params", "index", "owner", "exp", "rd", "pr")


_BY_GUID = {}   # package GUID -> Pkg, so a package already read is not looked up on disk again
_PKGS = {}   # path -> Pkg, shared by the demos one process reads


class Classes:
    """Class layouts across the packages of one demo (package map order)."""

    def __init__(self):
        self.pkgs = []          # (name, Pkg|None, base, count)
        self.by_name = {}       # package name lower -> Pkg
        self.max_index = 0
        self.cache = {}         # (pkgname, export idx) -> (max_index, [NetField by index])
        self.enum_n = {}
        self.init_rot = {}
        self.limit = {}         # package -> export count in this demo's generation
        self.names_base = []    # (Pkg, base, count) for names
        self.max_name = 0
        self.order = "export"
        self._obj = {}         # object index -> (package, export)
        self.bad = set()       # replicated fields that could not be read from their package
        self._res = {}          # (package, import) -> resolved object

    def add(self, name, guid, gen):
        P = _BY_GUID.get(guid); n = P.export_count(gen) if P is not None else 0
        p = None if P is not None else guid_index().get(guid)
        if p:
            try:
                P = _PKGS.get(p)
                if P is None:
                    P = _PKGS[p] = Pkg(p)   # kept for the next demo in this process (read-only)
                n = P.export_count(gen)
                _BY_GUID[guid] = P
            except Exception:
                P = None
        self.pkgs.append((name, P, self.max_index, n))
        if P:
            self.by_name[name.lower()] = P; self.limit[name.lower()] = n
            nn = P.gens[gen - 1][1] if gen and gen <= len(P.gens) else len(P.names)
        else:
            nn = 0
        self.names_base.append((P, self.max_name, nn)); self.max_name += nn
        self.max_index += n
        return P is not None

    def obj(self, i):
        r = self._obj.get(i)
        if r is None:
            for name, P, b0, n in self.pkgs:
                if b0 <= i < b0 + n:
                    r = self._obj[i] = (P, i - b0)
                    return r
            return None, None
        return r

    # --- resolving references across packages
    def resolve(self, P, ref):
        """object reference in package P -> (Pkg, export idx) of the real object"""
        if ref > 0:
            return P, ref - 1
        if ref == 0:
            return None, None
        k = (id(P), ref); r = self._res.get(k)
        if r is None:
            r = self._resolve(P, ref)
            if r[0] is not None:        # a package may still be named by a later USES line
                self._res[k] = r
        return r

    def _resolve(self, P, ref):
        cp, cn, pk, on = P.imports[-ref - 1]
        # outermost package of the import
        chain = [(on, cn)]; q = pk
        while q < 0:
            imp = P.imports[-q - 1]; chain.append((imp[3], imp[1])); q = imp[2]
        pkg_name = chain[-1][0]; path = list(reversed(chain[:-1]))
        Q = self.by_name.get(pkg_name.lower())
        if Q is None:
            return None, None
        outer = 0
        for nm, kind in path:
            j = Q.find(outer, nm, kind)
            if j is None:
                return None, None
            outer = j + 1
        return Q, outer - 1

    def _funcs(self, Q):
        """class export index -> function names in it (lower case), per package, built once"""
        m = getattr(Q, "_funcs", None)
        if m is None:
            m = {}
            for j, e in enumerate(Q.exports):
                if e[2] > 0 and Q.class_of(j) == "Function":
                    if SUPER_RULE == "net" and not func_info(Q, j)["flags"] & FUNC_Net:
                        continue
                    m.setdefault(e[2] - 1, set()).add(e[3].lower())
            Q._funcs = m
        return m

    def has_super_func(self, P, ci, name):
        Q, si = self.super_of(P, ci)
        low = name.lower()
        while Q is not None and Q.class_of(si) == "Class":
            if low in self._funcs(Q).get(si, ()):
                return True
            Q, si = self.super_of(Q, si)
        return False

    def global_name(self, name):
        """approximate global FName index: Core, Engine, then the demo's packages in order"""
        g = getattr(self, "_gname", None)
        if g is None or self._gname_n != len(self.pkgs):
            g = {}; base = 0
            order = [self.by_name.get("core"), self.by_name.get("engine")] + [P for _, P, _, _ in self.pkgs]
            seen = set()
            for P in order:
                if P is None or id(P) in seen: continue
                seen.add(id(P))
                for k, n in enumerate(P.names):
                    g.setdefault(n.lower(), base + k)
                base += len(P.names)
            self._gname = g; self._gname_n = len(self.pkgs)
        return g.get(name.lower(), 1 << 30)

    def name_of(self, i):
        for P, b0, n in self.names_base:
            if b0 <= i < b0 + n:
                return P.names[i - b0] if P else "?"
        return None

    def super_of(self, P, i):
        return self.resolve(P, P.exports[i][1])

    def enum_count(self, P, ref):
        Q, j = self.resolve(P, ref)
        if Q is None:
            return None
        k = (Q.name, j)
        if k not in self.enum_n:
            e = Q.exports[j]; d = Q.d; o = e[6]
            _, o = rd_ci(d, o); _, o = rd_ci(d, o); _, o = rd_ci(d, o)
            n, o = rd_ci(d, o); self.enum_n[k] = n
        return self.enum_n[k]

    def field_of(self, P, j, name):
        f = NetField(); f.name = name; f.owner = P.exports[j][2]; f.exp = j
        kind = P.class_of(j); f.kind = kind; f.dim = 1; f.bits = None; f.struct = None; f.params = None
        if kind == "Function":
            f.params = []
            kids, _ = children(P, j)
            for k in kids:
                if P.class_of(k).endswith("Property"):
                    pi = prop_info(P, k)
                    if (pi["flags"] & (CPF_Parm | CPF_ReturnParm)) == CPF_Parm:
                        f.params.append(self.field_of(P, k, P.exports[k][3]))
            return f
        pi = prop_info(P, j); f.dim = pi["dim"] if 0 < pi["dim"] < 256 else 1
        if kind == "ByteProperty":
            f.bits = 8
            if pi["extra"]:
                n = self.enum_count(P, pi["extra"]); f.bits = ceil_log2(n) if n else 8
        elif kind == "StructProperty":
            Q, s = self.resolve(P, pi["extra"])
            f.struct = (Q.exports[s][3] if Q else "?", Q, s)
        return f

    def net_cache(self, P, ci):
        key = (P.name, ci)
        c = self.cache.get(key)
        if c is not None:
            return c
        Q, si = self.super_of(P, ci)
        if Q is not None and Q.class_of(si) == "Class":
            base_max, base_fields = self.net_cache(Q, si)
        else:
            base_max, base_fields = 0, []
        own = []
        kids, _ = children(P, ci)
        limit = self.limit.get(P.name.lower(), len(P.exports))
        for j in kids:
            if j >= limit:
                continue  # not in this demo's version of the package (sandboxed out)
            k = P.class_of(j)
            try:
                if k.endswith("Property"):
                    if prop_info(P, j)["flags"] & CPF_Net:
                        own.append(self.field_of(P, j, P.exports[j][3]))
                elif k == "Function":
                    if func_info(P, j)["flags"] & FUNC_Net and not (SUPER_RULE != "none" and self.has_super_func(P, ci, P.exports[j][3])):
                        own.append(self.field_of(P, j, P.exports[j][3]))
            except Exception:       # every field after it would be read wrong
                self.bad.add((P.name, P.exports[j][3]))
        if self.order == "name":
            own.sort(key=lambda f: f.name.lower())
        elif self.order == "export":
            own.sort(key=lambda f: f.exp)
        elif self.order == "nameidx":
            own.sort(key=lambda f: self.global_name(f.name))
        elif self.order == "decl":
            own.reverse()  # Children is built newest-first: declaration order is the reverse
        fields = base_fields + own
        for n, f in enumerate(own):
            f.index = base_max + n
        c = (base_max + len(own), fields)
        self.cache[key] = c
        return c

    def struct_members(self, Q, s):
        key = ("S", Q.name, s)
        c = self.cache.get(key)
        if c is None:
            c = []
            R, si = self.resolve(Q, Q.exports[s][1])   # super struct (Plane extends Vector)
            if R is not None:
                c += self.struct_members(R, si)
            kids, _ = children(Q, s)
            for j in kids:
                if Q.class_of(j).endswith("Property"):
                    c.append(self.field_of(Q, j, Q.exports[j][3]))
            self.cache[key] = c
        return c


class Parse:
    def __init__(self, path, want_props=None, on_rpc=None, on_prop=None, on_open=None, on_close=None, lean=False):
        self.path = path
        self.want_props = None if want_props is None else frozenset(want_props) | {"PlayerReplicationInfo"}
        # lean: decode only what moments need. Function calls reach only the client that owns the
        # actor, so the recording player's pawn is the pawn channel that gets calls; other pawns,
        # movers, projectiles and effects are skipped whole (each bunch decodes on its own).
        self.lean = lean
        self.skip = set()       # channels not decoded
        self.trial = {}         # pawn channel -> bunches seen without a call
        self.quiet = set()      # pawns without a call so far: only their reliable bunches are still read
        self.mine = set()       # pawn channels that got calls (the recorder)
        self.hooked = False     # a recorder was found (its channel may be closed again at the end)
        # Messages are reliable calls, so after the recorder's PlayerReplicationInfo is known
        # (fixed for a connection) its unreliable bunches (view/move updates every tick) are skipped.
        self.need_unrel = set()
        self._kind = {}
        self.C = Classes()
        self.ch = {}            # channel -> [Pkg, class idx, cache, name] (actor channels)
        self.on_rpc, self.on_prop, self.on_open, self.on_close = on_rpc, on_prop, on_open, on_close
        self.t = 0.0
        self.errors = 0; self.bunches = 0; self.welcome = None
        self.gaps = 0           # reliable bunches missing: a recording has every one, so data was lost
        self.left = 0           # bytes at the end that were not read (demo cut off in a packet)
        self.damaged = False    # the packets stop making sense there
        self.inseq = {}         # reliable sequence per channel
        self.err_trail = {}
        self.queue = {}
        self._calls = 0
        self.missing = []
        self.known_pri = set()
        self._open_state = {}

    KEEP = ("replicationinfo", "teaminfo", "levelinfo", "flag")

    def kind(self, st):
        """keep / pawn / skip for a channel's class (by its class chain)"""
        P, ci = st[0], st[1]
        key = (P.name, ci)
        k = self._kind.get(key)
        if k is None:
            k = "skip"; Q, c = P, ci; n = 0
            while Q is not None and n < 20:
                nm = Q.exports[c][3].lower()
                if nm == "pawn":
                    k = "pawn"; break
                if any(w in nm for w in self.KEEP):
                    k = "keep"; break
                Q, c = self.C.super_of(Q, c); n += 1
            self._kind[key] = k
        return k

    # ---- value readers
    def read_obj(self, r):
        if r.bit():
            return ("ch", r.int(MAX_CHANNELS))
        i = r.int(self.C.max_index)
        return ("obj", i)

    def read_value(self, r, f):
        k = f.kind
        if k == "BoolProperty": return r.bit()
        if k == "ByteProperty": return r.bits(f.bits)
        if k == "IntProperty":
            v = r.bits(32); return v - (1 << 32) if v & 0x80000000 else v
        if k == "FloatProperty": return struct.unpack("<f", struct.pack("<I", r.bits(32)))[0]
        if k in ("ObjectProperty", "ClassProperty"): return self.read_obj(r)
        if k == "StrProperty": return r.string()
        if k == "NameProperty": return self.read_name(r)
        if k == "StructProperty":
            nm = f.struct[0]
            if nm == "Vector": return self.read_vector(r)
            if nm == "Plane" and PLANE_MODE:
                return PLANE_READERS[PLANE_MODE](r)
            if nm == "Rotator":
                return self.read_rotator(r)
            Q, s = f.struct[1], f.struct[2]
            if Q is None: raise ValueError("struct?")
            return {m.name: self.read_value(r, m) for m in self.C.struct_members(Q, s)}
        raise ValueError("kind " + k)

    def reader(self, f):
        """one compiled reader per field (decided once per class, not per value)"""
        k = f.kind
        if k == "BoolProperty": return BR.bit
        if k == "ByteProperty":
            n = f.bits; return lambda r: r.bits(n)
        if k == "IntProperty":
            def rd(r):
                v = r.bits(32); return v - 4294967296 if v & 0x80000000 else v
            return rd
        if k == "FloatProperty":
            unp = _F32.unpack
            return lambda r: unp(r.bits(32).to_bytes(4, "little"))[0]
        if k in ("ObjectProperty", "ClassProperty"): return self.read_obj
        if k == "StrProperty": return BR.string
        if k == "NameProperty": return self.read_name
        if k == "StructProperty" and f.struct[0] == "Vector": return self.read_vector
        if k == "StructProperty" and f.struct[0] == "Rotator": return self.read_rotator
        return lambda r: self.read_value(r, f)

    def read_name(self, r):
        return self.C.name_of(r.int(self.C.max_name + 1))

    def read_vector(self, r):
        # SerializeInt(16), then three times SerializeInt(2^n): exactly 4 and n bits, so one read each
        n = r.bits(4) + 2; bias = 1 << (n - 1); m = (1 << n) - 1
        v = r.bits(3 * n)
        return ((v & m) - bias, ((v >> n) & m) - bias, (v >> (2 * n)) - bias)

    def read_rotator(self, r):
        """per axis one bit, and the high byte when it is set"""
        p = r.pos; v = r.v >> p; n = 0; out = []
        for _ in range(3):
            if v & 1:
                out.append((v >> 1 & 255) << 8); v >>= 9; n += 9
            else:
                out.append(0); v >>= 1; n += 1
        if p + n > r.end:
            raise IndexError("past the end")
        r.pos = p + n
        return tuple(out)

    # ---- channels
    def control(self, s):
        """a control channel bunch: the packages the server uses, the map"""
        while s.left() >= 8:
            line = s.string()
            if line.startswith("USES"):
                kv = dict(x.split("=", 1) for x in line.split()[1:] if "=" in x)
                if not self.C.add(kv["PKG"], kv["GUID"], int(kv.get("GEN", 0))):
                    self.missing.append(kv["PKG"])
            elif line.startswith("WELCOME"):
                self.welcome = line

    def actor_bunch(self, ch, op, cl, r):
        st = self.ch.get(ch)
        if st is None:
            if not op:
                return
            kind, v = self.read_obj(r)
            if kind != "obj": return
            P, i = self.C.obj(v)
            if P is None: return
            cls = P.class_of(i)
            if cls == "Class":
                ci = i
                loc = tuple(struct.unpack("<f", struct.pack("<I", r.bits(32)))[0] for _ in range(3))
                st = [P, ci, self.C.net_cache(P, ci), P.exports[ci][3], loc, None]
                self.ch[ch] = st
                # bNetInitialRotation (a default of the class): decided by which reading fits the bunch
                save = r.pos
                rot_known = self.C.init_rot.get((P.name, ci))
                if rot_known is None:
                    ok_plain = self.items(ch, st, r, dry=True); r.pos = save
                    rot_known = not ok_plain
                    if not ok_plain:
                        r.bits(48); ok_rot = self.items(ch, st, r, dry=True); r.pos = save
                        rot_known = ok_rot
                    if ok_plain or rot_known:
                        self.C.init_rot[(P.name, ci)] = rot_known
                if rot_known:
                    st[5] = tuple(r.bits(16) for _ in range(3))
            else:  # a static actor of the map
                Q, ci = self.C.resolve(P, P.exports[i][0])
                if Q is None: return
                st = [Q, ci, self.C.net_cache(Q, ci), Q.exports[ci][3], None, P.exports[i][3]]
                self.ch[ch] = st
            if self.on_open: self.on_open(self, ch, st)
            if self.lean:
                k = self.kind(st)
                if k == "skip":
                    self.ch.pop(ch, None)
                    if not cl: self.skip.add(ch)
                    return
                if k == "pawn":
                    self.trial[ch] = 0
        if self.lean and (ch in self.trial or ch in self.quiet):
            self._calls = 0
            self.items(ch, st, r)
            if self._calls:
                self.mine.add(ch); self.hooked = True; self.trial.pop(ch, None); self.quiet.discard(ch)
                if ch not in self.known_pri: self.need_unrel.add(ch)
            elif ch in self.trial:
                self.trial[ch] += 1
                if self.trial[ch] > 40:
                    del self.trial[ch]; self.quiet.add(ch)
            if cl:
                self.trial.pop(ch, None); self.ch.pop(ch, None); self.forget(ch)
            return
        if cl:
            self.forget(ch)
        self.items(ch, st, r)
        if cl:
            if self.on_close: self.on_close(self, ch, st)
            self.ch.pop(ch, None)

    def forget(self, ch):
        """a closed channel: the next actor on it is another one"""
        for s in (self.mine, self.need_unrel, self.known_pri, self.quiet):
            s.discard(ch)

    def items(self, ch, st, r, dry=False):
        mx, fields = st[2]
        f = None
        want = self.want_props
        whole = r.v; end = r.end
        nb = (mx - 1).bit_length() - 1 if mx > 1 else 0     # field number: SerializeInt(mx), read in place
        top = 1 << nb if mx > 1 else 0; low = top - 1 if top else 0
        try:
            while r.pos < end:
                p = r.pos; x = whole >> p; idx = x & low; p += nb
                if idx + top < mx and top:
                    if (x >> nb) & 1: idx |= top
                    p += 1
                if p > end:
                    raise IndexError("past the end")
                r.pos = p
                f = fields[idx]
                if f.params is not None:
                    pr = getattr(f, "pr", None)
                    if pr is None:
                        pr = f.pr = [(p.name, p.kind == "BoolProperty", self.reader(p)) for p in f.params]
                    args = {}
                    for name, isb, rd in pr:
                        if isb or r.bit():
                            args[name] = rd(r)
                    if not dry:
                        self._calls = 1
                        if self.on_rpc: self.on_rpc(self, ch, st, f.name, args)
                else:
                    el = r.bits(8) if f.dim != 1 else 0
                    rd = getattr(f, "rd", None)
                    if rd is None:
                        rd = f.rd = self.reader(f)
                    v = rd(r)
                    if not dry and (want is None or f.name in want):
                        if f.name == "PlayerReplicationInfo" and v and v[0] == "ch" and v[1]:
                            self.known_pri.add(ch); self.need_unrel.discard(ch)
                        if self.on_prop: self.on_prop(self, ch, st, f.name, el, v)
            return r.left() == 0
        except Exception as e:
            if not dry:
                self.errors += 1
                k = (st[3], f.name if f is not None else None, repr(e)[:40])
                self.err_trail[k] = self.err_trail.get(k, 0) + 1
            return False

    def run(self):
        if self.lean and not MAX_PACKETS and os.environ.get("FAST", "1") == "1":
            import fast
            snap = None
            if fast.run_lean(self):
                return self
            left, damaged = self.left, self.damaged
            self.__init__(self.path, self.want_props, self.on_rpc, self.on_prop, self.on_open, self.on_close, lean=True)
            self.fell_back = True
            self.left, self.damaged = left, damaged; self.errors += damaged
            if getattr(self, "on_restart", None):
                self.on_restart()       # what the callbacks collected so far comes again
        return self.run_slow()

    def run_slow(self):
        with open(self.path, "rb") as fh:
            d = fh.read()
        d = d[:len(d) - self.left]
        fb = int.from_bytes
        skip, inseq, chs = self.skip, self.inseq, self.ch
        mine, need, quiet = (self.mine, self.need_unrel, self.quiet) if self.lean else (set(), set(), set())
        for npk, (fr, t, pk) in enumerate(packets(d)):
            if MAX_PACKETS and npk > MAX_PACKETS: break
            if not pk or not pk[-1]: continue
            if t: self.t = t
            # bunch headers read inline from one integer (fixed field sizes, see SerializeInt)
            v = fb(pk, "little"); end = v.bit_length() - 1
            pos = 14                                    # packet id: int(16384)
            while pos < end:
                if (v >> pos) & 1:                      # ack: int(16384)
                    pos += 15; continue
                h = v >> (pos + 1)
                pos += 1
                op = cl = 0
                if h & 1:                               # control: open, close
                    op = (h >> 1) & 1; cl = (h >> 2) & 1; h >>= 3; pos += 3
                else:
                    h >>= 1; pos += 1
                rel = h & 1; h >>= 1; pos += 1
                ch = h & 511; h >>= 9; pos += 9         # int(1023)
                if ch < 511:
                    ch |= (h & 1) << 9; h >>= 1; pos += 1
                seq = typ = None
                if rel:
                    seq = h & 1023; h >>= 10; pos += 10
                if rel or op:
                    typ = h & 7; h >>= 3; pos += 3
                nb = h & 4095; pos += 12
                start = pos; pos += nb
                if pos > end: break
                self.bunches += 1
                if ch in skip:
                    if cl: skip.discard(ch); inseq.pop(ch, None)
                    continue
                if not rel and not op and (ch in mine and ch not in need or ch in quiet):
                    continue
                if ch == 0:
                    s = BR(pk, start + nb); s.pos = start
                    self.control(s)
                    continue
                if typ == 2 or ch in chs or typ is None:
                    if rel:  # drop duplicates of reliable bunches already seen
                        last = inseq.get(ch)
                        if last is not None and ((seq - last) % MAX_CHSEQ) > MAX_CHSEQ // 2 or seq == last:
                            continue
                        if last is not None and (seq - last) % MAX_CHSEQ != 1:
                            self.gaps += 1
                        inseq[ch] = seq
                    s = BR(pk, start + nb, v); s.pos = start
                    try:
                        self.actor_bunch(ch, op, cl, s)
                    except (IndexError, ValueError):
                        self.errors += 1
                    if cl: inseq.pop(ch, None)
        return self


if __name__ == "__main__":
    from collections import Counter
    rpcs = Counter(); shown = []
    def on_rpc(p, ch, st, name, args):
        rpcs[(st[3], name)] += 1
        if name in ("ReceiveLocalizedMessage", "ClientReceiveLocalizedMessage") and len(shown) < 15:
            shown.append((round(p.t, 2), st[3], name, args))
    t0 = time.time()
    p = Parse(sys.argv[1], on_rpc=on_rpc).run()
    print("took %.1fs bunches %d errors %d" % (time.time() - t0, p.bunches, p.errors))
    for k, v in sorted(p.err_trail.items(), key=lambda kv: -kv[1])[:25]: print(v, k)
    for x in shown: print(x)
