"""Distances, encoded lines and the grid used to look places up along a road."""

import bisect
import itertools
import math

EARTH_M = 6_371_000
M_PER_DEG = 111_195
CELLS_PER_DEG = 10


def haversine(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (
        math.sin((p2 - p1) / 2) ** 2
        + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    )
    return 2 * EARTH_M * math.asin(min(1.0, math.sqrt(a)))


def _row_col(lat, lon):
    return math.floor((lat + 90) * CELLS_PER_DEG), math.floor((lon + 180) * CELLS_PER_DEG)


def cell_of(lat, lon):
    row, col = _row_col(lat, lon)
    return row * 360 * CELLS_PER_DEG + col


def block_around(lat, lon, radius_m):
    """The block of grid squares that could hold a point within radius_m: (row, column, rows and columns to each side)."""
    row, col = _row_col(lat, lon)
    size = M_PER_DEG / CELLS_PER_DEG
    rows = math.ceil(radius_m / size)
    cols = math.ceil(radius_m / (size * max(0.1, math.cos(math.radians(lat)))))
    return row, col, rows, cols


def cells_in(block):
    row, col, rows, cols = block
    width = 360 * CELLS_PER_DEG
    return [r * width + c for r in range(row - rows, row + rows + 1) for c in range(col - cols, col + cols + 1)]


def cells_around(lat, lon, radius_m):
    """Every grid square that could hold a point within radius_m."""
    return cells_in(block_around(lat, lon, radius_m))


def decode(text, precision=5):
    factor = 10.0**precision
    steps, value, shift = [], 0, 0
    for byte in text.encode("ascii"):
        byte -= 63
        value |= (byte & 0x1F) << shift
        if byte < 0x20:
            steps.append(~(value >> 1) if value & 1 else value >> 1)
            value = shift = 0
        else:
            shift += 5
    lats, lons = itertools.accumulate(steps[::2]), itertools.accumulate(steps[1::2])
    return [(lat / factor, lon / factor) for lat, lon in zip(lats, lons)]


def encode(points, precision=5):
    factor = 10**precision
    out, prev_lat, prev_lon = [], 0, 0
    for lat, lon in points:
        ilat, ilon = round(lat * factor), round(lon * factor)
        for delta in (ilat - prev_lat, ilon - prev_lon):
            value = ~(delta << 1) if delta < 0 else delta << 1
            while value >= 0x20:
                out.append(chr((0x20 | (value & 0x1F)) + 63))
                value >>= 5
            out.append(chr(value + 63))
        prev_lat, prev_lon = ilat, ilon
    return "".join(out)


def simplify(points, tolerance_m):
    """Douglas-Peucker without recursion. Always keeps the first and last point."""
    if len(points) < 3:
        return list(points)
    k = math.cos(math.radians(points[len(points) // 2][0]))
    xy = [(lon * k * M_PER_DEG, lat * M_PER_DEG) for lat, lon in points]
    keep = [False] * len(points)
    keep[0] = keep[-1] = True
    stack = [(0, len(points) - 1)]
    limit = tolerance_m**2
    while stack:
        first, last = stack.pop()
        ax, ay = xy[first]
        dx, dy = xy[last][0] - ax, xy[last][1] - ay
        norm = dx * dx + dy * dy
        worst, where = limit, -1
        # Runs for every point many times over, so it avoids function calls.
        for i, (x, y) in enumerate(xy[first + 1 : last], first + 1):
            x -= ax
            y -= ay
            t = (x * dx + y * dy) / norm if norm else 0
            if t >= 1:
                x -= dx
                y -= dy
            elif t > 0:
                x -= t * dx
                y -= t * dy
            d = x * x + y * y
            if d > worst:
                worst, where = d, i
        if where >= 0:
            keep[where] = True
            stack += [(first, where), (where, last)]
    return [p for p, wanted in zip(points, keep) if wanted]


def interpolate(xs, ys, x):
    if x <= xs[0]:
        return ys[0]
    if x >= xs[-1]:
        return ys[-1]
    i = bisect.bisect_right(xs, x)
    span = xs[i] - xs[i - 1]
    return ys[i] if span <= 0 else ys[i - 1] + (ys[i] - ys[i - 1]) * (x - xs[i - 1]) / span


class Track:
    """A driven line that converts between position (m), time (s) and coordinates."""

    def __init__(self, points, marks):
        self.points = points
        self.marks = marks  # [[metres, seconds], ...] measured by the router
        self.length = marks[-1][0]
        self.duration = marks[-1][1]
        raw = [0.0]
        for a, b in zip(points, points[1:]):
            raw.append(raw[-1] + haversine(*a, *b))
        scale = self.length / raw[-1] if raw[-1] else 1
        self.dist = [d * scale for d in raw]
        self._md = [m[0] for m in marks]
        self._mt = [m[1] for m in marks]

    def time_at(self, pos):
        return interpolate(self._md, self._mt, pos)

    def pos_at(self, seconds):
        return interpolate(self._mt, self._md, seconds)

    def point_at(self, pos):
        dist, points = self.dist, self.points
        if pos <= dist[0]:
            return tuple(points[0])
        if pos >= dist[-1]:
            return tuple(points[-1])
        i = bisect.bisect_right(dist, pos)
        span = dist[i] - dist[i - 1]
        (la, lo), (lb, lp) = points[i - 1], points[i]
        return la + (lb - la) * (pos - dist[i - 1]) / span, lo + (lp - lo) * (pos - dist[i - 1]) / span

    def corners(self, start, end):
        """South-west and north-east corner of part of the line."""
        inside = self.points[bisect.bisect_right(self.dist, start) : bisect.bisect_left(self.dist, end)]
        lats, lons = zip(self.point_at(start), *inside, self.point_at(end))
        return (min(lats), min(lons)), (max(lats), max(lons))

    def samples(self, step_m, start=0, end=None):
        """Evenly spaced (lat, lon, pos) along part of the line."""
        end = self.length if end is None else min(end, self.length)
        start = max(0, start)
        out, i = [], 0
        count = max(1, math.ceil((end - start) / step_m))
        for n in range(count + 1):
            pos = start + (end - start) * n / count
            while i < len(self.dist) - 2 and self.dist[i + 1] < pos:
                i += 1
            if len(self.points) == 1:
                out.append((*self.points[0], pos))
                break
            span = self.dist[i + 1] - self.dist[i]
            t = 0 if span <= 0 else max(0, min(1, (pos - self.dist[i]) / span))
            (la, lo), (lb, lp) = self.points[i], self.points[i + 1]
            out.append((la + (lb - la) * t, lo + (lp - lo) * t, pos))
        return out

    def to_json(self):
        return {"line": encode(self.points), "marks": [[round(d), round(t)] for d, t in self.marks]}

    @classmethod
    def from_json(cls, data):
        return cls(decode(data["line"]), data["marks"])
