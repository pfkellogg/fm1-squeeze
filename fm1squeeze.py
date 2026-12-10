#!/usr/bin/env python3
"""FM-1 Squeeze: make an M-VAVE FM-1 firmware fit its memory.

The FM-1 is a small suitcase: about 560 KB for code, 96 KB of RAM and a 336 KB pool for big buffers. When a
firmware (yours, or yours plus a feature you're adding) no longer fits, FM-1 Squeeze:

  1. builds it with your own build and shows how full each part of the suitcase is (and what's biggest in it),
  2. tries safe steps, one more at a time, rebuilding after each, and stops at the first build that fits:
       - code compiled for size (-Oz) everywhere it was -Os: the sound engine's -O2 units are never touched
       - developer-only parts off (USB serial console, debug stats, crash history)
       - with --deep only: features off (2nd core, multitrack USB audio, Bluetooth extras, USB audio in)
  3. never lowers your firmware's own safety checks (RAM, pool headroom, RAM-code rules): if they fail, it didn't fit.

Works on the two FM-1 families: Felucca-style firmwares (tools/build.py + firmware/app.ld) and fm1-base apps
(fm1.toml). Standard library only; uses the toolchain your firmware already builds with.

  fm1squeeze.py report  [DIR]           sizes only (one build)
  fm1squeeze.py squeeze [DIR] [--deep] sizes, then the steps until it fits ("shrink" works too: its old name)
  options: --build "CMD"   your build command (default: sh build.sh, else python3 tools/build.py)
           --keep          keep the steps' edits even if nothing fit (default: put files back)

MIT licence. https://github.com/pfkellogg/fm1-squeeze  ·  aikellogg.com/#/squeeze
"""
import os, re, shlex, shutil, struct, subprocess, sys, time
from pathlib import Path

VERSION = "1.1.0"
POOL_LEN, RAM_LEN = 0x54000, 96 * 1024


# ---------------------------------------------------------------- finding the firmware

def family(root):
    if (root / "fm1.toml").exists():
        return "fm1-base"
    if (root / "tools" / "build.py").exists() and (root / "firmware" / "app.ld").exists():
        return "felucca"
    if (root / "tools" / "build.py").exists():
        return "felucca"
    sys.exit(f"fm1squeeze: {root} doesn't look like an FM-1 firmware (no fm1.toml, no tools/build.py)")


def build_py(root, fam):
    """the build script that compiles the C (fm1-base: the one in its fm1-base folder)"""
    if fam == "felucca":
        return root / "tools" / "build.py"
    ups = [root, *list(root.parents)[:3]]           # beside the app, or a few folders up (firmware/fm1-base)
    for p in [*(u / d / "tools" / "build.py" for u in ups for d in ("fm1-base", "base")),
              *root.glob("**/fm1-base/tools/build.py")]:
        if p.exists() and (p.parent.parent / "template").exists() or p.exists() and "fm1-base" in p.parts:
            return p
    return None


def regions(root):
    """MEMORY regions from the linker script: {name: (origin, length)}"""
    for ld in [root / "firmware" / "app.ld", *root.glob("**/app.ld"), *root.parent.glob("**/app.ld")]:
        if ld.exists():
            t = ld.read_text(errors="replace")
            m = re.search(r"MEMORY\s*\{(.*?)\}", t, re.S)
            if not m:
                continue
            out = {}
            for name, org, ln in re.findall(r"(\w+)\s*\([^)]*\)\s*:\s*ORIGIN\s*=\s*(\w+)\s*,\s*LENGTH\s*=\s*(\w+)", m.group(1)):
                out[name] = (num(org), num(ln))
            if "XIP" in out:
                return out
    return {"XIP": (0x02001000, 0x8C000), "RAMTEXT": (0x01C00000, 0x7F00), "RAM": (0x01C08000, RAM_LEN),
            "POOL": (0x01C20000, POOL_LEN)}


def num(s):
    s = s.strip()
    if s[-1] in "Kk":
        return int(s[:-1], 0) * 1024
    if s[-1] in "Mm":
        return int(s[:-1], 0) * 1024 * 1024
    return int(s, 0)


# ---------------------------------------------------------------- building and measuring

def default_build(root, fam):
    py = os.environ.get("PYTHON") or sys.executable
    if (root / "build.sh").exists():
        return ["sh", "build.sh"], root
    if fam == "fm1-base" and (root.parent / "build.sh").exists():     # the repo's own build, one folder up
        return ["sh", "build.sh"], root.parent
    if fam == "fm1-base":
        bp = build_py(root, fam)
        if not bp:
            sys.exit("fm1squeeze: fm1-base not found (beside your app, or in it): clone it, or pass --build \"CMD\"")
        top = bp.parent.parent.parent                 # fm1-base's build runs from the folder that holds fm1-base
        return [py, str(bp.relative_to(top)), os.path.relpath(root, top)], top
    return [py, "tools/build.py"], root


