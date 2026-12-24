"""Fast lean pass: numpy finds every bunch of a demo, then Python touches only the bunches that
matter (control channel, opens/closes, kept classes, reliable bunches of pawns and the first few
unreliable ones of each pawn, which is all the recorder test needs).

How the time is kept low (measured steps: bench/RESULTS.md):
- split():  the packets form a chain (each one says how long it is). The chain is followed at many
            places of the file at once; every piece has to end exactly where the next one began, so
            the result is the same as following it from the start.
- _walk():  packets are decoded side by side, one bunch of each per step. One table lookup on the
            first 14 bits of a bunch gives its header length and whether it matters.
- _Pass:    the opens and closes are followed while the packets are decoded, so the bunches of
            channels nobody needs (over 95%) are dropped at once instead of kept for later.

Same result as Parse(lean=True).run(); falls back to it when something is not settled
(a recorder pawn whose PlayerReplicationInfo was not seen in its first bunches)."""
import os
import struct
import numpy as np

from bits import BR
from dem import Parse, MAX_CHSEQ

PAWN_UNREL = 64      # unreliable bunches of a pawn channel looked at (trial is 40)
CHUNK = 16384        # packets decoded per numpy pass (small enough for the CPU's cache)
PASS_A = 0.6         # share of the reading time before pass B (for the progress shown)
MAX_PACKET = 4096    # bytes; demos have 512 at most
MAX_FRAMES = 5000    # from one packet to the next; demos have 9 at most
PIECE = 1 << 18      # bytes per piece when the packet chain is followed in pieces
_REC = struct.Struct("<iIII")


def read_file(path):
    """the demo's bytes followed by 16 zero bytes (64-bit reads near the end stay inside)"""
    n = os.path.getsize(path)
    a = np.empty(n + 16, dtype=np.uint8)
    mv = memoryview(a)
    got = 0
    with open(path, "rb", buffering=0) as fh:
        while got < n:
            k = fh.readinto(mv[got:min(n, got + (1 << 24))])
            if not k:
                break
            got += k
    a[got:] = 0
    return a[:got + 16]


# ---------------- packets ----------------

def _chain(d, o, stop, n):
    """packet offsets from o on, one after the other, up to 'stop'; and where the chain went on"""
    offs = []; ap = offs.append; up = _REC.unpack_from
    while o < stop and o + 16 <= n:
        ap(o)
        o += 16 + up(d, o)[3]
    return offs, o


def _sync(w, x, n):
    """a place at or after x that looks like the start of a packet (checked by the caller)"""
    o = np.arange(x, min(x + 3000, n - 16), dtype=np.int64)
    fr0 = w[o].astype(np.int64)
    p = o
    for _ in range(4):                       # four packets in a row with sane lengths and frame numbers
        ln = w[p + 12]
        ok = ln < 4096
        o, p, fr0, ln = o[ok], p[ok], fr0[ok], ln[ok]
        q = p + 16 + ln
        ok = q + 16 <= n
        o, p, fr0, q = o[ok], p[ok], fr0[ok], q[ok]
        fr1 = w[q].astype(np.int64)
        ok = (fr1 >= fr0) & (fr1 - fr0 < 5000)
        o, p, fr0 = o[ok], q[ok], fr1[ok]
        if not o.size:
            return -1
    return int(o[0])


def packet_offsets(a, n):
    """byte offset of every packet header"""
    d = memoryview(a)
    w = np.ndarray((max(0, n - 3),), dtype="<u4", buffer=a, strides=(1,))
    starts = [0]
    if n > 4 * PIECE:
        for x in range(PIECE, n - PIECE, PIECE):
            s = _sync(w, x, n)
            if s > starts[-1]:
                starts.append(s)
    if len(starts) < 4:
        return np.array(_chain(d, 0, n, n)[0], dtype=np.int64)
    st = np.array(starts, dtype=np.int64)
    stop = np.append(st[1:], n)
    k = np.arange(st.size); o = st.copy(); e = stop
    end_at = np.zeros(st.size, dtype=np.int64)
    rows, who = [], []
    while k.size > 8:
        rows.append(o); who.append(k)
        o = o + 16 + w[o + 12]
        on = (o < e) & (o + 16 <= n)
        if not on.all():
            end_at[k[~on]] = o[~on]
            k, o, e = k[on], o[on], e[on]
    for i, oi, ei in zip(k.tolist(), o.tolist(), e.tolist()):   # the last few pieces
        r, z = _chain(d, oi, ei, n)
        rows.append(np.array(r, dtype=np.int64)); who.append(np.full(len(r), i)); end_at[i] = z
    rows = np.concatenate(rows); who = np.concatenate(who)
    # Every piece must end exactly on the next one's start. One that does not started on a false
    # place: it is followed again from where the piece before it really ended.
    if (end_at[:-1] == st[1:]).all():
        rows.sort()
        return rows
    out = []; at = 0
    for i in range(st.size):
        if at == st[i]:
            r = np.sort(rows[who == i]); at = int(end_at[i])
        elif at < stop[i]:
            r, at = _chain(d, at, int(stop[i]), n)
            r = np.array(r, dtype=np.int64)
        else:
            continue
        out.append(r)
    return np.concatenate(out)


