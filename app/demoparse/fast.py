"""Fast lean pass: all bunch headers of a demo decoded at once with numpy, then Python touches only
the bunches that matter (control channel, opens/closes, kept classes, reliable bunches of pawns and
the first few unreliable ones of each pawn, which is all the recorder test needs).

Same result as Parse(lean=True).run(); falls back to it when something is not settled
(a recorder pawn whose PlayerReplicationInfo was not seen in its first bunches)."""
import struct
import numpy as np

from bits import BR
from dem import Parse, MAX_CHSEQ

PAWN_UNREL = 64     # unreliable bunches of a pawn channel looked at (trial is 40)
_REC = struct.Struct("<iIII")


def split(d):
    """packet byte offsets, lengths and times (vectorised where the format allows)"""
    offs = []; ap = offs.append
    o = 0; n = len(d); up = _REC.unpack_from
    while o + 16 <= n:
        ln = up(d, o)[3]
        ap(o)
        o += 16 + ln
    offs = np.array(offs, dtype=np.int64)
    a = np.frombuffer(d, dtype=np.uint8)
    w = np.ndarray((n - 3,), dtype="<u4", buffer=d, strides=(1,))
    B = w[offs + 4].astype(np.int64); C = w[offs + 8].astype(np.int64); L = w[offs + 12].astype(np.int64)
    L = np.minimum(L, n - (offs + 16))
    t = np.where(C == 0, 0.0, (1 + (B & 0x7fffff) / 8388608.0) * np.exp2((C >> 20).astype(np.float64) - 127))
    return offs + 16, L, t, a


_BITLEN = np.array([int(i).bit_length() for i in range(256)], dtype=np.int64)


CHUNK = 60000        # packets decoded per numpy pass (bounds the memory a worker needs)


def headers(pad):
    """every bunch header of the demo, in stream order, as compact numpy arrays.
    pad: the demo bytes followed by 16 zero bytes (64-bit reads near the end stay inside)."""
    d = pad
    po, L, t, a = split(memoryview(pad)[:len(pad) - 16])
    W = np.ndarray((len(pad) - 7,), dtype="<u8", buffer=pad, strides=(1,))
    ok = L > 0
    last = np.zeros(len(po), dtype=np.int64)
    last[ok] = a[po[ok] + L[ok] - 1]
    ok &= last > 0
    endl = (L - 1) * 8 + _BITLEN[last] - 1                      # local end bit
    good_pk = np.nonzero(ok & (endl > 14))[0]
    parts = []
    U = np.uint64
    for c0 in range(0, good_pk.size, CHUNK):
        idx = good_pk[c0:c0 + CHUNK]
        npk = idx.size
        loc = np.arange(npk)                  # place of the packet in this chunk
        cnt = np.zeros(npk, dtype=np.int32)   # bunches recorded per packet so far
        base = po[idx] * 8
        pos = base + 14
        end = base + endl[idx]
        cols = {k: [] for k in ("loc", "slot", "pk", "ch", "fl", "seq", "typ", "st", "nb")}
        it = 0
        while idx.size:
            g = pos
            w = W[g >> 3] >> (g & 7).astype(U)
            ack = (w & U(1)).astype(bool)
            h = w >> U(1)
            c = (h & U(1)).astype(np.int64)
            op = np.where(c == 1, (h >> U(1)) & U(1), U(0)).astype(np.int64)
            cl = np.where(c == 1, (h >> U(2)) & U(1), U(0)).astype(np.int64)
            h = h >> (U(1) + U(2) * c.astype(U))
            rel = (h & U(1)).astype(np.int64); h = h >> U(1)
            ch = (h & U(511)).astype(np.int64)
            has10 = ch < 511
            ch = ch | np.where(has10, ((h >> U(9)) & U(1)).astype(np.int64) << 9, 0)
            h = h >> (U(9) + has10.astype(U))
            seq = np.where(rel == 1, (h & U(1023)).astype(np.int64), -1)
            h = h >> (U(10) * rel.astype(U))
            pres = (rel | op) == 1
            typ = np.where(pres, (h & U(7)).astype(np.int64), -1)
            h = h >> (U(3) * pres.astype(U))
            nb = (h & U(4095)).astype(np.int64)
            start = g + 1 + 1 + 2 * c + 1 + 9 + has10 + 10 * rel + 3 * pres + 12
            npos = start + nb
            good = ~ack & (npos <= end)
            sel = np.nonzero(good)[0]
            if sel.size:
                k = idx[sel]
                lsel = loc[sel]
                cols["loc"].append(lsel); cols["slot"].append(cnt[lsel])
                cnt[lsel] += 1
                cols["pk"].append(k.astype(np.int32))
                cols["ch"].append(ch[sel].astype(np.int16))
                cols["fl"].append((op[sel] | (cl[sel] << 1) | (rel[sel] << 2)).astype(np.uint8))
                cols["seq"].append(seq[sel].astype(np.int16))
                cols["typ"].append(typ[sel].astype(np.int8))
                cols["st"].append((start[sel] - po[k] * 8).astype(np.int32))   # bit in its packet
                cols["nb"].append(nb[sel].astype(np.int16))
            pos = np.where(ack, g + 15, npos)
            keep = (pos < end) & (ack | good)
            idx, pos, end, loc = idx[keep], pos[keep], end[keep], loc[keep]
            it += 1
        if cols["pk"]:
            C = {k: np.concatenate(v) for k, v in cols.items()}
            first = np.zeros(npk + 1, dtype=np.int64); np.cumsum(cnt, out=first[1:])
            dest = first[C.pop("loc")] + C.pop("slot")      # stream order without sorting
            P_ = {}
            for k, v in C.items():
                o_ = np.empty_like(v); o_[dest] = v; P_[k] = o_
            parts.append(P_)
    if parts:
        H = {k: np.concatenate([p_[k] for p_ in parts]) for k in parts[0]}
    else:
        H = {k: np.zeros(0, np.int32) for k in ("pk", "ch", "fl", "seq", "typ", "st", "nb")}
    fl = H.pop("fl")
    H["op"] = (fl & 1).astype(np.int8); H["cl"] = ((fl >> 1) & 1).astype(np.int8)
    H["rel"] = ((fl >> 2) & 1).astype(np.int8)
    H["t"] = t; H["po"] = po; H["L"] = L
    return H


