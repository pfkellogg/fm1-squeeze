# FM-1 Squeeze

**Make your M-VAVE FM-1 firmware fit its memory.**

(Formerly called FM-1 Shrink. The old `shrink` command still works.)

▶ The video (2:55): https://youtu.be/WIYJnvlhR9w
▶ How-to, two ways (we run it for you at aikellogg.com/#/squeeze, or you run it): https://youtu.be/FVoRWq0BM4E

The FM-1 is a small suitcase. A Felucca-style firmware gets about **560 KB for code**, **96 KB of RAM** and a
**336 KB pool** for big buffers. Add a sound, a feature or a Big Screen, and the build stops with
`region 'XIP' overflowed by 2132 bytes`, `region 'RAM' overflowed` or `pool headroom ... < 8192 B`.

FM-1 Squeeze builds your firmware with your own build, shows how full each part of the suitcase is (and what's
biggest in it), then tries safe steps one at a time, rebuilding after each, until it fits.

```
FM-1 Squeeze 1.0.0: perf1 (felucca family)

  As it is (does NOT fit, 60 s):
    Code (flash, XIP)    OVER by 2,132 B

  + code for size (-Oz) (FITS, 70 s):
    Code (flash, XIP)      552,276 of   573,440 B  [#################################.]  96.3%  free 21,164 B
    RAM (.data+.bss)        98,200 of    98,304 B  [##################################]  99.9%  free 104 B
    Pool (big buffers)     339,660 of   344,064 B  [##################################]  98.7%  free 4,404 B

  It fits. What changed:
    - code for size (-Oz)
    edited: tools/build.py
    the edits as a patch: fm1-squeeze.patch
```
*(PERF-1 1.1.0 by deamonSLINKY with FM-1 Big Screen added: 2,132 bytes too big, then 21 KB to spare.)*

## The steps, in order

| # | Step | What you lose |
|---|------|---------------|
| 1 | Code compiled for size (`-Oz`) wherever it was `-Os`. Units built from the `-O2` flags (the sound engine) are **never touched** | nothing |
| 2 | Developer-only parts off: USB serial console, diagnostics / debug stats, crash history | tools for the developer, not the player |
| 3 | Only with `--deep`: 2nd core, multitrack USB recording (stereo stays), Bluetooth extras (Bluetooth MIDI stays), USB audio in | a feature: you choose |

It stops at the first build that fits. It **never** lowers your firmware's own safety checks (RAM, pool headroom,
RAM-code rules): if those fail, it didn't fit. If nothing fits, your files are put back as they were.

When RAM is short but the pool has room, it lists the big RAM arrays you could move with
`__attribute__((section(".pool")))`. That one is your call (only for arrays your code fills itself), so it's
advice, not an edit.

## No toolchain? We run it for you

Send your firmware's repository on [aikellogg.com/#/squeeze](https://aikellogg.com/#/squeeze) ("Squeeze my firmware"): we
run FM-1 Squeeze on it and email you the report, the patch and a test build to try. Free.

## Use

Run it where your firmware builds (it uses your toolchain, nothing else to install: Python 3 standard library).

```sh
python3 fm1squeeze.py report  path/to/firmware          # sizes only
python3 fm1squeeze.py squeeze path/to/firmware          # sizes, then the steps until it fits
python3 fm1squeeze.py squeeze path/to/firmware --deep   # features too
python3 fm1squeeze.py squeeze . --build "sh build_ble.sh"   # your own build command
```

- **Felucca family** (a folder with `tools/build.py` and `firmware/app.ld`): runs `build.sh`, else `tools/build.py`.
- **fm1-base apps** (a folder with `fm1.toml`, by Charles Vestal's [fm1-base](https://github.com/charlesvestal/fm1-base)):
  runs the repo's `build.sh`, else `fm1-base/tools/build.py <your app>`.

Output: the log `fm1-squeeze.log`, and in a git checkout `fm1-squeeze.patch` with the edits. Switches passed by
environment (e.g. `EN_CDC=0`) are printed as the build line to use.

## Why

On [aikellogg.com](https://aikellogg.com/#/bigscreen-fws) we build Big Screen versions of FM-1 firmwares. About 30
didn't fit: some by tens of kilobytes, some by 8 bytes. The same walls stop every builder who adds anything. This is
the only tool we know of made for this one constraint.

## Licence

MIT. FM-1 and M-VAVE are M-VAVE's names; this is an independent tool. By Patrick Kellogg ·
[aikellogg.com](https://aikellogg.com/#/squeeze) · Support the Patrick Kellogg Foundation for the Performing Arts:
[ko-fi.com/aikellogg](https://ko-fi.com/aikellogg)