def split(a):
    """packet data offsets and lengths. a: the demo followed by 16 zero bytes"""
    n = len(a) - 16
    offs = packet_offsets(a, n)
    if not offs.size:
        return offs, offs
    w = np.ndarray((n - 3,), dtype="<u4", buffer=a, strides=(1,))
    return offs + 16, np.minimum(w[offs + 12].astype(np.int64), n - (offs + 16))


def whole(a, po, L):
    """How many of the packets are sound: the last one may be cut off, and after a damaged length the
    chain runs into something that is no packet (length or frame number out of range)."""
    n = len(a) - 16
    if not po.size:
        return 0, n > 0
    w = np.ndarray((n - 3,), dtype="<u4", buffer=a, strides=(1,))
    ln = w[po - 4]; fr = w[po - 16].astype(np.int64)
    bad = ln > MAX_PACKET
    bad[1:] |= np.abs(np.diff(fr)) > MAX_FRAMES
    if bad.any():
        k = int(np.argmax(bad))
        # a last packet with a sane length that the file does not hold whole is a cut, not damage
        return k, True
    return len(po) - bool(ln[-1] > L[-1]), False


def packet_times(a, po):
    """time stamps of the packets whose data starts at 'po'"""
    w = np.ndarray((len(a) - 3,), dtype="<u4", buffer=a, strides=(1,))
    B = w[po - 12]; C = w[po - 8]
    return np.where(C == 0, 0.0, np.ldexp(1 + (B & 0x7fffff) / 8388608.0, (C >> 20).astype(np.int32) - 127))


# ---------------- bunches ----------------

_BITLEN = np.array([int(i).bit_length() for i in range(256)], dtype=np.int64)


def _tables():
    """by the first 14 bits of a bunch: header length, mask for the data length (0 for an ack), and
    1 when the bunch is reliable, opens or closes a channel, or is on the control channel"""
    i = np.arange(1 << 14)
    ack = i & 1; c = (i >> 1) & 1
    op = c & (i >> 2); cl = c & (i >> 3)
    rel = np.where(c == 1, i >> 4, i >> 2) & 1
    ch9 = np.where(c == 1, i >> 5, i >> 3) & 511
    ln = 1 + 1 + 2 * c + 1 + 9 + (ch9 < 511) + 10 * rel + 3 * (rel | op) + 12
    ln = np.where(ack == 1, 15, ln)
    mask = np.where(ack == 1, 0, 4095)
    ctl = (ack == 0) & ((op | cl | rel) == 1)
    return ln.astype(np.int64), mask.astype(np.int64), ctl


_HLEN, _MASK, _CTL = _tables()


def _fields(w):
    """open, close, reliable, channel, sequence, type of bunches from their first 64 bits"""
    c = (w >> 1) & 1
    op = (w >> 2) & c; cl = (w >> 3) & c
    h = w >> (2 + 2 * c)
    rel = h & 1; h = h >> 1
    ch = h & 511
    has10 = (ch < 511).astype(np.int64)
    ch = ch | (((h >> 9) & has10) << 9)
    h = h >> (9 + has10)
    seq = np.where(rel == 1, h & 1023, -1); h = h >> (10 * rel)
    typ = np.where((rel | op) == 1, h & 7, -1)
    return op, cl, rel, ch, seq, typ


