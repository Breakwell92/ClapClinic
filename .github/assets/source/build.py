"""Rebuild the GitSwabbed logo files in .github/assets/, with all text as outlines.

The text is set in Figtree (SIL Open Font License, see OFL.txt), bundled here.
Needs fontTools:  python3 -m pip install fonttools==4.60.2
                  (the version the committed files were built with; others may
                  write slightly different path data)
Run:              python3 .github/assets/source/build.py

This writes the SVGs only. The two PNGs (avatar and social card) are exported
from their SVGs by hand, for example with headless Chrome:
  chrome --headless=new --hide-scrollbars --window-size=1280,640 \
         --screenshot=gitswabbed-social-card.png page.html
where page.html shows the SVG at that size with no margin. Re-export them after
changing the avatar or the social card.
"""
import os, sys
from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import instantiateVariableFont
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(HERE)
os.makedirs(OUT, exist_ok=True)

PINK, PINK_DK, PINK_LT, INK, WHITE = "#E8457A", "#C42E62", "#F27AA0", "#14161C", "#FFFFFF"
GREY, GREY_LT = "#A3AAB7", "#8B93A1"

_fonts = {}
def font(w):
    if w not in _fonts:
        f = TTFont(os.path.join(HERE, "Figtree.ttf"))
        _fonts[w] = instantiateVariableFont(f, {"wght": w})
    return _fonts[w]

def kern_pairs(f):
    """Pair kerning from GPOS PairPos format 1 and 2 (enough for a wordmark)."""
    pairs = {}
    if "GPOS" not in f: return pairs
    for lookup in f["GPOS"].table.LookupList.Lookup:
        subs = lookup.SubTable
        for st in subs:
            if lookup.LookupType == 9: st = st.ExtSubTable
            if getattr(st, "LookupType", lookup.LookupType) != 2: continue
            if st.Format == 1:
                for i, first in enumerate(st.Coverage.glyphs):
                    for pvr in st.PairSet[i].PairValueRecord:
                        v = pvr.Value1.XAdvance if pvr.Value1 and hasattr(pvr.Value1, "XAdvance") else 0
                        pairs.setdefault((first, pvr.SecondGlyph), v or 0)
            elif st.Format == 2:
                c1, c2 = st.ClassDef1.classDefs, st.ClassDef2.classDefs
                cov = st.Coverage.glyphs
                second_all = set(f.getGlyphOrder())
                for first in cov:
                    k1 = c1.get(first, 0)
                    row = st.Class1Record[k1].Class2Record
                    for second in second_all:
                        rec = row[c2.get(second, 0)]
                        v = rec.Value1.XAdvance if rec.Value1 and hasattr(rec.Value1, "XAdvance") else 0
                        if v: pairs.setdefault((first, second), v)
    return pairs

_kern = {}
def text(s, w, size, x, y, fill, anchor="start", ls=0.0):
    """SVG path for s at baseline (x, y). ls is letter spacing in px. Returns (svg, width)."""
    f = font(w)
    if w not in _kern: _kern[w] = kern_pairs(f)
    cmap, gs, hmtx = f.getBestCmap(), f.getGlyphSet(), f["hmtx"]
    scale = size / f["head"].unitsPerEm
    names = [cmap[ord(c)] for c in s]
    adv, xs = 0.0, []
    for i, g in enumerate(names):
        xs.append(adv)
        adv += hmtx[g][0] * scale + ls
        if i + 1 < len(names): adv += _kern[w].get((g, names[i + 1]), 0) * scale
    width = adv - ls
    x0 = x - width if anchor == "end" else x - width / 2 if anchor == "middle" else x
    d = []
    for g, gx in zip(names, xs):
        pen = SVGPathPen(gs, ntos=lambda v: ("%.1f" % v).rstrip("0").rstrip("."))
        gs[g].draw(TransformPen(pen, (scale, 0, 0, -scale, x0 + gx, y)))
        d.append(pen.getCommands())
    return f'<path fill="{fill}" d="{" ".join(p for p in d if p)}"/>', width

def pill(imprint=True, light=False, inverse=False):
    """The capsule, 200 x 84, untransformed. light: outlined for pale backgrounds.
    inverse: ink half instead of pink (for the pink avatar)."""
    left = INK if inverse else PINK
    stroke = f' stroke="{INK}" stroke-width="6"' if light else ""
    parts = [
        f'<path d="M42 0 H100 V84 H42 A42 42 0 0 1 42 0 Z" fill="{left}"/>',
        f'<path d="M100 0 H158 A42 42 0 0 1 158 84 H100 Z" fill="{WHITE}"/>',
    ]
    if light:
        # One outline for the whole capsule, inset so both halves keep the same width, plus the seam.
        parts.append(f'<path d="M42 3 H158 A39 39 0 0 1 158 81 H42 A39 39 0 0 1 42 3 Z M100 3 V81" fill="none"{stroke}/>')
    parts.append(f'<rect x="16" y="17" width="22" height="10" rx="5" fill="{WHITE}" opacity="{.2 if inverse else .35}"/>')
    if imprint:
        parts.append(text("GS", 850, 27, 58, 52, PINK_LT if inverse else PINK_DK, "middle", 1)[0])
        parts.append(text("v1", 850, 27, 142, 52, "#D1D5DB", "middle", 1)[0])
    return "".join(parts)

def placed(cx, cy, scale=1.0, **kw):
    return f'<g transform="translate({cx} {cy}) rotate(-40) scale({scale}) translate(-100 -42)">{pill(**kw)}</g>'

