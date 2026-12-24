"""GUID -> package file, for reading class layouts. Read-only: files are only opened for reading.

Where it looks: the game folder Killcam uses, the other Killcam / UT folders below, and the app's
package catalog (ut_library.locate). The index keeps (size, mtime) per file, so a package that
arrived since the last run (copied in by the converter, downloaded) is picked up on the next miss."""
import os, struct, json, threading
from pathlib import Path

SUBS = ["System", "Maps", "Textures", "Sounds", "Music", "Cache", "System64"]
EXTS = {".u", ".uxx", ".unr", ".utx", ".uax", ".umx"}
# extra folders to read (tests, other tools): KC_PKG_ROOTS=folder;folder
EXTRA_ROOTS = [r for r in os.environ.get("KC_PKG_ROOTS", "").split(os.pathsep) if r]
_LOCK = threading.Lock()
_IDX = None          # guid -> path
_SEEN = None         # path -> [size, mtime, guid|None]
def _cache_file():
    try:
        import kc_config as cfg
        return cfg.out() / "_work" / "guid_index.json"
    except Exception:
        return Path(__file__).with_name("guid_index.json")


_CACHE = _cache_file()


def roots():
    out = []
    g = os.environ.get("KC_GAME_DIR")           # the game folder of this run (set by the converter)
    if g:
        out.append(Path(g))
    try:
        import kc_config as cfg  # the app's own folders when run inside Killcam
        if not g and cfg.game():
            out.append(Path(cfg.game()))
        packs = cfg.APP / "packs"
        if packs.is_dir():
            out += [p for p in packs.iterdir() if p.is_dir()]
        for p, _why in cfg.ut_installs():
            out.append(Path(p))
    except Exception:
        pass
    out += [Path(r) for r in EXTRA_ROOTS]
    seen, res = set(), []
    for r in out:
        k = str(r).lower()
        if k not in seen and r.is_dir():
            seen.add(k); res.append(r)
    return res


def _guid_of(f):
    with open(f, "rb") as fh:
        h = fh.read(64)
        if len(h) < 52 or struct.unpack_from("<I", h, 0)[0] != 0x9E2A83C1:
            return None
        ver = struct.unpack_from("<H", h, 4)[0]
        if ver < 68:  # old header: heritage table, the last entry is the GUID
            hc, ho = struct.unpack_from("<II", h, 36)
            fh.seek(ho + 16 * (hc - 1)); g = fh.read(16)
        else:
            g = h[36:52]
    return "".join("%08X" % x for x in struct.unpack("<4I", g))  # as UT prints it


def _refresh():
    """read the header of every package file not seen with this size and date"""
    global _IDX, _SEEN
    changed = False
    for r in roots():
        for s in SUBS:
            d = r / s
            if not d.is_dir():
                d = r if s == "System" and any(r.glob("*.u")) else None   # a pack: files at the top
            if d is None or not d.is_dir():
                continue
            try:
                it = list(os.scandir(d))
            except OSError:
                continue
            for e in it:
                if os.path.splitext(e.name)[1].lower() not in EXTS:
                    continue
                try:
                    st = e.stat()
                except OSError:
                    continue
                p = e.path.replace("\\", "/")
                old = _SEEN.get(p)
                if old and old[0] == st.st_size and old[1] == int(st.st_mtime):
                    continue
                try:
                    g = _guid_of(p)
                except OSError:
                    g = None
                _SEEN[p] = [st.st_size, int(st.st_mtime), g]; changed = True
                if g:
                    _IDX.setdefault(g, p)
    if changed:
        try:
            _CACHE.parent.mkdir(parents=True, exist_ok=True)
            tmp = _CACHE.with_suffix(".%d.tmp" % os.getpid())
            tmp.write_text(json.dumps({"v": 2, "seen": _SEEN}))
            os.replace(tmp, _CACHE)
        except OSError:
            pass


def _load():
    global _IDX, _SEEN
    if _IDX is not None:
        return
    _IDX, _SEEN = {}, {}
    try:
        j = json.loads(_CACHE.read_text())
        if j.get("v") == 2:
            _SEEN = j["seen"]
    except (OSError, ValueError, AttributeError):
        pass
    for p, (_sz, _mt, g) in _SEEN.items():
        if g and os.path.exists(p):
            _IDX.setdefault(g, p)


def find(guid):
    with _LOCK:
        _load()
        p = _IDX.get(guid)
        if p and os.path.exists(p):
            return p
        _refresh()
        p = _IDX.get(guid)
        if p and os.path.exists(p):
            return p
    try:
        import ut_library
        q = ut_library.locate(guid)
        if q:
            return str(q)
    except Exception:
        pass
    return None


class _Index(dict):
    """old interface: index().get(guid)"""
    def get(self, k, default=None):
        return find(k) or default


def index():
    return _Index()


def refresh_now():
    """bring the index up to date once (the converter does this before starting its workers,
    so they do not each read every package header)"""
    with _LOCK:
        _load()
        _refresh()
    return len(_IDX)