def run_lean(p: Parse):
    """Parse.run for lean mode, on pre-decoded headers"""
    with open(p.path, "rb") as fh:
        d = fh.read() + bytes(16)
    H = headers(d)
    n = len(H["ch"])
    p.bunches = n
    ch_a, op_a, cl_a, rel_a, seq_a, typ_a = H["ch"], H["op"], H["cl"], H["rel"], H["seq"], H["typ"]
    pk_a, st_a, nb_a = H["pk"], H["st"], H["nb"]
    po, Lp, tp = H["po"], H["L"], H["t"]
    ints = {}

    def bunch(i):
        k = int(pk_a[i]); o = int(po[k])
        e = ints.get(k)
        if e is None:
            if len(ints) > 64:
                ints.clear()
            raw = d[o:o + int(Lp[k])]
            e = ints[k] = (raw, int.from_bytes(raw, "little"))
        s = BR(e[0], 0, e[1])   # the bytes too: aligned strings are sliced from them
        s.pos = int(st_a[i]); s.end = s.pos + int(nb_a[i])
        return s

    # ---- pass A: control channel, reliable duplicates, which class each channel opens with
    A = np.nonzero((ch_a == 0) | (op_a == 1) | (cl_a == 1) | (rel_a == 1))[0]
    dup = np.zeros(n, dtype=bool)
    inseq = {}
    ev_idx, ev_ch, ev_kind = [], [], []   # accepted opens, in stream order
    for i in A.tolist():
        ch = int(ch_a[i])
        if ch == 0:
            s = bunch(i)
            while s.left() >= 8:
                line = s.string()
                if line.startswith("USES"):
                    kv = dict(x.split("=", 1) for x in line.split()[1:] if "=" in x)
                    if not p.C.add(kv["PKG"], kv["GUID"], int(kv.get("GEN", 0))):
                        p.missing.append(kv["PKG"])
                elif line.startswith("WELCOME"):
                    p.welcome = line
            continue
        if rel_a[i]:
            seq = int(seq_a[i]); last = inseq.get(ch)
            if last is not None and (((seq - last) % MAX_CHSEQ) > MAX_CHSEQ // 2 or seq == last):
                dup[i] = True
                continue
            inseq[ch] = seq
        if op_a[i] and ch not in p._open_state:
            s = bunch(i)
            kind = _open_kind(p, s)
            ev_idx.append(i); ev_ch.append(ch); ev_kind.append(kind)
            p._open_state[ch] = kind
        if cl_a[i]:
            p._open_state.pop(ch, None); inseq.pop(ch, None)

    # ---- which open each bunch belongs to: binary search against the (few) accepted opens
    KIND = {"skip": 0, "keep": 1, "pawn": 2, None: 0}
    ev_i = np.array(ev_idx, dtype=np.int64); ev_c = np.array(ev_ch, dtype=np.int64)
    ev_k = np.array([KIND[k] for k in ev_kind], dtype=np.int8)
    N = np.int64(n + 1)
    ke = ev_c * N + ev_i
    oe = np.argsort(ke); ke = ke[oe]; ev_c = ev_c[oe]; ev_k = ev_k[oe]
    chl = ch_a.astype(np.int64)
    pos = np.searchsorted(ke, chl * N + np.arange(n, dtype=np.int64), side="right") - 1
    valid = pos >= 0
    pos[~valid] = 0
    if ke.size:
        valid &= ev_c[pos] == chl
        kind = np.where(valid, ev_k[pos], 0).astype(np.int8)
    else:
        kind = np.zeros(n, dtype=np.int8)
    del chl

    # ---- pawn channels: only their first PAWN_UNREL unreliable bunches (enough for the recorder test)
    pawn_unrel = (kind == 2) & (rel_a == 0) & (op_a == 0)
    rank = np.zeros(n, dtype=np.int32)
    pu = np.nonzero(pawn_unrel)[0]
    if pu.size:
        lut = np.cumsum(ev_k == 2) - 1                  # open -> number among the pawn opens
        dense = lut[pos[pu]]
        o2 = np.argsort(dense.astype(np.int16) if lut.size and lut[-1] < 32000 else dense, kind="stable")
        ds = dense[o2]
        f2 = np.r_[0, np.nonzero(np.diff(ds))[0] + 1]
        r2 = np.arange(ds.size) - np.repeat(f2, np.diff(np.r_[f2, ds.size]))
        rank[pu[o2]] = r2
    del pos
    cand = (ch_a != 0) & ~dup & ((kind == 1) | ((kind == 2) & ~(pawn_unrel & (rank >= PAWN_UNREL))))
    B = np.nonzero(cand)[0]
    p.skipped_by_header = n - B.size
    chs = p.ch; mine, need = p.mine, p.need_unrel
    for i in B.tolist():
        ch = int(ch_a[i]); rel = rel_a[i]; op = int(op_a[i]); cl = int(cl_a[i])
        if ch in p.skip:
            if cl: p.skip.discard(ch)
            continue
        if not rel and not op and ch in mine and ch not in need:
            continue
        tp_i = int(typ_a[i])
        if tp_i == 2 or ch in chs or tp_i < 0:
            p.t = float(tp[int(pk_a[i])]) or p.t
            p.actor_bunch(ch, op, cl, bunch(i))
    p.t = float(tp[tp > 0][-1]) if (tp > 0).any() else 0.0
    return not need     # False: a recorder's PlayerReplicationInfo never seen -> use the slow pass


def _open_kind(p, r):
    kind, v = p.read_obj(r)
    if kind != "obj":
        return None
    P, i = p.C.obj(v)
    if P is None:
        return None
    if P.class_of(i) == "Class":
        Q, ci = P, i
    else:
        Q, ci = p.C.resolve(P, P.exports[i][0])
        if Q is None:
            return None
    return p.kind([Q, ci])
