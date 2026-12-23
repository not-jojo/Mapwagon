"""Draws the landscape behind RoadQuest: python scripts/build_art.py

Three layers share one 2400 x 900 canvas, so the page can stack them and move them apart while scrolling:
far (sun and mountains), mid (forest and lake), near (meadow, road, trees). treeline.svg is a repeating
strip that is only used as a mask, so the stylesheet decides its colour.

The light comes from the sun, so everything is bright on the side that faces it. Things further away are paler. The same seed gives the same picture.
"""

import math
import random
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "planner" / "static" / "planner" / "art"
W, H = 2400, 900
SUN = 1330
HORIZON, DEPTH, SPREAD = 470, 430, 1300  # the ground: y = HORIZON + DEPTH / z, x = W / 2 + x * SPREAD / z
rnd = random.Random(11)


def num(value):
    return f"{value:.1f}".rstrip("0").rstrip(".")


def pts(points):
    return " ".join(f"{num(x)},{num(y)}" for x, y in points)


def poly(points, fill, extra=""):
    return f'<polygon fill="{fill}" points="{pts(points)}"{extra}/>'


def smooth(points, closed_to=None):
    """A soft curve through points that run from left to right."""
    path = f"M{num(points[0][0])} {num(points[0][1])}"
    for (x1, y1), (x2, y2) in zip(points, points[1:]):
        mid = (x1 + x2) / 2
        path += f"C{num(mid)} {num(y1)} {num(mid)} {num(y2)} {num(x2)} {num(y2)}"
    if closed_to is not None:
        path += f"V{num(closed_to)}H{num(points[0][0])}z"
    return path


def height_at(points, x):
    """The y of the curve drawn by smooth()."""
    for (x1, y1), (x2, y2) in zip(points, points[1:]):
        if x1 <= x <= x2:
            low, high = 0.0, 1.0
            for _ in range(24):
                t = (low + high) / 2
                at = (1 - t) ** 3 * x1 + 3 * (1 - t) * t * (x1 + x2) / 2 + t**3 * x2
                low, high = (t, high) if at < x else (low, t)
            return (1 - t) ** 3 * y1 + 3 * (1 - t) ** 2 * t * y1 + 3 * (1 - t) * t**2 * y2 + t**3 * y2
    return points[-1][1]


def svg(name, body, defs="", box=f"0 0 {W} {H}"):
    text = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{box}"><defs>{defs}</defs>{body}</svg>'
    (OUT / name).write_text(text, encoding="utf-8")
    print(f"{name}: {len(text) / 1024:.0f} KB")


def fade(name, top, bottom, top_alpha=1, bottom_alpha=1):
    return (
        f'<linearGradient id="{name}" x1="0" y1="0" x2="0" y2="1"><stop stop-color="{top}" stop-opacity="{top_alpha}"/>'
        f'<stop offset="1" stop-color="{bottom}" stop-opacity="{bottom_alpha}"/></linearGradient>'
    )


# --- Mountains --------------------------------------------------------------


def slope(x, y, run, bottom, side):
    """One rough edge of a peak, from the top down. Gentle and steep pieces take turns."""
    points = [(x, y)]
    steep = False
    while y < bottom:
        step = rnd.uniform(16, 44)
        x += side * step * run * (rnd.uniform(0.35, 0.7) if steep else rnd.uniform(1.15, 1.7))
        y += step
        points.append((x, min(y, bottom)))
        steep = not steep
    return points


def upto(points, level):
    """The part of an edge above a height, ending exactly there."""
    kept = [points[0]]
    for (x1, y1), (x2, y2) in zip(points, points[1:]):
        if y2 >= level:
            t = (level - y1) / (y2 - y1)
            return [*kept, (x1 + (x2 - x1) * t, level)]
        kept.append((x2, y2))
    return kept