def _walk(W, pos, end):
    """All bunches of some packets. Returns (bit offset, first 64 bits, data length) of those that
    matter by themselves (_CTL, or channel 0), and (bit offset, data length, channel) of the others."""
    cg, cw, cn = [], [], []
    ug, un, uc = [], [], []
    while pos.size:
        w = W[pos >> 3] >> (pos & 7)
        k = w & 16383
        hl = _HLEN[k]; m = _MASK[k]
        nb = (w >> (hl - 12)) & m
        nxt = pos + hl + nb
        good = nxt <= end
        ctl = _CTL[k]
        # the channel of an unreliable bunch without open/close (two bits further after a control bit)
        ch = (w >> (3 + (w & 2))) & 1023
        ch = np.where((ch & 511) == 511, 511, ch)
        ctl = ctl | ((ch == 0) & (k & 5 == 0))
        s = np.nonzero(good & ctl)[0]
        if s.size:
            cg.append(pos[s]); cw.append(w[s]); cn.append(nb[s])
        s = np.nonzero(good & ~ctl & (m != 0))[0]
        ug.append(pos[s]); un.append(nb[s]); uc.append(ch[s])
        on = np.nonzero(nxt < end)[0]
        pos = nxt[on]; end = end[on]
    cat = lambda v: np.concatenate(v) if v else np.zeros(0, np.int64)
    return cat(cg), cat(cw), cat(cn), cat(ug), cat(un), cat(uc)


def _open_kind(p, r):
    try:
        kind, v = p.read_obj(r)
    except IndexError:          # damaged, or a package is missing and every object number is off
        return None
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


