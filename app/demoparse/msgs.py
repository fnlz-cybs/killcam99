"""HUD messages of a demo without the game: every ReceiveLocalizedMessage / ClientMessage the
recording player got, with names of the players they are about (from the replicated
PlayerReplicationInfo actors), in the shape the UT scan writes (see parse_scan_log)."""
import sys, time, json
from dem import Parse

CTF_COLORS = ["red", "blue", "green", "gold"]


class Collector:
    def __init__(self):
        self.msgs = []
        self.pri = {}          # channel -> {"name":, "team":}
        self.team = {}         # channel -> team index (TeamInfo)
        self.pawn_pri = {}     # pawn channel -> PRI channel
        self.flag_team = {}    # channel of a CTFFlag -> team
        self.recorder = None   # pawn channel of the recording player
        self.total = 0.0
        self.map = None
        self._base = {}

    def on_open(self, p, ch, st):
        pass

    def on_prop(self, p, ch, st, name, el, v):
        cls = st[3]
        if name == "PlayerName":
            self.pri.setdefault(ch, {})["name"] = v
        elif name == "Team" and "replicationinfo" in cls.lower():
            self.pri.setdefault(ch, {})["team"] = v
        elif name == "Team" and "flag" in cls.lower():
            self.flag_team[ch] = v
        elif name == "bIsFemale" and "replicationinfo" in cls.lower():
            self.pri.setdefault(ch, {})["female"] = v
        elif name == "TeamIndex":
            self.team[ch] = v
        elif name == "PlayerReplicationInfo" and v and v[0] == "ch":
            self.pawn_pri[ch] = v[1]

    def obj_name(self, p, v):
        if not v:
            return None
        if v[0] == "obj":
            P, i = p.C.obj(v[1])
            return f"{P.name}.{P.exports[i][3]}" if P else None
        st = p.ch.get(v[1])
        return st[3] if st else None

    def on_rpc(self, p, ch, st, name, args):
        if name not in ("ReceiveLocalizedMessage", "ClientReceiveLocalizedMessage"):
            return
        self.recorder = ch
        cls = self.obj_name(p, args.get("Message")) or "?"
        base = self.base_kind(p, args.get("Message"))
        sw = args.get("Switch", 0)
        none = lambda v: None if not v or v == ("ch", 0) else v   # channel 0 = None
        pri1 = none(args.get("RelatedPRI_1")); pri2 = none(args.get("RelatedPRI_2")); opt = none(args.get("OptionalObject"))
        who = self.pri.get(pri1[1], {}).get("name", "") if pri1 and pri1[0] == "ch" else ""
        victim = self.pri.get(pri2[1], {}).get("name", "") if pri2 and pri2[0] == "ch" else ""
        rec_pri = self.pawn_pri.get(ch)
        recorder = bool(pri1 and pri1[0] == "ch" and pri1[1] == rec_pri and rec_pri is not None)
        team = None
        if opt and opt[0] == "ch":
            team = self.team.get(opt[1], self.flag_team.get(opt[1]))
            ost = p.ch.get(opt[1]); on = (ost[3] if ost else "").lower()
            if team is None and on.endswith("teaminfo"):
                team = 0  # TeamIndex 0 is the default, so it is never sent
            if team is None:  # a flag whose Team is its class default (never replicated): from the name
                for k, col in COLOR.items():
                    if col in on:
                        team = k; break
        self.msgs.append({"t": round(p.t, 6), "where": "hud", "class": cls, "switch": sw, "recorder": recorder,
                          "who": who, "victim": victim, "team": team, "base": base,
                          "pri1": pri1[1] if pri1 and pri1[0] == "ch" else None,
                          "pri2": pri2[1] if pri2 and pri2[0] == "ch" else None, "rec_pri": rec_pri,
                          "female2": bool(self.pri.get(pri2[1], {}).get("female")) if pri2 and pri2[0] == "ch" else False,
                          "opt": self.obj_name(p, opt) if opt else None})

    BASES = ("DeathMessagePlus", "KillerMessagePlus", "VictimMessage", "KillingSpreeMessage", "FirstBloodMessage",
             "CTFMessage", "CTFMessage2", "MultiKillMessage", "DecapitationMessage", "LocalMessagePlus", "LocalMessage")

    def base_kind(self, p, v):
        """nearest Botpack/Engine message class this class derives from (mods subclass those)"""
        if not v or v[0] != "obj":
            return None
        P, i = p.C.obj(v[1])
        key = (P.name, i) if P else None
        if key in self._base:
            return self._base[key]
        out = None; Q, c = P, i; n = 0
        while Q is not None and n < 12:
            nm = Q.exports[c][3]
            if nm in self.BASES[:-2]:
                out = nm; break
            low = nm.lower()  # mods that rewrite a message from scratch keep its name
            hit = "DeathMessagePlus" if "deathmessage" in low else None
            if hit:
                out = hit; break
            Q, c = p.C.super_of(Q, c); n += 1
        self._base[key] = out
        return out