def svg(w, h, title, body):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}">'
            f'<title>{title}</title>{body}</svg>\n')

def write(name, content):
    with open(os.path.join(OUT, name), "w") as fh: fh.write(content)

# The mark alone, on a transparent background, with room for the tilt.
write("gitswabbed-mark.svg", svg(240, 240, "GitSwabbed", placed(120, 120)))
write("gitswabbed-mark-light.svg", svg(240, 240, "GitSwabbed", placed(120, 120, light=True)))

# Avatar: pink square, ink-and-white capsule. Plain at this size would also do,
# but the imprint survives at 500 px, which is what GitHub stores.
write("gitswabbed-avatar.svg", svg(500, 500, "GitSwabbed",
      f'<rect width="500" height="500" fill="{PINK}"/>' + placed(250, 250, 1.85, inverse=True)))
# Favicon: no imprint, it would be mush at 32 px.
write("gitswabbed-favicon.svg", svg(64, 64, "GitSwabbed",
      f'<rect width="64" height="64" rx="14" fill="{PINK}"/>' + placed(32, 32, 0.27, imprint=False, inverse=True)))

# The logo: pill and name, transparent, for light and dark backgrounds.
def logo(dark):
    w_svg, ww = text("GitSwabbed", 850, 96, 230, 154, WHITE if dark else INK, ls=-2.5)
    width = int(230 + ww + 24)
    return svg(width, 240, "GitSwabbed", placed(115, 120, light=not dark) + w_svg)
write("gitswabbed-logo-dark.svg", logo(True))
write("gitswabbed-logo-light.svg", logo(False))

# Social preview card, 1280 x 640.
def social():
    b = [f'<rect width="1280" height="640" fill="{INK}"/>', '<circle cx="1150" cy="70" r="260" fill="#1D2029"/>']
    b.append(placed(118, 118, 0.42))
    b.append(text("GITSWABBED", 800, 28, 160, 128, PINK_LT, ls=4)[0])
    b.append(text("Your dependencies", 850, 70, 90, 246, WHITE, ls=-2)[0])
    s, w1 = text("have been ", 850, 70, 90, 326, WHITE, ls=-2)
    b.append(s)
    b.append(text("getting around.", 850, 70, 90 + w1 - 2, 326, PINK, ls=-2)[0])
    b.append(text("Daily tests for every lockfile. Discreet results.", 500, 30, 90, 396, GREY)[0])
    b.append(text("No awkward conversations. Well, fewer.", 500, 30, 90, 436, GREY)[0])
    b.append(f'<rect x="90" y="482" width="330" height="58" rx="29" fill="{PINK}"/>')
    b.append(text("Get yourself checked →" if "→" in [chr(k) for k in font(700).getBestCmap()] else "Get yourself checked",
                  700, 26, 255, 520, WHITE, "middle")[0])
    # The waiting room.
    g = ['<g transform="translate(880 340)">',
         '<rect x="-30" y="150" width="380" height="18" rx="9" fill="#2A2E39"/>',
         '<rect x="-10" y="168" width="12" height="60" fill="#2A2E39"/><rect x="318" y="168" width="12" height="60" fill="#2A2E39"/>',
         '<g transform="translate(0 20)"><path d="M0 0 H70 L96 26 V130 H0 Z" fill="#E5E7EB"/>',
         '<rect x="-14" y="22" width="124" height="70" rx="4" fill="#C9CED6" transform="rotate(-4 48 57)"/>',
         '<path d="M2 40 H96 M2 54 H80 M2 68 H90" stroke="#9AA1AD" stroke-width="5" transform="rotate(-4 48 57)"/>',
         text("composer.lock", 500, 12, 48, 160, GREY_LT, "middle")[0], '</g>',
         '<g transform="translate(120 20)"><path d="M0 0 H70 L96 26 V130 H0 Z" fill="#E5E7EB"/>',
         '<rect x="10" y="44" width="32" height="18" rx="6" fill="#14161C"/><rect x="54" y="44" width="32" height="18" rx="6" fill="#14161C"/>',
         '<path d="M42 52 H54" stroke="#14161C" stroke-width="4"/><path d="M34 92 H62" stroke="#14161C" stroke-width="5" stroke-linecap="round"/>',
         text("package-lock.json", 500, 12, 48, 160, GREY_LT, "middle")[0], '</g>',
         '<g transform="translate(240 20)"><path d="M0 0 H70 L96 26 V130 H0 Z" fill="#E5E7EB"/>',
         '<path d="M26 56 q8 -6 16 0 M54 56 q8 -6 16 0" stroke="#14161C" stroke-width="5" fill="none" stroke-linecap="round"/>',
         '<rect x="30" y="74" width="28" height="44" rx="5" fill="#14161C"/><rect x="34" y="80" width="20" height="30" rx="2" fill="#E8457A"/>',
         text("poetry.lock", 500, 12, 48, 160, GREY_LT, "middle")[0], '</g>',
         '<g transform="translate(250 -120)"><rect width="120" height="64" rx="8" fill="#000000" stroke="#2A2E39" stroke-width="3"/>',
         text("NOW SEEING", 600, 13, 60, 24, GREY_LT, "middle", 2)[0],
         text("042", 850, 28, 60, 54, PINK, "middle", 2)[0], '</g>',
         '</g>']
    b += g
    return svg(1280, 640, "GitSwabbed: your dependencies have been getting around", "".join(b))
write("gitswabbed-social-card.svg", social())
print("ok")