def teeth(start, end, drop):
    """A ragged lower edge for snow."""
    count = max(3, round(abs(end[0] - start[0]) / 26))
    points = []
    for i in range(1, count * 2):
        t = i / (count * 2)
        points.append((start[0] + (end[0] - start[0]) * t, start[1] + (end[1] - start[1]) * t + (drop * rnd.uniform(0.5, 1.3) if i % 2 else -drop * 0.25)))
    return points


def peak(x, y, left, right, snow, light, dark, bottom=620):
    """Drawn with the light on the right, then turned around when the sun is on the left."""
    west, east = slope(x, y, left, bottom, -1), slope(x, y, right, bottom, 1)
    spine = slope(x, y, 0.34, bottom, rnd.choice((-1, 1)) if right > 0.8 else 1)
    parts = [poly([*west, *reversed(east)], light), poly([*west, *reversed(spine)], dark)]
    # A second fold on the bright side gives the mountain weight.
    fold = upto(east, y + (bottom - y) * 0.34)[-1]
    parts.append(poly([fold, (fold[0] - 60, bottom), (fold[0] + 34, bottom), (fold[0] + 6, fold[1] + 70)], dark, ' opacity=".45"'))
    if snow:
        a, b, c = upto(west, snow), upto(spine, snow + 26), upto(east, snow - 8)
        parts.append(poly([*b, *teeth(b[-1], c[-1], min(34, abs(c[-1][0] - b[-1][0]) * 0.32)), *reversed(c)], "#fbfdf6"))
        parts.append(poly([*a, *teeth(a[-1], b[-1], min(30, abs(b[-1][0] - a[-1][0]) * 0.32)), *reversed(b)], "#bfdcdf"))
    return "".join(parts) if x < SUN else f'<g transform="matrix(-1 0 0 1 {2 * x} 0)">{"".join(parts)}</g>'


def far():
    body = "".join(f'<circle cx="{SUN}" cy="262" r="{r}" fill="{fill}"/>' for r, fill in ((190, "#fff6d2aa"), (136, "#fff1bccc"), (86, "#ffdf85")))
    for x, y, s in ((430, 318, 0.85), (1490, 92, 0.7), (2090, 96, 1)):
        body += (
            f'<path fill="#fff" opacity=".78" transform="translate({x} {y}) scale({s})" '
            'd="M-150 26a17 17 0 0 1 0-34h46a40 40 0 0 1 74-16 30 30 0 0 1 50 10 26 26 0 0 1 40 6h66a17 17 0 0 1 0 34z"/>'
        )
    ridge = [(-20, 470)]
    x = -20
    while x < W + 20:
        x += rnd.uniform(36, 92)
        ridge.append((x, 392 + 46 * math.sin(x / 260) + (rnd.uniform(-46, -6) if len(ridge) % 2 else rnd.uniform(4, 34))))
    body += poly([*ridge, (W + 20, 640), (-20, 640)], "#a5cfd0")
    for spec in (
        (160, 300, 0.9, 0.95, 372, "#7fb5b6", "#689fa6"),
        (520, 352, 1.05, 0.9, 0, "#7fb5b6", "#689fa6"),
        (2290, 250, 0.9, 0.8, 350, "#74adb0", "#5d959d"),
        (1290, 330, 0.8, 0.95, 392, "#74adb0", "#5d959d"),
        (1990, 178, 0.86, 0.84, 316, "#5f9ea2", "#467f8b"),
        (1660, 92, 0.78, 0.82, 268, "#5a999b", "#3f7884"),
    ):
        body += peak(*spec)
    body += f'<rect y="430" width="{W}" height="220" fill="url(#mist)"/>'
    svg("far.svg", body, fade("mist", "#e6f4e4", "#e6f4e4", 0, 0.95))


# --- Trees ------------------------------------------------------------------