def run_lean(p: Parse):
    """Parse.run for lean mode, on bunches found with numpy"""
    a = read_file(p.path)
    d = memoryview(a)
    po, L = split(a)
    n, p.damaged = whole(a, po, L)
    p.left = len(a) - 16 - (int(po[n - 1] + L[n - 1]) if n else 0)      # bytes at the end not read
    po, L = po[:n], L[:n]
    if p.damaged:
        p.errors += 1
    W = np.ndarray((len(a) - 7,), dtype="<i8", buffer=a, strides=(1,))
    ok = L > 0
    last = np.zeros(len(po), dtype=np.int64)
    last[ok] = a[po[ok] + L[ok] - 1]
    size = (L - 1) * 8 + _BITLEN[last] - 1               # the last set bit marks the packet's end
    pk = np.nonzero(ok & (last > 0) & (size > 14))[0]
    first = po[pk] * 8                                    # first bit of each packet with bunches
    from_bytes = int.from_bytes

    def data(g, hl, nb):
        """bit reader on one bunch's data"""
        s = g + hl; e = s + nb; b = s >> 3
        raw = d[b:(e + 7) >> 3]
        r = BR(raw, e - (b << 3), from_bytes(raw, "little"))
        r.pos = s & 7
        return r

    inseq = {}
    state = p._open_state
    keep_ch = np.zeros(1024, dtype=bool)      # channels whose unreliable bunches are kept for pass B
    pawn_n = {}                               # pawn channel -> unreliable bunches seen (0 in its first chunk)
    ev = []                                   # accepted opens: (channel, bit offset, is pawn)
    todo = []                                 # bunches for pass B: (bit offset, header, data, ch, op, cl, rel, typ)
    U = []                                    # the same for unreliable ones, as arrays
    report = getattr(p, "on_progress", None)

    for c0 in range(0, pk.size, CHUNK):
        idx = pk[c0:c0 + CHUNK]
        base = first[c0:c0 + CHUNK]
        cg, cw, cn, ug, un, uc = _walk(W, base + 14, base + size[idx])
        p.bunches += cg.size + ug.size
        # ---- pass A: control channel, reliable duplicates, which class each channel opens with
        fresh = set()
        if cg.size:
            o = np.argsort(cg)
            cg, cw, cn = cg[o], cw[o], cn[o]
            hl = _HLEN[cw & 16383]
            cols = [x.tolist() for x in (cg, hl, cn, *_fields(cw))]
            for g, h, nb, op, cl, rel, ch, seq, typ in zip(*cols):
                if ch == 0:
                    p.control(data(g, h, nb))
                    continue
                if rel:
                    la = inseq.get(ch)
                    if la is not None and (((seq - la) % MAX_CHSEQ) > MAX_CHSEQ // 2 or seq == la):
                        continue
                    if la is not None and (seq - la) % MAX_CHSEQ != 1:
                        p.gaps += 1
                    inseq[ch] = seq
                if op and ch not in state:
                    kind = state[ch] = _open_kind(p, data(g, h, nb))
                    if kind is None:           # an actor of no known class: nothing of it can be read
                        p.errors += 1
                    pawn_n.pop(ch, None)
                    ev.append((ch, g, kind == "pawn", kind in ("keep", "pawn")))
                    if kind in ("keep", "pawn"):
                        fresh.add(ch); keep_ch[ch] = True
                        if kind == "pawn":
                            pawn_n[ch] = 0
                if state.get(ch) in ("keep", "pawn"):
                    todo.append((g, h, nb, ch, op, cl, rel, typ))
                if cl:
                    state.pop(ch, None); inseq.pop(ch, None)
        # ---- unreliable bunches: only those of kept channels
        s = np.nonzero(keep_ch[uc])[0]
        if s.size:
            U.append((ug[s], un[s], uc[s]))
        if pawn_n:                             # a pawn needs its first PAWN_UNREL only
            n_ch = np.bincount(uc[s], minlength=1024)
            for ch in [c for c in pawn_n if c not in fresh]:
                pawn_n[ch] += int(n_ch[ch])
                if pawn_n[ch] >= PAWN_UNREL:
                    keep_ch[ch] = False; del pawn_n[ch]
        for ch in np.nonzero(keep_ch)[0].tolist():      # closed: nothing more to keep
            if state.get(ch) not in ("keep", "pawn"):
                keep_ch[ch] = False; pawn_n.pop(ch, None)
        if report:
            report(int((po[idx[-1]] + L[idx[-1]]) * PASS_A))

    # ---- which open each unreliable bunch belongs to: binary search against the (few) opens
    if U and ev:
        ug, un, uc = (np.concatenate([u[k] for u in U]) for k in range(3))
        o = np.argsort(ug); ug, un, uc = ug[o], un[o], uc[o]
        N = np.int64(len(a)) * 8
        ec, eg, ep, ek = (np.array(x) for x in zip(*ev))
        ke = ec.astype(np.int64) * N + eg
        o = np.argsort(ke); ke, ec, ep, ek = ke[o], ec[o], ep[o], ek[o]
        at = np.searchsorted(ke, uc * N + ug, side="right") - 1
        sel = (at >= 0) & (ec[at] == uc) & ek[at]
        pawn = np.nonzero(sel & ep[at])[0]
        if pawn.size:
            q = pawn[np.argsort(at[pawn], kind="stable")]
            g = at[q]
            f = np.r_[0, np.nonzero(np.diff(g))[0] + 1]
            rank = np.arange(g.size) - np.repeat(f, np.diff(np.r_[f, g.size]))
            sel[q[rank >= PAWN_UNREL]] = False
        s = np.nonzero(sel)[0]
        hl = _HLEN[W[ug[s] >> 3] >> (ug[s] & 7) & 16383]
        z = [0] * s.size
        todo += zip(ug[s].tolist(), hl.tolist(), un[s].tolist(), uc[s].tolist(), z, z, z, [-1] * s.size)
        todo.sort()
    p.skipped_by_header = p.bunches - len(todo)

    # ---- pass B: decode what is left, in stream order
    chs, mine, need, skip, quiet = p.ch, p.mine, p.need_unrel, p.skip, p.quiet
    times = []
    if todo:
        k = np.searchsorted(first, np.array([x[0] for x in todo], dtype=np.int64), side="right") - 1
        times = packet_times(a, po[pk[k]]).tolist()
    size = len(a) - 16
    for i, ((g, h, nb, ch, op, cl, rel, typ), t) in enumerate(zip(todo, times)):
        if report and not i & 2047:
            report(int(size * (PASS_A + (1 - PASS_A) * i / len(todo))))
        if ch in skip:
            if cl: skip.discard(ch)
            continue
        if not rel and not op and (ch in mine and ch not in need or ch in quiet):
            continue
        if typ == 2 or ch in chs or typ < 0:
            p.t = t or p.t
            try:
                p.actor_bunch(ch, op, cl, data(g, h, nb))
            except (IndexError, ValueError):
                p.errors += 1
    p.t = 0.0                                  # the demo's length: the last time stamp in it
    for e in range(len(po), 0, -1000):
        tp = packet_times(a, po[max(0, e - 1000):e])
        if (tp > 0).any():
            p.t = float(tp[tp > 0][-1])
            break
    return not need     # False: a recorder's PlayerReplicationInfo never seen -> use the slow pass
