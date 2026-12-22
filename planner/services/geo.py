"""Distances, encoded lines and the grid used to look places up along a road."""

import bisect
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


def cells_around(lat, lon, radius_m):
    """Every grid square that could hold a point within radius_m."""
    row, col = _row_col(lat, lon)
    size = M_PER_DEG / CELLS_PER_DEG
    rows = math.ceil(radius_m / size)
    cols = math.ceil(radius_m / (size * max(0.1, math.cos(math.radians(lat)))))
    width = 360 * CELLS_PER_DEG
    return [r * width + c for r in range(row - rows, row + rows + 1) for c in range(col - cols, col + cols + 1)]


def decode(text, precision=5):
    factor = 10.0**precision
    points, index, lat, lon = [], 0, 0, 0
    while index < len(text):
        for axis in range(2):
            shift = result = 0
            while True:
                byte = ord(text[index]) - 63
                index += 1
                result |= (byte & 0x1F) << shift
                shift += 5
                if byte < 0x20:
                    break
            delta = ~(result >> 1) if result & 1 else result >> 1
            if axis == 0:
                lat += delta
            else:
                lon += delta
        points.append((lat / factor, lon / factor))
    return points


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
        for i in range(first + 1, last):
            px, py = xy[i][0] - ax, xy[i][1] - ay
            t = 0 if norm == 0 else max(0, min(1, (px * dx + py * dy) / norm))
            ex, ey = px - t * dx, py - t * dy
            d = ex * ex + ey * ey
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
        return (
            interpolate(self.dist, [p[0] for p in self.points], pos),
            interpolate(self.dist, [p[1] for p in self.points], pos),
        )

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