def conifer(tiers, spread, lean=1.0):
    """Two outlines of a tree 100 tall that stands on 0,0: the whole tree, and its bright side."""
    right = []
    for i in range(tiers):
        y = -100 + 92 * (i + 1) / tiers
        out = spread * ((i + 1) / tiers) ** 0.86
        right.append((out * lean, y + 2.5))
        if i < tiers - 1:
            right.append((out * 0.46, y - 1.5))
    whole = "M0-100" + "".join(f"L{num(x)} {num(y)}" for x, y in right) + "Q0-3 " + "L".join(f"{num(-x)} {num(y)}" for x, y in reversed(right)) + "z"
    bright = "M0-100" + "".join(f"L{num(x)} {num(y)}" for x, y in right)
    for i, (x, y) in enumerate(reversed(right)):
        bright += f"L{num(x * (0.42 if i % 2 == 0 else 0.1))} {num(y - (7 if i % 2 == 0 else 3))}"
    return whole, bright + "z"


SHAPES = [conifer(6, 21), conifer(7, 18), conifer(5, 24)]


def tree_defs(prefix, dark, light, trunk="#5a3a22"):
    return "".join(
        f'<g id="{prefix}{i}"><path fill="{trunk}" d="M-2.4-10h4.8V0h-4.8z"/><path fill="{dark}" d="{whole}"/><path fill="{light}" d="{bright}"/></g>'
        for i, (whole, bright) in enumerate(SHAPES)
    )


def tree(prefix, x, y, size):
    scale = size / 100
    return f'<use href="#{prefix}{rnd.randrange(3)}" transform="matrix({scale if x < SUN else -scale:.2f} 0 0 {scale:.2f} {num(x)} {num(y)})"/>'


def fringe(curve, start, end, low, high, gap, fill):
    """A forest edge on top of a hill, as one path."""
    path, x = "", start
    while x < end:
        tall, wide = rnd.uniform(low, high), rnd.uniform(0.17, 0.23)
        y = height_at(curve, x) + 4
        w = tall * wide
        path += f"M{num(x)} {num(y - tall)}l{num(w * .62)} {num(tall * .4)}h{num(-w * .2)}l{num(w * .5)} {num(tall * .34)}h{num(-w * .22)}l{num(w * .5)} {num(tall * .34)}h{num(-w * 2.4)}l{num(w * .5)} {num(-tall * .34)}h{num(-w * .22)}l{num(w * .5)} {num(-tall * .34)}h{num(-w * .2)}z"
        x += rnd.uniform(gap * 0.6, gap * 1.4)
    return f'<path fill="{fill}" d="{path}"/>'


def mid():
    back = [(-20, 460), (260, 436), (560, 488), (900, 506), (1240, 494), (1560, 508), (1900, 474), (2180, 440), (2420, 460)]
    body = fringe(back, -10, W, 20, 44, 13, "#4d9577") + f'<path fill="#4d9577" d="{smooth(back, 700)}"/>'
    body += f'<path fill="url(#lake)" d="M-20 538H{W + 20}V720H-20z"/>'
    # The mountains and the sun, mirrored in the water.
    body += '<path fill="#2f8f97" opacity=".32" d="M1360 539l120 34 90-12 110 40 96-30 80 14 150-46z"/>'
    for i in range(9):
        y = 549 + i * 8
        wide = 150 - i * 9 + rnd.uniform(-30, 30)
        body += f'<rect x="{num(1330 - wide / 2 + rnd.uniform(-22, 22))}" y="{y}" width="{num(wide)}" height="2.6" rx="1.3" fill="#fff3c0" opacity=".85"/>'
    for _ in range(26):
        body += f'<rect x="{num(rnd.uniform(420, 2000))}" y="{num(rnd.uniform(546, 632))}" width="{num(rnd.uniform(30, 130))}" height="2.4" rx="1.2" fill="#fff" opacity=".4"/>'
    left = [(-20, 424), (180, 452), (420, 512), (660, 560), (860, 590), (1020, 604)]
    right = [(1560, 606), (1760, 582), (1960, 530), (2160, 466), (2420, 410)]
    body += fringe(left, -10, 960, 34, 66, 15, "#2f7d59") + f'<path fill="#2f7d59" d="{smooth(left, 720)}"/>'
    body += fringe(right, 1620, 2420, 34, 66, 15, "#2f7d59") + f'<path fill="#2f7d59" d="{smooth(right, 720)}"/>'
    left = [(-20, 520), (200, 528), (430, 572), (640, 610), (800, 640)]
    right = [(1780, 640), (1960, 604), (2160, 556), (2420, 512)]
    body += fringe(left, -10, 740, 46, 88, 19, "#1d6546") + f'<path fill="#1d6546" d="{smooth(left, 740)}"/>'
    body += fringe(right, 1830, 2420, 46, 88, 19, "#1d6546") + f'<path fill="#1d6546" d="{smooth(right, 740)}"/>'
    svg("mid.svg", body, fade("lake", "#7fd3c8", "#2b99a6"))