def read(path, lean=True):
    c = Collector()
    p = Parse(path, on_rpc=c.on_rpc, on_prop=c.on_prop, on_open=c.on_open, lean=lean)
    t0 = time.time()
    p.run()
    c.total = p.t
    c.took = time.time() - t0
    c.errors = p.errors
    c.bunches = p.bunches
    c.welcome = p.welcome
    return c


if __name__ == "__main__":
    c = read(sys.argv[1])
    print(f"took {c.took:.1f}s, {len(c.msgs)} messages, errors {c.errors}, total {c.total:.2f}")
    for m in c.msgs[:20]:
        print(m)


COLOR = {0: "red", 1: "blue", 2: "green", 3: "gold"}
SPREE = ["is on a killing spree!", "is on a rampage!", "is dominating!", "is unstoppable!", "is Godlike!",
         "is Wicked Sick!"]


def render(m):
    """The HUD text of a message, as Botpack's GetString builds it (mods inherit these)."""
    b, sw, who, vic = m.get("base"), int(m["switch"]), m.get("who", ""), m.get("victim", "")
    col = COLOR.get(m.get("team"))
    if b == "CTFMessage":
        if col is None:
            return ""
        return {0: f"{who} captured the {col} flag!  The {'blue' if col == 'red' else 'red'} team scores!",
                1: f"{who} returns the {col} flag!", 2: f"{who} dropped the {col} flag!",
                3: f"The {col} flag was returned!", 4: f"{who} has the {col} flag!", 5: f"The {col} flag was returned!",
                6: f"{who} has the {col} flag!"}.get(sw, "")
    if b == "KillingSpreeMessage":
        if m.get("pri2") is None:
            return f"{who} {SPREE[sw]}" if who and 0 <= sw < len(SPREE) else ""
        if who:
            return f"{who}'s killing spree was ended by {vic}"
        return f"{vic} was looking good till " + ("she killed herself!" if m.get("female2") else "he killed himself!")
    if b == "FirstBloodMessage":
        return f"{who} drew first blood!" if who else ""
    if b == "DecapitationMessage":
        return "Head Shot!!"
    if b == "DeathMessagePlus":
        return f"{who} killed {vic}" if sw == 0 else (f"{vic} died" if vic else "")
    if b == "MultiKillMessage":
        return {1: "Double Kill!", 2: "Multi Kill!", 3: "ULTRA KILL!!"}.get(sw, "M O N S T E R  K I L L !!!")
    return m.get("text", "")


def to_scan(c, player=""):
    """Messages in the UT scan's shape, with the ones the client makes itself added
    (DeathMessagePlus.ClientReceive: 'You killed X' / 'You were killed by X')."""
    out = []
    for m in c.msgs:
        base = m.get("base")
        if base == "CTFMessage2" or "newctfmessages" in m["class"].lower() or "hitfeedback" in m["class"].lower():
            continue  # the HUD makes these itself (flag status); not part of the scan's meaning
        text = render(m)
        rec_pri = m.get("rec_pri")
        if base == "DeathMessagePlus" and rec_pri is not None:
            if m.get("pri1") == rec_pri and m.get("pri2") != rec_pri:
                out.append({"t": m["t"], "where": "hud", "class": "Botpack.KillerMessagePlus", "switch": m["switch"],
                            "recorder": True, "who": m["who"], "text": f"You killed {m['victim']}" if m["switch"] == 0 else ""})
            elif m.get("pri2") == rec_pri and m.get("pri1") != rec_pri:
                out.append({"t": m["t"], "where": "hud", "class": "Botpack.VictimMessage", "switch": 0,
                            "recorder": False, "who": m["who"], "text": f"You were killed by {m['who']}!"})
        out.append({"t": m["t"], "where": "hud", "class": m["class"], "switch": m["switch"],
                    "recorder": m["recorder"], "who": m["who"], "text": text})
    return out