def run_build(cwd, cmd, env_extra, log, root=None):
    root = root or cwd
    t0 = time.time()
    env = dict(os.environ, **env_extra)
    p = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True)
    txt = p.stdout + "\n" + p.stderr
    lb = root / "build" / "last-build.log"
    if p.returncode and lb.exists():
        txt += "\n" + lb.read_text(errors="replace")
    with open(log, "a") as f:
        f.write(f"\n$ {' '.join(map(str, cmd))}  {env_extra}\n{txt}\n")
    return p.returncode == 0, txt, time.time() - t0


def measure(root, txt, regs, since):
    """sizes from the build's own report line and its ELF; overflows from the linker and the checks"""
    s = {"over": [], "fails": []}
    m = re.search(r"image (\d+) B;(?:.*?RAM code \.ram_text (\d+) B of (\d+);)?.*?RAM \.data\+\.bss (\d+) B of (\d+); pool (\d+) B of (\d+)", txt)
    if m:
        s["ram"] = (int(m.group(4)), int(m.group(5)))
        s["pool"] = (int(m.group(6)), int(m.group(7)))
        if m.group(2):
            s["ramcode"] = (int(m.group(2)), int(m.group(3)))
    for reg, n in re.findall(r"region [`'\"]?(\w+)[`'\"]? overflowed by (\d+) bytes", txt):
        s["over"].append((reg, int(n)))
    for line in txt.splitlines():
        if re.search(r"^\s*FAIL\b|RAM region overflow|pool headroom|runs into|exceeds the app slot", line):
            s["fails"].append(line.strip())
    elf = newest_elf(root, since)
    if elf:
        s["elf"] = str(elf)
        code = elf_code(elf, regs)
        if code is not None:
            s["code"] = (code, regs["XIP"][1])
        s["top"] = elf_top(elf, regs)
    return s


def newest_elf(root, since):
    elfs = [p for p in root.glob("**/build/**/*.elf") if p.stat().st_mtime >= since - 1]
    elfs = [p for p in elfs if "loader" not in p.parts and "stub" not in p.name]
    return max(elfs, key=lambda p: p.stat().st_size) if elfs else None


def elf_read(path):
    b = Path(path).read_bytes()
    if b[:4] != b"\x7fELF" or b[4] != 1:
        return None
    e = "<" if b[5] == 1 else ">"
    phoff, shoff = struct.unpack_from(e + "II", b, 28)
    phentsize, phnum, shentsize, shnum, shstrndx = struct.unpack_from(e + "HHHHH", b, 42)
    phs = [struct.unpack_from(e + "IIIIIIII", b, phoff + i * phentsize) for i in range(phnum)]
    shs = [struct.unpack_from(e + "IIIIIIIIII", b, shoff + i * shentsize) for i in range(shnum)]
    return b, e, phs, shs


def elf_code(path, regs):
    """bytes stored in the flash code region (XIP): everything loaded from there, RAM code and .data included"""
    r = elf_read(path)
    if not r:
        return None
    _, _, phs, _ = r
    org, ln = regs["XIP"]
    used = 0
    for typ, off, vaddr, paddr, filesz, memsz, flags, align in phs:
        if typ == 1 and filesz and org <= paddr < org + ln:
            used = max(used, paddr + filesz - org)
    return used