# --- Meadow and road --------------------------------------------------------


def ground(x, z):
    return W / 2 + x * SPREAD / z, HORIZON + DEPTH / z


def curve(points, steps=26):
    """Catmull-Rom through points on the ground."""
    ends = [points[0], *points, points[-1]]
    line = []
    for a, b, c, d in zip(ends, ends[1:], ends[2:], ends[3:]):
        for i in range(steps):
            t = i / steps
            line.append(tuple(0.5 * (2 * q + (r - p) * t + (2 * p - 5 * q + 4 * r - s) * t**2 + (3 * q - p - 3 * r + s) * t**3) for p, q, r, s in zip(a, b, c, d)))
    return [*line, points[-1]]


def ribbon(line, wide, shift=0.0):
    """Both edges of a strip of constant width on the ground, as seen by the viewer."""
    one, two = [], []
    for i, (x, z) in enumerate(line):
        (x1, z1), (x2, z2) = line[max(0, i - 1)], line[min(len(line) - 1, i + 1)]
        size = math.hypot(x2 - x1, z2 - z1) or 1
        nx, nz = -(z2 - z1) / size, (x2 - x1) / size
        one.append(ground(x + nx * (shift + wide / 2), z + nz * (shift + wide / 2)))
        two.append(ground(x + nx * (shift - wide / 2), z + nz * (shift - wide / 2)))
    return [*one, *reversed(two)]


