r"""Killcam '99: where everything lives, and how the game folder is used.

An installed copy looks like this; only the first three are meant to be seen:

    Killcam99\
      Killcam99.bat          start here
      README.txt             the manual
      Clips\                 finished videos, all together; rejected ones in Rejected\
                             (before 1.4.0: Demos\<kind>\, Recordings\<kind>\; those clips stay there)
      app\                   (hidden) everything else:
        *.py, *.html          the program          (APP)
        python\, tools\       portable Python, ffmpeg
        hook\, UT2VidHook\    the in-game add-on (built, source)
        packs\base\           packages that ship  (PACKS); packs\downloads: found online
        UT\                   the separate copy of the game, in copy mode
        data\                 settings.json, package index, manifest, log  (DATA)
          work\               scans, temporary recordings, bookkeeping   (out())

A developer folder (this file not inside a folder called "app") keeps everything in one place.
Settings keys: game_folder, game_mode, setup_done, clips_folder, source_folder.
"""
from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path

APP_NAME = "Killcam '99"
APP_ID = "killcam99"
VERSION = "1.4.0"

APP = Path(__file__).resolve().parent
INSTALLED = APP.name.lower() == "app"
ROOT = APP.parent if INSTALLED else APP     # the folder the player sees
DATA = APP / "data" if INSTALLED else APP
WORK = DATA / "work"
LOG = DATA / "killcam.log" if INSTALLED else APP / "ut2vid_log.txt"
PACKS = APP / "packs"
BASE_PACK = PACKS / "base"
DOWNLOADS = PACKS / "downloads"
TOOLS = APP / "tools"
COPY_DIR = APP / "UT"                       # where the "separate copy" lives
MANIFEST = DATA / "direct_manifest.json"     # what was added to the player's own UT folder
HOOK_FILE = "UT2VidHook.u"
TEMP_PREFIX = "ut2vid_"                     # every temporary file the tool writes into System starts so
VIDEO_EXTS = {".mp4", ".mkv", ".m4v", ".mov", ".webm"}
DATA.mkdir(parents=True, exist_ok=True)


def settings_file() -> Path:
    return DATA / "settings.json"


def load() -> dict:
    try:
        return json.loads(settings_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save(**kv) -> dict:
    st = load()
    st.update(kv)
    for k in [k for k, v in kv.items() if v is None]:
        st.pop(k, None)
    tmp = settings_file().with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1), encoding="utf-8")
    os.replace(tmp, settings_file())
    return st


def is_ut_folder(p: Path | str | None) -> bool:
    if not p:
        return False
    p = Path(p)
    return any((p / s / "UnrealTournament.exe").is_file() for s in ("System", "System64"))


def migrate() -> None:
    """Older folders: a built copy in APP/UT from before the setup wizard counts as set up, and
    clips from the old single output folder move to the Clips folder."""
    st = load()
    if "game_folder" not in st and is_ut_folder(COPY_DIR):
        srcs = list(st.get("library_sources") or [])
        old_lib = APP / "library"
        if (old_lib / "Cache" / "cache.ini").exists() and str(old_lib) not in srcs:
            srcs.append(str(old_lib))  # the old copied library becomes one of 'your package folders'
        save(game_folder=str(COPY_DIR), game_mode="copy", setup_done=True,
             out_folder=st.get("out_folder") or str(APP / "videos"), library_sources=srcs)
    migrate_layout()
    clips().mkdir(parents=True, exist_ok=True)


