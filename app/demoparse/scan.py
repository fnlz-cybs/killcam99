"""Direct demo scan: the same result as the UT scan (parse_scan_log), read straight from the .dem
file in Python, without starting UT.

    py demoparse/scan.py <demo.dem> [more.dem ...]      prints a summary per demo
"""
import sys, time, re, json
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

from msgs import Collector, to_scan          # noqa: E402
from dem import Parse                        # noqa: E402
from uscript import Script                   # noqa: E402

VERSION = 1


class _Col(Collector):
    PROPS = Collector.PROPS + ("TimeDilation",)

    def __init__(self):
        super().__init__()
        self.td = []           # [(time, TimeDilation)] of the level

    def on_prop(self, p, ch, st, name, el, v):
        if name == "TimeDilation" and st[3] == "LevelInfo":
            self.td.append((p.t, v))
        super().on_prop(p, ch, st, name, el, v)


def _pkg_names(p):
    return {id(P): name for name, P, _b, _n in p.C.pkgs if P is not None}


def _script_multikill(P, ci, C, depth=0):
    """Which multi kill message class the death message class's ClientReceive names in its compiled
    code ('Package.Class'), following the class chain when the function is inherited."""
    from upkg import rd_ci
    if P is None or depth > 8:
        return None
    for j, e in enumerate(P.exports):
        if e[3] == "ClientReceive" and e[2] == ci + 1 and P.class_of(j) == "Function":
            data = P.d[e[6]:e[6] + e[5]] if e[5] else b""
            for k in range(len(data) - 1):
                if data[k] != 0x20:         # EX_ObjectConst <object>
                    continue
                try:
                    ref, _ = rd_ci(data, k + 1)
                except IndexError:
                    continue
                nm = P.ref_name(ref) if ref else None
                if nm and nm.lower().endswith("multikillmessage"):
                    if ref > 0:
                        return (P, nm)                  # a class of this package
                    full = P.ref_full(ref) or ""
                    if full.lower().endswith("." + nm.lower()):
                        return (None, full)
            break
    Q, si = C.super_of(P, ci)
    return _script_multikill(Q, si, C, depth + 1) if Q is not None and Q.class_of(si) == "Class" else None


def _multikill_class(msgs, p):
    """The multi kill announcer the playing client shows: the class the death message class's
    ClientReceive names (2k4Combos' DDeathMessagePlus -> its MMultiKillMessage, IG+ -> Botpack's,
    SmartCTF's enhanced one -> its own). That message is made on the client, so it is not in the demo."""
    names = {id(P): n for n, P, _b, _c in p.C.pkgs if P is not None}
    seen = []
    for m in msgs:
        if "deathmessage" in m["class"].lower() and m.get("recorder") and m["class"] not in seen:
            seen.append(m["class"])
    for full in seen:
        pk, _, cl = full.partition(".")
        P = next((Q for n, Q, _b, _c in p.C.pkgs if Q is not None and n == pk), None)
        if P is None:
            continue
        ci = next((j for j, e in enumerate(P.exports) if e[3] == cl and P.class_of(j) == "Class"), None)
        if ci is None:
            continue
        got = _script_multikill(P, ci, p.C)
        if got:
            Q, nm = got
            if Q is not None:
                return names.get(id(Q), Q.name) + "." + nm
            gp, _, gc = nm.partition(".")
            Q = p.C.by_name.get(gp.lower())
            return (names.get(id(Q), gp) if Q is not None else gp) + "." + gc
    return "Botpack.MultiKillMessage"


def _class_ref(p, full):
    """(package, export index) of a class by the name the game prints, or None"""
    pk, _, cl = full.partition(".")
    P = next((Q for n, Q, _b, _c in p.C.pkgs if Q is not None and n.lower() == pk.lower()), None)
    i = P.find(0, cl, "Class") if P is not None else None
    return (P, i) if i is not None and P.class_of(i) == "Class" else None


def _client_multikills(msgs, p, speed, U):
    """Multi kill messages as the client shows them (DeathMessagePlus.ClientReceive: a kill less
    than 3 game seconds after the previous one raises the level). The converter recomputes them
    from the kill times anyway (derive_multikills); these say which announcer scheme the demo has."""
    cls = _multikill_class(msgs, p)
    table = U.MULTIKILL_TABLES.get(cls.split(".")[-1].lower(), U.MULTIKILL_TABLES["multikillmessage"])
    ref = _class_ref(p, cls)
    script = Script(p.C) if ref else None
    window = 3.0 / (speed or 1.0)
    broken = U.kill_count_broken(msgs, speed or 1.0)      # dying in between starts the count over
    level, last, add = 0, -1e9, []
    for t, is_kill, _v in U.own_kills_detail(msgs):
        if not is_kill:
            level = 0
            continue
        level = level + 1 if t - last < window and not broken(last, t) else 0
        last = t
        if level:                       # the class's own text; the levels it knows no text for are silent
            text = script.text(*ref, level, None, None, None) if ref else None
            if text is None:
                text = U.display(table[level]) + "!" if table.get(level) else ""
            add.append({"t": t, "where": "hud", "class": cls, "switch": level, "recorder": False, "who": "",
                        "text": text, "client": True})
    for m in add:
        U.refresh_calls([m], "")
    msgs.extend(add)
    msgs.sort(key=lambda m: m["t"])