def near():
    shore = [(-20, 646), (300, 640), (640, 632), (960, 622), (1240, 616), (1540, 618), (1860, 612), (2160, 604), (2420, 600)]
    body = f'<path fill="url(#meadow)" d="{smooth(shore, H)}"/>'
    for tone, line in (
        ("#8cc04c", [(-20, 700), (380, 668), (800, 690), (1300, 664), (1800, 690), (2420, 664)]),
        ("#79b144", [(-20, 744), (460, 752), (980, 712), (1500, 748), (2000, 716), (2420, 742)]),
        ("#68a23e", [(-20, 838), (500, 800), (1100, 824), (1700, 782), (2420, 818)]),
    ):
        body += f'<path fill="{tone}" d="{smooth(line, H)}"/>'

    # Trees by the water, behind the road.
    spots = [(x, height_at(shore, x) + 6, rnd.uniform(44, 86)) for x in (690, 730, 762, 846, 1012, 1040, 1560, 1604, 1640, 1700, 1748, 1790)]
    body += "".join(tree("n", *spot) for spot in sorted(spots, key=lambda spot: spot[1]))

    road = curve([(-1.75, 1.28), (-1.2, 1.28), (-0.6, 1.28), (-0.1, 1.28), (0.17, 1.33), (0.34, 1.5), (0.27, 1.72), (0, 1.86), (-0.32, 1.98), (-0.5, 2.15), (-0.38, 2.38), (0.05, 2.52), (0.5, 2.6), (1.05, 2.68), (1.7, 2.72), (2.7, 2.74)])
    body += poly(ribbon(road, 0.255), "#d9d3a2") + poly(ribbon(road, 0.215), "#434c4e")
    body += poly(ribbon(road, 0.008, 0.094), "#eef1e6") + poly(ribbon(road, 0.008, -0.094), "#eef1e6")
    run, piece, dashes = 0.0, [road[0]], ""
    for a, b in zip(road, road[1:]):
        run += math.hypot(b[0] - a[0], b[1] - a[1])
        if run % 0.13 < 0.078:
            piece.append(b)
            continue
        if len(piece) > 1:
            dashes += "M" + "L".join(f"{num(x)} {num(y)}" for x, y in ribbon(piece, 0.014)) + "z"
        piece = [b]
    body += f'<path fill="#ffc42e" d="{dashes}"/>'

    # Flowers and grass, thicker towards the viewer. None on the road.
    band = [(794 - 34, 794 + 42)]
    for _ in range(560):
        z = rnd.uniform(1.0, 2.5)
        x, y = rnd.uniform(-10, W + 10), HORIZON + DEPTH / z
        if any(low < y < high for low, high in band) or min(math.hypot(x - px, (y - py) * 2.6) for px, py in map(lambda p: ground(*p), road[::4])) < 190 / z:
            continue
        size = 6 / z
        if rnd.random() < 0.42:
            body += f'<path stroke="#4d8a34" stroke-width="{num(size * .55)}" fill="none" stroke-linecap="round" d="M{num(x)} {num(y)}l{num(-size)} {num(-size * 2.4)}m{num(size)} {num(size * 2.4)}v{num(-size * 3)}m0 {num(size * 3)}l{num(size)} {num(-size * 2.2)}"/>'
        else:
            colour = rnd.choice(("#e9557f", "#e9557f", "#fff", "#ffd34d", "#b64fa0"))
            body += f'<circle cx="{num(x)}" cy="{num(y)}" r="{num(size)}" fill="{colour}"/>'

    # A tent with a view.
    body += (
        '<g transform="translate(1790 748)"><path fill="#3f7a34" opacity=".55" d="M-86 3h176l-40 11h-120z"/>'
        '<path fill="#c8481f" d="M-70 2-8-74 4 2z"/><path fill="#f07a3a" d="M-8-74 78 0 4 2z"/><path fill="#7d2a12" d="M-52 2-14-48-18 2z"/>'
        '<path fill="none" stroke="#7d2a12" stroke-width="2.500" d="M-8-74l0-10M78 0l16 6M-70 2l-14 6"/></g>'
    )

    # Tall trees at both sides frame the view, some of them in front of the road.
    for x, y, size in ((388, 742, 170), (318, 752, 230), (2076, 744, 180), (2142, 756, 250), (2214, 752, 200), (236, 868, 320), (96, 884, 430), (-10, 890, 380), (2296, 872, 350), (2392, 890, 460)):
        body += f'<ellipse cx="{x - size * .16:.0f}" cy="{y}" rx="{size * .3:.0f}" ry="{size * .035:.0f}" fill="#33692f" opacity=".5"/>' + tree("n", x, y, size)
    svg("near.svg", body, fade("meadow", "#a8d15c", "#6aa540") + tree_defs("n", "#0f4a35", "#1f7350"))


def treeline():
    """Meets itself at both ends, so it can repeat."""
    wide, path = 1200, ""
    trees = [(x, rnd.uniform(38, 104), rnd.randrange(3)) for x in range(0, wide, 21)]
    for x, size, shape in trees:
        for shift in (0, wide) if x < 40 else (0,):
            path += f'<path transform="translate({x + shift} 121) scale({size / 100:.2f})" d="{SHAPES[shape][0]}"/>'
    svg("treeline.svg", path + f'<path d="M0 110h{wide}v12H0z"/>', box=f"0 0 {wide} 120")


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    far()
    mid()
    near()
    treeline()
