"""Run once from the repo root:  python apply_patch4.py
Needs apply_patch.py and apply_patch3.py applied first. Stops without writing if an anchor is missing."""
import pathlib
import re


def load(path):
    raw = pathlib.Path(path).read_bytes().decode("utf-8")
    return "\r\n" in raw, raw.replace("\r\n", "\n")


def save(path, crlf, s):
    pathlib.Path(path).write_bytes((s.replace("\n", "\r\n") if crlf else s).encode("utf-8"))


def once(s, old, new):
    assert s.count(old) == 1, f"anchor not found exactly once:\n{old[:90]}"
    return s.replace(old, new)


# ---- astro/stars.py: fall back to the best level that exists instead of returning no stars
c1, st = load("astro/stars.py")
st = once(st, '    """Stars sorted by magnitude, so a magnitude limit is a prefix slice and one vectorised pass does the rest."""\n',
          '    """Stars sorted by magnitude, so a magnitude limit is a prefix slice and one vectorised pass does the rest."""\n    level = ""  # file stem it was loaded from, for the chart read-out\n')
st = once(st, "    for name in [n for depth, n in LEVELS if depth >= mag_limit] or [LEVELS[-1][1]]:",
          "    # deep enough first, then deeper, then the deepest shallower one that exists (never 'no stars' just because stars.8 is absent)\n"
          "    for name in [n for d, n in LEVELS if d >= mag_limit] + [n for d, n in reversed(LEVELS) if d < mag_limit]:")
st = once(st, '                _CACHE[name] = (_load_level(name, named), "")',
          '                got = _load_level(name, named)\n                if got is not None:\n                    got.level = name\n                _CACHE[name] = (got, "")')
save("astro/stars.py", c1, st)

# ---- gui/sky_page.py
c2, sp = load("gui/sky_page.py")
assert "def sky_set_star_limit" in sp and "_star_vis" in sp, "run apply_patch.py and apply_patch3.py first"
sp, n = re.subn(r'self\.lbl_skyinfo\.grid\(row=(\d), column=0, columnspan=2, sticky="w"',
                'self.lbl_skyinfo.setSizePolicy(qt.QSizePolicy.Policy.Ignored, qt.QSizePolicy.Policy.Fixed)  # its text changes with time: must not resize the chart\n'
                '        self.lbl_skyinfo.grid(row=\\1, column=0, columnspan=2, sticky="ew"', sp)
assert n == 1, "lbl_skyinfo.grid not found"
sp = once(sp, "        for (name, ra_h, dec, mag), alt, az in zip(BRIGHT_STARS, s_alts, s_azs):",
          '        star_note = ""\n'
          "        if mag_lim > 0:\n"
          "            top = fset.mags[-1] if fset.mags else 0.0\n"
          '            star_note = f"   stars {len(self._star_vis[1])} (to mag {min(mag_lim, top):.1f}, {fset.level or \'no star file\'})"\n'
          "        for (name, ra_h, dec, mag), alt, az in zip(BRIGHT_STARS, s_alts, s_azs):")
sp = once(sp, 'in your scope   zoom {z:.1f}x")', 'in your scope   zoom {z:.1f}x{star_note}")')
save("gui/sky_page.py", c2, sp)

_, se = load("gui/settings_page.py")
assert "sky_set_star_limit" in se, "gui/settings_page.py is missing the Bortle hook: run apply_patch.py first"
print("patched astro/stars.py, gui/sky_page.py")