def _move(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        return
    try:
        os.replace(src, dst)
    except OSError:
        shutil.move(str(src), str(dst))


def _merge(src: Path, dst: Path) -> None:
    """A bookkeeping text file: move it, or add its lines to one that is already there."""
    if not dst.exists():
        _move(src, dst)
        return
    with open(dst, "a", encoding="utf-8") as f:
        f.write(src.read_text(encoding="utf-8", errors="replace"))
    src.unlink()


def migrate_layout(log=print) -> None:
    """Before 1.1 one output folder held the clips and the work files together. Videos go to the
    Clips folder (in Demos, Recordings and Rejected, sorted as they were), the rest to data/work;
    the clip list follows."""
    st = load()
    old = st.get("out_folder")
    if not old:
        return
    old = Path(old)
    target = Path(st.get("clips_folder") or ROOT / "Clips")
    names = {"clips": "Demos", "obs_clips": "Recordings"}
    if old.is_dir():
        for sub, new in (*names.items(), ("rejected", "Rejected")):
            src = old / sub
            if not src.is_dir():
                continue
            for f in sorted(src.rglob("*")):
                if not f.is_file():
                    continue
                rel = f.relative_to(src)
                if f.suffix.lower() in VIDEO_EXTS:
                    if sub == "rejected" and rel.parts and rel.parts[0] in names:
                        rel = Path(names[rel.parts[0]], *rel.parts[1:])
                    _move(f, target / new / rel)
                elif sub in names and f.parent == src:  # parts_done.txt, done.txt, events.txt, check.txt
                    _merge(f, WORK / f.name)
        idx = old / "clip_index.json"
        if idx.exists():
            try:
                items = json.loads(idx.read_text(encoding="utf-8"))
                for x in items:
                    parts = Path(x.get("file", "")).parts
                    if parts and parts[0] in names:
                        x["file"] = str(Path(names[parts[0]], *parts[1:]))
                idx.write_text(json.dumps(items, indent=1), encoding="utf-8")
            except (OSError, ValueError):
                pass
        if not same(old, WORK):
            for f in list(old.iterdir()):
                if f.name in names or f.name == "rejected":
                    if f.is_dir() and not any(p.is_file() for p in f.rglob("*")):
                        shutil.rmtree(f, ignore_errors=True)
                    continue
                _move(f, WORK / f.name)
            try:
                old.rmdir()
            except OSError:
                pass
    save(clips_folder=str(target), out_folder=None)
    log(f"Clips are now in {target}; work files in {WORK}")


def game() -> Path | None:
    g = load().get("game_folder")
    return Path(g) if g and is_ut_folder(g) else None


def mode() -> str:
    return load().get("game_mode") or "copy"


def setup_done() -> bool:
    return bool(load().get("setup_done")) and game() is not None


def out() -> Path:
    """The work folder: scans, temporary recordings, the clip list and bookkeeping."""
    o = load().get("out_folder")  # only until migrate_layout has run
    return Path(o) if o else WORK


def clips() -> Path:
    """Where finished videos go (rejected ones in Rejected inside it)."""
    c = load().get("clips_folder")
    return Path(c) if c else ROOT / "Clips"


def same(a: Path | str | None, b: Path | str | None) -> bool:
    if not a or not b:
        return False
    try:
        return Path(a).resolve() == Path(b).resolve()
    except OSError:
        return False


def system_dir(root: Path) -> Path:
    return root / "System64" if (root / "System64" / "UnrealTournament.exe").is_file() else root / "System"


# ---------------- other UT folders on this PC: read-only package donors ----------------
# A player keeps playing in their own UT, which downloads new mod and map versions into its Cache.
# Demos recorded there need exactly those versions, so every UT folder on this PC is a place to
# copy a package version from (never written to). Cheap places are checked on every run; a
# whole-PC search (scan_pc_installs) runs once and is remembered in settings (found_installs).

UT_COMMON = ["UnrealTournament", "Games\\UnrealTournament", "UT99", "Games\\UT99", "OldUnreal\\UnrealTournament",
             "GOG Games\\Unreal Tournament GOTY", "Unreal Tournament",
             "Program Files (x86)\\Unreal Tournament", "Program Files\\Unreal Tournament",
             "Program Files (x86)\\GOG Galaxy\\Games\\Unreal Tournament GOTY",
             "Program Files (x86)\\Steam\\steamapps\\common\\Unreal Tournament",
             "Program Files\\Steam\\steamapps\\common\\Unreal Tournament",
             "SteamLibrary\\steamapps\\common\\Unreal Tournament", "OldUnreal\\Unreal Tournament"]
SCAN_SKIP = {"windows", "program files", "program files (x86)", "programdata", "$recycle.bin", "appdata",
             "system volume information", "node_modules", ".git", "__pycache__", "site-packages", "winsxs",
             "recovery", "$windows.~bt", "$windows.~ws", "msocache", "perflogs"}
RESCAN_DAYS = 30


def home() -> Path:
    return Path(os.environ.get("USERPROFILE", str(Path.home())))


def _key(p: Path | str) -> str:
    try:
        return str(Path(p).resolve()).lower()
    except OSError:
        return str(p).lower()


def ut_root(p: Path | str | None) -> Path | None:
    """The UT folder for a path (the folder itself, or its parent when System was picked)."""
    if not p:
        return None
    p = Path(p)
    if p.name.lower() in ("system", "system64"):
        p = p.parent
    return p if is_ut_folder(p) else None


def drives() -> list[str]:
    """Fixed and removable drives (no network or CD drives)."""
    if os.name != "nt":
        return ["/"]
    import ctypes
    out = []
    try:
        mask = ctypes.windll.kernel32.GetLogicalDrives()
        for i in range(26):
            if mask & (1 << i):
                d = f"{chr(65 + i)}:\\"
                if ctypes.windll.kernel32.GetDriveTypeW(d) in (2, 3):
                    out.append(d)
    except (AttributeError, OSError):
        out = [f"{c}:\\" for c in "CDEFGH" if Path(f"{c}:\\").exists()]
    return out


def registry_installs() -> list[Path]:
    out = []
    if os.name != "nt":
        return out
    try:
        import winreg
    except ImportError:
        return out
    for root, key in [(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Unreal Technology\Installed Apps\UnrealTournament"),
                      (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Unreal Technology\Installed Apps\UnrealTournament"),
                      (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Unreal Technology\Installed Apps\UnrealTournament")]:
        try:
            with winreg.OpenKey(root, key) as k:
                out.append(Path(winreg.QueryValueEx(k, "Folder")[0]))
        except OSError:
            pass
    return out


def common_installs() -> list[Path]:
    return [Path(d) / sub for d in drives() for sub in UT_COMMON]


def desktop_installs(depth: int = 3) -> list[Path]:
    """UT folders on the Desktop (up to `depth` folders deep)."""
    base = home() / "Desktop"
    out = []
    if not base.is_dir():
        return out
    for dirpath, dirnames, _ in os.walk(base):
        here = Path(dirpath)
        if is_ut_folder(here):
            out.append(here)
            dirnames[:] = []
            continue
        if len(here.relative_to(base).parts) >= depth:
            dirnames[:] = []
    return out


def ut_installs(include_saved: bool = True, include_ignored: bool = False) -> list[tuple[Path, str]]:
    """[(UT folder, why it is here)] of every other UT folder Killcam '99 may copy package versions
    from, best first: the one the copy was made from, the registry's, the Desktop's, the ones the
    whole-PC search found. Never the game folder itself or anything inside Killcam '99."""
    st = load()
    cands: list[tuple[Path | str, str]] = []
    if st.get("source_folder"):
        cands.append((st["source_folder"], "the UT folder your copy came from"))
    m = manifest()
    if m.get("game"):
        cands.append((m["game"], "your own UT folder"))
    cands += [(p, "registry") for p in registry_installs()]
    cands += [(p, "Desktop") for p in desktop_installs()]
    cands += [(p, "common place") for p in common_installs()]
    if include_saved:
        cands += [(p, "found on this PC") for p in st.get("found_installs") or []]
    ignored = {_key(p) for p in st.get("ignored_installs") or []}
    g = game()
    skip = {_key(g)} if g else set()
    out, seen = [], set(skip)
    for c, why in cands:
        r = ut_root(c)
        if not r:
            continue
        k = _key(r)
        if k in seen or same(r, APP) or _key(r).startswith(_key(APP) + os.sep):
            continue
        if k in ignored and not include_ignored:
            continue
        seen.add(k)
        out.append((r, why))
    docs = home() / "Documents" / "UnrealTournament"  # 469 can keep a per-user Cache there
    if (docs / "Cache" / "cache.ini").exists() and _key(docs) not in seen \
            and (include_ignored or _key(docs) not in ignored):
        out.append((docs, "Documents"))
    return out


def installs_scan_due() -> bool:
    import time
    t = load().get("installs_scanned_at")
    return not t or time.time() - float(t) > RESCAN_DAYS * 86400


def scan_pc_installs(log=print) -> list[Path]:
    """Walk every fixed and removable drive for UT folders (only folder names are read) and
    remember them in settings (found_installs). Takes a few minutes on a big disk."""
    import time
    found: list[Path] = []
    ds = drives()
    for n, d in enumerate(ds, 1):
        log(f"=== [{n}/{len(ds)}] ===")
        log(f"Searching {d} for Unreal Tournament folders ...")
        before = len(found)
        stack = [d]
        while stack:
            cur = stack.pop()
            try:
                with os.scandir(cur) as it:
                    subs = [e for e in it if e.is_dir(follow_symlinks=False)]
            except OSError:
                continue
            names = {e.name.lower() for e in subs}
            if ("system" in names or "system64" in names) and is_ut_folder(cur):
                found.append(Path(cur))
                continue
            for e in subs:
                low = e.name.lower()
                if low in SCAN_SKIP or low.startswith("_backup"):
                    continue
                stack.append(e.path)
        for p in found[before:]:
            log(f"  {p}")
        log(f"  {len(found) - before} UT folder(s) on {d}")
    found.sort(key=lambda p: str(p).lower())
    save(found_installs=[str(p) for p in found], installs_scanned_at=time.time())
    log(f"Found {len(found)} Unreal Tournament folder(s) on this PC; Killcam '99 only reads them.")
    return found


# ---------------- direct mode: remember every change so it can be undone ----------------

def manifest() -> dict:
    try:
        return json.loads(MANIFEST.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"game": None, "files": [], "cache": []}


def _save_manifest(m: dict) -> None:
    MANIFEST.write_text(json.dumps(m, indent=1), encoding="utf-8")


def record_file(path: Path) -> None:
    """A file Killcam '99 added to the player's own UT folder (only tracked in direct mode)."""
    if mode() != "direct":
        return
    m = manifest()
    m["game"] = m.get("game") or str(game())
    if str(path) not in m["files"]:
        m["files"].append(str(path))
        _save_manifest(m)


def record_replaced(path: Path) -> None:
    """Before Killcam '99 replaces a file in the player's own UT folder (direct mode; today only
    NPLoader's native loader for the wrong CPU type): keep the original, so Remove puts it back
    byte for byte. The first original is the one kept."""
    if mode() != "direct" or not path.is_file():
        return
    m = manifest()
    m["game"] = m.get("game") or str(game())
    reps = m.setdefault("replaced", [])
    if any(r["file"] == str(path) for r in reps):
        return
    bak = DATA / "direct_backup" / f"{len(reps)}_{path.name}"
    bak.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, bak)
    reps.append({"file": str(path), "backup": str(bak)})
    _save_manifest(m)


def record_cache(cache_dir: Path, guid: str, filename: str, new_file: bool) -> None:
    """A package added to the player's Cache (the .uxx, when new, and its cache.ini line)."""
    if mode() != "direct" or not same(cache_dir.parent, game()):
        return
    m = manifest()
    m["game"] = m.get("game") or str(game())
    m["cache"].append({"guid": guid, "file": filename, "uxx": new_file})
    _save_manifest(m)


def undo_direct(log=print) -> int:
    """Remove everything the manifest lists from the player's UT folder. Returns the number removed."""
    m = manifest()
    n = 0
    for f in m.get("files", []):
        p = Path(f)
        if p.exists():
            p.unlink()
            n += 1
            log(f"removed {p}")
    for r in m.get("replaced", []):  # files Killcam '99 replaced: the originals go back
        bak, p = Path(r["backup"]), Path(r["file"])
        if bak.is_file():
            shutil.copy2(bak, p)
            bak.unlink()
            n += 1
            log(f"restored {p}")
    g = Path(m["game"]) if m.get("game") else None
    if g and m.get("cache"):
        ci = g / "Cache" / "cache.ini"
        guids = {c["guid"].upper() for c in m["cache"]}
        for c in m["cache"]:
            if c.get("uxx"):
                p = g / "Cache" / f"{c['guid'].upper()}.uxx"
                if p.exists():
                    p.unlink()
                    n += 1
        if ci.exists():
            with open(ci, "r", encoding="latin-1", newline="") as fh:
                lines = fh.read().splitlines(keepends=True)
            keep = [ln for ln in lines if not (re.match(r"\s*([0-9A-Fa-f]{32})\s*=", ln)
                                                and ln.split("=", 1)[0].strip().upper() in guids)]
            with open(ci, "w", encoding="latin-1", newline="") as fh:
                fh.write("".join(keep))
        log(f"removed {len(m['cache'])} package(s) from {g / 'Cache'}")
    if g:
        n += clean_temp(system_dir(g), log)
    MANIFEST.unlink(missing_ok=True)
    return n


def clean_temp(sysdir: Path | None, log=None) -> int:
    """Delete the temporary ut2vid_* files from a System folder (needed in direct mode: the
    player's folder must look untouched between runs)."""
    if not sysdir or not sysdir.is_dir():
        return 0
    n = 0
    for p in sysdir.iterdir():
        if p.name.lower().startswith(TEMP_PREFIX) and p.is_file():
            try:
                p.unlink()
                n += 1
            except OSError:
                pass  # in use by a running UT: it goes next time
        elif p.name.lower().startswith(TEMP_PREFIX) and p.is_dir():  # ut2vid_pkgs_*: package versions per run
            shutil.rmtree(p, ignore_errors=True)
            n += 0 if p.exists() else 1
    if n and log:
        log(f"cleaned {n} temporary file(s) in {sysdir}")
    return n


def free_bytes(p: Path) -> int:
    try:
        return shutil.disk_usage(p if p.exists() else p.anchor).free
    except OSError:
        return 0