def direct_scan(path, player=None, on_progress=None):
    """dict in the shape of ut99_dem2video.parse_scan_log, plus 'direct': True and timings.
    on_progress(bytes) is called while the demo is read, with how far it is."""
    import ut99_dem2video as U
    path = Path(path)
    t0 = time.time()
    c = _Col()
    p = Parse(str(path), want_props=c.PROPS, on_rpc=c.on_rpc, on_prop=c.on_prop, on_open=c.on_open, lean=True)
    p.on_progress = on_progress
    p.on_restart = c.__init__
    p.run()
    took = time.time() - t0
    names = _pkg_names(p)
    # class names as the game prints them: <package as the demo names it>.<class>
    for m in c.msgs:
        pk, _, cl = m["class"].partition(".")
        P = p.C.by_name.get(pk.lower())
        if P is None:
            P = next((Q for _n, Q, _b, _c in p.C.pkgs if Q is not None and Q.name == pk), None)
        if P is not None and id(P) in names:
            m["class"] = names[id(P)] + "." + cl
    raw = to_scan(c)
    if player is None:
        player = U.demo_player(path.name)
    res = {"start": True, "end": True, "total": round(p.t, 6), "messages": [], "progress": [],
           "warnings": [], "hooked": p.hooked, "game_speed": None, "hook_version": 0,
           "direct": VERSION}
    wl = p.welcome or ""
    mm = re.search(r"LEVEL=(\S+)", wl)
    if mm:
        res["map"] = mm.group(1)
    for m in raw:
        txt = (m.get("text") or "").strip()
        if any(o["t"] == m["t"] and o["class"] == m["class"] and o["switch"] == int(m["switch"])
               and o["text"] == txt for o in res["messages"][-6:]):
            continue  # the same message twice (a later one is a real second message: resent bunches are
                      # already dropped by their sequence number)
        d = {"t": m["t"], "where": "hud", "class": m["class"], "switch": int(m["switch"]),
             "recorder": bool(m["recorder"]), "who": (m.get("who") or "").strip(), "text": txt}
        U.refresh_calls([d], player)
        res["messages"].append(d)
    # the speed that held longest; one never sent is the default 1.0
    held = {}
    for (t, v), (t2, _v) in zip(c.td, c.td[1:] + [(p.t, 0)]):
        v = round(float(v), 3); held[v] = held.get(v, 0.0) + t2 - t
    td = max(held, key=held.get) if held else 1.0
    res["game_speed"] = td if 0.5 <= td <= 2.5 else 1.0
    _client_multikills(res["messages"], p, res["game_speed"], U)
    if len(res["messages"]) > 1:
        U.derive_multikills(res["messages"], res["game_speed"])
    if p.missing:
        res["warnings"].append("WARN packages not found: " + ", ".join(sorted(set(p.missing))))
    if p.errors:
        res["warnings"].append(f"WARN {p.errors} parts of the demo could not be read")
    if p.C.bad:
        res["warnings"].append("WARN fields that could not be read: " + ", ".join(sorted(".".join(b) for b in p.C.bad)))
    if p.gaps:
        res["warnings"].append(f"WARN data is missing at {p.gaps} places in the demo")
    if p.left:
        res["warnings"].append(f"WARN the demo is {'damaged' if p.damaged else 'cut off'}: its last {p.left} bytes are not read")
    res.update(demo=path.name, seconds=round(took, 2), stalled=False, demo_path=str(path),
               parse_errors=p.errors + p.gaps + len(p.C.bad), missing_packages=sorted(set(p.missing)))
    return res


if __name__ == "__main__":
    for a in sys.argv[1:]:
        r = direct_scan(a)
        own = [m for m in r["messages"] if m.get("call") and m.get("own")]
        print(f"{Path(a).name[:60]:60} {r['total']:7.1f}s demo in {r['seconds']:5.2f}s "
              f"({r['total'] / max(r['seconds'], 1e-6):6.0f}x) {len(r['messages'])} msgs, {len(own)} own calls, "
              f"speed {r['game_speed']}, errors {r['parse_errors']}, missing {r['missing_packages']}")