def elf_top(path, regs, n=8):
    """the biggest things in each region, by symbol size"""
    r = elf_read(path)
    if not r:
        return {}
    b, e, _, shs = r
    out = {k: [] for k in ("XIP", "RAM", "POOL")}
    for sh in shs:
        if sh[1] != 2:                       # SHT_SYMTAB
            continue
        off, size, link, entsize = sh[4], sh[5], sh[6], sh[9] or 16
        stroff = shs[link][4]
        for i in range(size // entsize):
            name_o, value, sz, info, other, shndx = struct.unpack_from(e + "IIIBBH", b, off + i * entsize)
            if sz < 64 or (info & 0xF) not in (1, 2):     # objects and functions
                continue
            name = b[stroff + name_o: b.index(b"\0", stroff + name_o)].decode(errors="replace")
            for reg in out:
                if reg in regs and regs[reg][0] <= value < regs[reg][0] + regs[reg][1]:
                    out[reg].append((sz, name, "fn" if (info & 0xF) == 2 else "data"))
    return {k: sorted(v, reverse=True)[:n] for k, v in out.items()}


def fits(ok, s):
    return ok and not s["over"] and not s["fails"]


# ---------------------------------------------------------------- the suitcase, printed

def bar(used, total, width=34):
    f = min(1.0, used / total) if total else 0
    full = int(round(f * width))
    return "[" + "#" * full + "." * (width - full) + f"] {100 * used / total:5.1f}%"


def show(s, title):
    print(f"\n  {title}")
    over = dict(s["over"])
    rows = [("Code (flash, XIP)", s.get("code"), over.get("XIP")),
            ("RAM (.data+.bss)", s.get("ram"), over.get("RAM")),
            ("Pool (big buffers)", s.get("pool"), over.get("POOL")),
            ("RAM code", s.get("ramcode"), over.get("RAMTEXT"))]
    for name, v, ov in rows:
        if ov:
            print(f"    {name:20s} OVER by {ov:,} B")
        elif v:
            print(f"    {name:20s} {v[0]:>9,} of {v[1]:>9,} B  {bar(*v)}  free {v[1] - v[0]:,} B")
    for reg, n in s["over"]:
        if reg not in ("XIP", "RAM", "POOL", "RAMTEXT"):
            print(f"    {reg:20s} OVER by {n:,} B")
    for f in s["fails"]:
        print(f"    check: {f}")


def show_top(s):
    top = s.get("top") or {}
    names = {"XIP": "code", "RAM": "RAM", "POOL": "pool"}
    for reg in ("XIP", "RAM", "POOL"):
        if top.get(reg):
            print(f"\n  Biggest in {names[reg]}:")
            for sz, name, kind in top[reg]:
                print(f"    {sz:>8,} B  {name} ({kind})")


def advice(s):
    """RAM short but pool has room: the big RAM arrays that could move (the author decides: pool isn't zeroed by every
    firmware's start code, so only arrays the code clears or fills itself)"""
    ram, pool = s.get("ram"), s.get("pool")
    ram_short = any(r == "RAM" for r, _ in s["over"]) or any("RAM" in f for f in s["fails"])
    if not (ram_short and pool):
        return
    free_pool = pool[1] - pool[0]
    big = [(sz, n) for sz, n, k in (s.get("top") or {}).get("RAM", []) if k == "data" and sz >= 512]
    if big:
        print(f"\n  RAM is short and the pool has {free_pool:,} B free. Arrays you could move (if your code fills them itself):")
        for sz, n in big:
            print(f"    {n} ({sz:,} B):  add  __attribute__((section(\".pool\")))  to its definition")


# ---------------------------------------------------------------- the steps

class Edit:
    """a text edit of one file, kept so it can be put back"""
    def __init__(self):
        self.saved = {}

    def sub(self, path, pattern, repl, count=0, flags=0):
        t = path.read_text()
        n_t, n = re.subn(pattern, repl, t, count=count, flags=flags)
        if n:
            self.saved.setdefault(path, t)
            path.write_text(n_t)
        return n

    def restore(self):
        for p, t in self.saved.items():
            p.write_text(t)


def step_oz(root, fam, ed):
    """every -Os compile line at -Oz; lines built from *o2 (the sound engine) are left alone"""
    bp = build_py(root, fam)
    if not bp:
        return None
    n = ed.sub(bp, r'\("cc", \*flags,', '("cc", *[("-Oz" if f == "-Os" else f) for f in flags],')
    return "code compiled for size (-Oz); the sound engine's -O2 units unchanged" if n else None


def env_flag(root, fam, names, value):
    """a Felucca build switch passed by environment, if this build reads one of these names"""
    bp = build_py(root, fam)
    t = bp.read_text() if bp else ""
    for n in names:
        if re.search(rf"\b{n}\b", t):
            return {n: value}
    return None


def toml_set(root, ed, key, value, applies):
    p = root / "fm1.toml"
    t = p.read_text()
    if not applies(t):
        return False
    if re.search(rf"^{key}\s*=", t, re.M):
        ed.sub(p, rf"^{key}\s*=.*$", f"{key} = {value}    # fm1-squeeze", count=1, flags=re.M)
    else:
        ed.sub(p, r"^(name\s*=.*\n)", rf"\g<1>{key} = {value}    # fm1-squeeze\n", count=1, flags=re.M)
    return True


def steps(root, fam, deep):
    """(what goes, how): how(ed) -> env dict, or None if it doesn't apply to this firmware"""
    out = [("code for size (-Oz)", lambda ed: {} if step_oz(root, fam, ed) else None)]
    if fam == "felucca":
        out += [("the USB serial console (a developer's tool)", lambda ed: env_flag(root, fam, ["EN_CDC", "FELUCCA_CDC"], "0")),
                ("the diagnostics", lambda ed: env_flag(root, fam, ["EN_DIAG"], "0"))]
        if deep:
            out += [("the 2nd core (its work runs on one core)", lambda ed: env_flag(root, fam, ["EN_CORE2", "FELUCCA_CPU2"], "0"))]
    else:
        T = [("usb_console", "false", "the USB serial console (a developer's tool)", lambda t: not re.search(r"^usb_console\s*=\s*false", t, re.M)),
             ("debug_stats", "false", "the debug stats", lambda t: re.search(r"^debug_stats\s*=\s*true", t, re.M)),
             ("crash_history", "false", "the crash records kept across power-offs", lambda t: re.search(r"^crash_history\s*=\s*true", t, re.M))]
        if deep:
            T += [("usb_audio_channels", "2", "multitrack USB recording (the stereo master stays)", lambda t: re.search(r"^usb_audio_channels\s*=\s*([4-9]|10)\b", t, re.M)),
                  ("ble_trim", "true", "Bluetooth's extras (Bluetooth MIDI stays)", lambda t: re.search(r"^ble\s*=\s*true", t, re.M) and not re.search(r"^ble_trim\s*=\s*true|^ble_central\s*=\s*true", t, re.M)),
                  ("usb_audio_out", "false", "a computer playing through the FM-1 over USB", lambda t: not re.search(r"^usb_audio_out\s*=\s*false", t, re.M))]
        for key, val, what, app in T:
            out.append((what, lambda ed, k=key, v=val, a=app: {} if toml_set(root, ed, k, v, a) else None))
    return out


# ---------------------------------------------------------------- main

def main(argv):
    args = list(argv)
    if not args or args[0] in ("-h", "--help") or args[0] not in ("report", "squeeze", "shrink"):
        print(__doc__)
        return 0
    mode = args.pop(0)
    deep = "--deep" in args
    keep = "--keep" in args
    cmd = None
    if "--build" in args:
        i = args.index("--build")
        cmd = shlex.split(args[i + 1])
        del args[i:i + 2]
    args = [a for a in args if not a.startswith("--")]
    root = Path(args[0] if args else ".").resolve()
    fam = family(root)
    regs = regions(root)
    cwd = root
    if cmd is None:
        cmd, cwd = default_build(root, fam)
    log = root / "fm1-squeeze.log"
    log.write_text(f"fm1-squeeze {VERSION}  {time.ctime()}  {root}  ({fam})\n")
    print(f"FM-1 Squeeze {VERSION}: {root.name} ({fam} family)\n  building with: {' '.join(cmd)}   (log: {log.name})")

    since = time.time()
    ok, txt, secs = run_build(cwd, cmd, {}, log, root)
    s0 = measure(root, txt, regs, since)
    show(s0, f"As it is ({'fits' if fits(ok, s0) else 'does NOT fit'}, {secs:.0f} s):")
    show_top(s0)
    advice(s0)
    if not ok and not s0["over"] and not s0["fails"]:
        print("\n  The build failed for another reason (not size): see the log.")
        return 2
    if mode == "report" or fits(ok, s0):
        if fits(ok, s0):
            print("\n  It fits. Nothing to squeeze.")
        return 0

    ed, env, done = Edit(), {}, []
    for what, how in steps(root, fam, deep):
        e = how(ed)
        if e is None:
            continue
        env.update(e)
        done.append(what)
        since = time.time()
        ok, txt, secs = run_build(cwd, cmd, env, log, root)
        s = measure(root, txt, regs, since)
        show(s, f"+ {what} ({'FITS' if fits(ok, s) else 'not yet'}, {secs:.0f} s):")
        if fits(ok, s):
            print("\n  It fits. What changed:")
            for w in done:
                print(f"    - {w}")
            for p in ed.saved:
                print(f"    edited: {p.relative_to(root) if p.is_relative_to(root) else p}")
            if env:
                print(f"    build with: {' '.join(f'{k}={v}' for k, v in env.items())} {' '.join(cmd)}")
            diff = subprocess.run(["git", "diff"], cwd=root, capture_output=True, text=True).stdout
            if diff:
                (root / "fm1-squeeze.patch").write_text(diff)
                print("    the edits as a patch: fm1-squeeze.patch")
            return 0
    print("\n  Still doesn't fit with every step" + ("" if deep else " (try --deep: features off too)") + ".")
    show_top(s)
    advice(s)
    if not keep:
        ed.restore()
        print("  Your files are back as they were.")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
