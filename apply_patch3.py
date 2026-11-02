"""Run once from the repo root:  python apply_patch3.py   (sky chart: name-by-zoom, star cache, off-screen culling).
Works whether or not apply_patch2.py was run. Stops without writing if an anchor is missing."""
import pathlib
import re

p = pathlib.Path("gui/sky_page.py")
raw = p.read_bytes().decode("utf-8")
crlf = "\r\n" in raw
s = raw.replace("\r\n", "\n")


def once(old, new):
    global s
    assert s.count(old) == 1, f"anchor not found exactly once:\n{old[:80]}"
    s = s.replace(old, new)


# 1. one zoom-dependent name limit, shared by bright and faint stars
once('        s_alts, s_azs = state["stars"]\n',
     '        s_alts, s_azs = state["stars"]\n'
     '        name_lim = 1.3 + 1.5 * (z - 1.0)  # faintest star whose name is drawn: 1.3 at fit, ~2.8 at 2x, ~4.3 at 3x\n')
once("            if mag < 1.3 or z >= 2.0:", "            if mag <= name_lim:")

# 2. faint-star loop: cached visibility, off-screen culling, names only when bright enough for this zoom
pat = re.compile(r"(            snames = [^\n]*\n)?            for alt, az, mag, bv(?:, hip)? in fset\.visible\(.*?"
                 r"(?=        for \(name, ra_h, dec, mag\), alt, az in zip\(BRIGHT_STARS)", re.S)
new = '''            skey = (ts, lat, lon, mag_lim, id(fset))  # pan, zoom and toggles reuse the last above-horizon list
            if getattr(self, "_star_vis", (None,))[0] != skey:
                self._star_vis = (skey, fset.visible(jd, lat, lon, mag_lim))
            snames = get_star_names() if z >= 2.0 else {}
            x_lo, x_hi, y_lo, y_hi = -20.0, W + 20.0, -20.0, H + 20.0
            for alt, az, mag, bv, hip in self._star_vis[1]:
                x, y = project(alt, az)
                if x < x_lo or x > x_hi or y < y_lo or y > y_hi:
                    continue  # off screen: no canvas item at all
                r = max(0.8, 2.6 - 0.45 * mag) * fs
                c.create_oval(x - r, y - r, x + r, y + r, fill=bv_color(bv), outline="")
                if mag <= name_lim:
                    nm = snames.get(str(hip))
                    if nm:
                        c.create_text(x + r + 3, y, text=nm, anchor="w", fill="#8e9bc4", font=font(8))
'''
s, n = pat.subn(lambda m: new, s)
assert n == 1, "faint-star loop not found"

if "get_star_names" not in s.split("class SkyPage")[0]:
    once("from astro.stars import get_stars\n", "from astro.stars import get_names as get_star_names, get_stars\n")
p.write_bytes((s.replace("\n", "\r\n") if crlf else s).encode("utf-8"))
print("patched", p)
