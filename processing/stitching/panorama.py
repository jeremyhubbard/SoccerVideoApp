"""The lens correction: both pictures are laid on one upright cylinder.

A wide-angle lens bends straight things, more so the further they are from its middle. The lens of this
camera is known (LENS), so for every spot of the result this file can say where it is in the recording.
On a cylinder, posts and people stand upright and keep their width up to the edges. Long level lines
stay slightly curved: no flat picture of 170 degrees can avoid both.

The eyes see less height to the sides, so the cylinder has a black outline. rectangle() fills it instead, by
enlarging the sides. That bends level lines more, but posts and people still stand upright.

calibrate() finds how the two eyes are turned to each other and which way is down. That is all a
calibration holds; Panorama does the rest. Directions are (right, down, ahead).
"""

import cv2
import numpy as np

EYE = 2028, 1080  # size of one eye's picture, upright and with normal proportions
FOCAL = 1040.0    # pixels per radian in the result: as sharp as the middle of the recording
# Strength, width/height of a pixel, and bend. Measured from the painted lines of two fields (fit_field.py),
# and checked on straight edges in a room (2026-12-31). The eyes' middles vary by some pixels per measurement.
LENS = 1.0405, 0.9935, -0.0209, 0.0632
CENTERS = (1201.0, 552.0), (990.0, 555.0)
# Where each eye is in the recorded frame: first column, columns for the whole eye
COLUMNS = {"whole": ((0, 960), (960, 960)), "cut": ((0, 1014), (1014, 1014))}
FRAME = 1920, 1080
BETWEEN = 1.10  # radians from one eye to the other, to start from
HALF_BAND = 340  # the join is evened out this far to both sides (less if the eyes see less of it)


# -- the lens ----------------------------------------------------------------

def to_eye(rays, lens, center):
    """Directions as an eye sees them -> pixels in its picture, and the angle from its middle."""
    x, y, z = rays[..., 0], rays[..., 1], rays[..., 2]
    flat = np.hypot(x, y) + 1e-9
    angle = np.arctan2(flat, z)
    bent = angle * (1 + lens[2] * angle**2 + lens[3] * angle**4) * 1000 * lens[0]
    return center[0] + lens[1] * bent * x / flat, center[1] + bent * y / flat, angle


def from_eye(points, lens, center):
    """The other way round: pixels (n, 2) -> directions (n, 3)."""
    x, y = (points[:, 0] - center[0]) / lens[1], points[:, 1] - center[1]
    r = np.hypot(x, y) + 1e-9
    table = np.linspace(0, 1.5, 3000)
    bent = np.maximum.accumulate(table * (1 + lens[2] * table**2 + lens[3] * table**4) * 1000 * lens[0])
    angle = np.interp(r, bent, table)
    return np.stack([np.sin(angle) * x / r, np.sin(angle) * y / r, np.cos(angle)], 1)


def in_frame(x, y, eye, layout):
    """Pixels of an eye's upright picture -> pixels of the recorded frame (the camera hangs upside down)."""
    first, columns = COLUMNS[layout][eye]
    return first + (EYE[0] - 0.5 - x) * columns / EYE[0] - 0.5, EYE[1] - 1 - y


def rays_at(u, v):
    """Spots on the cylinder, in pixels from straight ahead -> directions."""
    return np.stack([np.sin(u / FOCAL), v / FOCAL, np.cos(u / FOCAL)], -1)


def rotation(vector):
    return cv2.Rodrigues(np.asarray(vector, float))[0]


# -- using a calibration -----------------------------------------------------

class Panorama:
    """data: what calibrate() found. Tells where every pixel of the result is in the recording."""

    def __init__(self, data):
        self.lens, self.centers = data["lens"], data["centers"]
        self.turns = [np.array(t) for t in data["turns"]]  # level directions -> directions of each eye
        self.layout, self.gain = data["layout"], np.array(data["gain"], np.float32)
        self.left, self.top, self.width, self.height = data["view"]
        self.join = data["join"]  # column of the result where the eyes meet
        self.shape = data.get("rectangle")
        if self.shape:
            self.width, self.height, self.join = (self.shape[k] for k in ("width", "height", "join"))

    def cylinder(self, x, y):
        """Pixels of the result -> spots on the cylinder."""
        x, y = np.asarray(x, float), np.asarray(y, float)
        if not self.shape:
            return x + self.left, y + self.top
        u, depth, bend, lift = (np.interp(x, self.shape["x"], self.shape[k]) for k in ("u", "depth", "bend", "lift"))
        y, top = (y + 0.5) / self.height, self.shape["top"]
        v = top + depth * (bend * y + (1 - bend) * y * y)
        return u, v + lift * np.clip(1 - y * depth * bend / (1.3 * abs(top)), 0, 1) ** 1.5

    def spots(self, x, y, eye):
        """Pixels of the result -> pixels of that eye's upright picture, and whether it really sees them."""
        ray = rays_at(*self.cylinder(x, y)) @ self.turns[eye].T
        ex, ey, angle = to_eye(ray, self.lens, self.centers[eye])
        fx, _ = in_frame(ex, ey, eye, self.layout)
        first, columns = COLUMNS[self.layout][eye]
        last = min(first + columns, FRAME[0])
        seen = (fx > first + 2) & (fx < last - 3) & (ey > 2) & (ey < EYE[1] - 3) & (angle < 1.4)
        return ex, ey, seen

    def table(self, x, y, eye):
        ex, ey, seen = self.spots(x, y, eye)
        fx, fy = in_frame(ex, ey, eye, self.layout)
        return np.stack([fx, fy], -1).astype(np.float32), seen


def view_of(data):
    """What to show, and the join in the middle of what both eyes see. The whole field matters more than full
    corners: a picture without any black would lose the goals when the camera looks down on a field."""
    size, step = (4000, 3000), 8
    whole = Panorama({**data, "view": [-2000, -1500, *size], "join": 0})
    x, y = np.meshgrid(np.arange(0, size[0], step), np.arange(0, size[1], step))
    left, right = (whole.spots(x, y, eye)[2] for eye in (0, 1))
    both = np.where((left & right).sum(0) > 0.8 * max(1, (left & right).sum(0).max()))[0]
    if not len(both):
        raise ValueError("the two pictures don't overlap")
    join = int(both.mean())
    seen = np.where(np.arange(x.shape[1]) < join, left, right)
    # The rectangle with the most picture and the least black in it
    total = np.vstack([np.zeros(seen.shape[1]), np.cumsum(np.where(seen, 1.0, -1.0), 0)])
    best = (0,)
    for top in range(len(seen)):
        sums = np.cumsum(np.pad(total[top + 1 :] - total[top], ((0, 0), (1, 0))), 1)
        lowest = np.minimum.accumulate(sums, 1)
        row, end = np.unravel_index((sums - lowest).argmax(), sums.shape)
        if sums[row, end] - lowest[row, end] > best[0]:
            begin = int(np.argmax(sums[row] == lowest[row, end]))
            best = (sums[row, end] - lowest[row, end], top, top + 1 + int(row), begin, int(end))
    _, top, bottom, begin, end = best
    bottom = max(bottom, int(np.where(seen[:, join - 5 : join + 5].all(1))[0].max()) + 1)  # down to the near touchline
    return [begin * step - 2000, top * step - 1500, (end - begin) * step, (bottom - top) * step], (join - begin) * step


def rectangle(data, pixels=4.75e6, widest=3840):
    """How to fill a rectangle without any black: which part of each column to show, and how wide. Goes into
    data["rectangle"]. Columns that see less are enlarged, about as much in width as in height, so that people keep
    their proportions. The enlarging is mostly at the bottom, so that what's far away stays nearly level."""
    left, _, width, _ = data["view"]
    step, low, high = 8, -1500, 2000
    whole = Panorama({**{k: v for k, v in data.items() if k != "rectangle"}, "view": [left, low, width, high - low]})
    x, y = np.meshgrid(np.arange(0, width, step), np.arange(0, high - low, 4))
    seen = np.where(x < data["join"], whole.spots(x, y, 0)[2], whole.spots(x, y, 1)[2])
    rows = len(seen) - seen.argmax(0) - seen[::-1].argmax(0)
    fine = np.where((seen.sum(0) > 20) & (seen.sum(0) == rows))[0]  # at the very sides, the middle can be missing
    first, last = fine[0] + 1, fine[-1]
    seen, u = seen[:, first:last], x[0, first:last] + float(left)
    top, bottom = seen.argmax(0) * 4.0 + low, (len(seen) - 1 - seen[::-1].argmax(0)) * 4.0 + low

    def inside(edge):
        """The highest within 12 columns, then smoothed over no more than that: never beyond the edge itself."""
        edge = cv2.dilate(np.pad(edge, 12, "edge")[None].astype(np.float32), np.ones((1, 25)))
        return cv2.blur(cv2.blur(edge, (13, 1)), (13, 1))[0, 12:-12].astype(float) + 6

    top, bottom = inside(top), -inside(-bottom)
    middle = np.abs(u) < 0.7 * np.abs(u).max()
    same = min(top[middle].max(), -60.0)  # start at the same height everywhere, a little above the level of the camera
    # Where less is seen, only what's above that level is stretched, or the far side would bend up there
    depth, lift = bottom - same, np.maximum(top - same, 0)
    use = np.where((depth > 0.42 * depth.max()) & (lift < 0.75 * -same))[0]
    u, depth, lift = (a[use[0] : use[-1] + 1] for a in (u, depth, lift))
    less = depth.max() / depth
    at = np.concatenate([[0], np.cumsum((less[1:] + less[:-1]) / 2 * np.diff(u))])
    scale = min(widest / at[-1], np.sqrt(pixels / (at[-1] * depth.max())))
    wide, high = int(at[-1] * scale) // 16 * 16, int(depth.max() * scale) // 16 * 16
    x = np.append(np.arange(0, wide, 16), wide - 1)
    place = (x + 0.5) / wide * at[-1]
    parts = {"u": u, "depth": depth, "bend": np.minimum(less**0.6, 1.8), "lift": lift}
    return {
        "width": wide, "height": high, "join": int(round(np.interp(data["join"] + left, u, at) / at[-1] * wide)),
        "top": float(same), "x": x.tolist(), **{k: np.interp(place, at, part).round(4).tolist() for k, part in parts.items()},
    }


# -- evening out the join ----------------------------------------------------

class Join:
    """The eyes are some centimeters apart, so near things are at different places in their pictures and
    would jump at the join. This finds how far everything is apart in the frame at hand, and shifts both
    sides towards each other: nothing at the outer edges of the band, all the way at the join."""

    SMALL = 2  # the shifts are searched in a picture this many times smaller

    def __init__(self, panorama):
        p, h = panorama, panorama.height
        half = min(HALF_BAND, p.join, p.width - p.join) // 8 * 8
        y, x = np.mgrid[0:h, p.join - half : p.join + half]
        seen = p.table(x, y, 0)[1] & p.table(x, y, 1)[1]
        self.first, self.columns = p.join - half, 2 * half
        s = np.clip((x - p.join + 0.5) / (2 * half) * 1.15 + 0.5, 0, 1)
        self.share = (s * s * (3 - 2 * s)).astype(np.float32)  # 0: left eye only, 1: right eye only
        self.mix = np.clip((x - p.join + 0.5) / 16 + 0.5, 0, 1).astype(np.float32)
        solid = cv2.erode(np.pad(seen.astype(np.uint8), 1), np.ones((3, 3)), iterations=12)[1:-1, 1:-1].astype(np.float32)
        self.trust = cv2.GaussianBlur(solid, (0, 0), 8) * solid
        n = self.SMALL
        self.small_trust = self.trust[n // 2 :: n, n // 2 :: n].copy()
        self.small_places = np.s_[n // 2 :: n, n // 2 :: n]
        gy, gx = np.mgrid[0 : self.small_trust.shape[0], 0 : self.small_trust.shape[1]].astype(np.float32)
        self.gx, self.gy, self.small_share = gx, gy, self.share[self.small_places].copy()

    def shifts(self, a, b):
        """a, b: the band as each eye sees it (gray, smaller). How far things in b are from those in a,
        for each spot of the evened out picture. In pixels of the smaller picture."""
        search = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_MEDIUM)
        clear = cv2.createCLAHE(3.0, (8, 8))
        a, b = clear.apply(a), clear.apply(b)
        there, back = search.calc(a, b, None), search.calc(b, a, None)
        # Only what both directions agree on counts. The rest (seen by one eye only) is filled from around it.
        returned = cv2.remap(back, self.gx + there[..., 0], self.gy + there[..., 1], cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        off = np.hypot(*np.moveaxis(there + returned, -1, 0))
        sure = (off < 1.5).astype(np.float32) + 1e-3
        there = cv2.medianBlur(there, 5)
        near = cv2.GaussianBlur(sure, (0, 0), 3)
        flow = cv2.GaussianBlur(there * sure[..., None], (0, 0), 3) / near[..., None]
        flow = np.stack([np.clip(flow[..., 0], -45, 15), np.clip(flow[..., 1], -4, 4)], -1) * self.small_trust[..., None]
        out = flow
        for _ in range(3):
            out = cv2.remap(flow, self.gx - self.small_share * out[..., 0], self.gy - self.small_share * out[..., 1],
                            cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        return out

    def enlarge(self, shifts):
        return cv2.resize(shifts, (self.columns, self.share.shape[0]), interpolation=cv2.INTER_LINEAR) * self.SMALL


def brightness(panorama):
    """What to multiply each column of the result with (columns, 3), so that both eyes are equally bright at the join."""
    away = np.arange(panorama.width) - panorama.join + 0.5
    fade = np.clip(1 - np.abs(away) / 900, 0, 1)[:, None]
    return np.where(away[:, None] < 0, panorama.gain**fade, panorama.gain**-fade).astype(np.float32)


class PanoramaStitcher:
    """Frames as they were recorded -> the finished picture. Stands in for Stitcher in stereo_stitch.py."""

    crop = None

    def __init__(self, cfg, even=True):
        self.cfg, self.panorama = cfg, Panorama(cfg.panorama)
        p = self.panorama
        self.out_w, self.out_h = p.width, p.height
        y, x = np.mgrid[0 : p.height, 0 : p.width]
        (left, left_seen), (right, right_seen) = p.table(x, y, 0), p.table(x, y, 1)
        self.table = np.where((x < p.join)[..., None], left, right)
        self.seen = np.where(x < p.join, left_seen, right_seen)
        self.maps = cv2.convertMaps(self.table, None, cv2.CV_16SC2)
        self.gain = brightness(p)
        self.join = Join(p) if even else None
        if even:
            j = self.join
            self.band = np.s_[:, j.first : j.first + j.columns]
            self.eyes = [left[self.band].copy(), right[self.band].copy()]
            # How much each eye counts: a soft edge at the join, and only what it really sees
            a, b = (1 - j.mix) * left_seen[self.band], j.mix * right_seen[self.band]
            both = np.maximum(a + b, 1e-6)
            self.weights = [a / both, b / both]
            # Across the soft edge each eye keeps its own brightness, or the edge would show
            here, before = self.gain[self.band[1]], (np.arange(j.columns) < p.join - j.first)[:, None]
            self.gains = [np.where(before, here, self.gain[p.join - 1]), np.where(before, self.gain[p.join], here)]
            self.by, self.bx = np.mgrid[0 : p.height, 0 : j.columns].astype(np.float32)

    def stitch(self, frame):
        out = cv2.remap(frame, *self.maps, cv2.INTER_LINEAR) * self.gain * self.seen[..., None]
        if self.join:
            j, sides = self.join, 0
            small = [cv2.cvtColor(cv2.remap(frame, t[j.small_places], None, cv2.INTER_LINEAR), cv2.COLOR_BGR2GRAY) for t in self.eyes]
            shift = j.enlarge(j.shifts(*small))
            for table, part, weight, gain in zip(self.eyes, (-j.share, 1 - j.share), self.weights, self.gains):
                place = cv2.remap(table, self.bx + part * shift[..., 0], self.by + part * shift[..., 1],
                                  cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
                side = cv2.remap(frame, place, None, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
                sides = sides + side * gain * weight[..., None]
            out[self.band] = sides
        return np.clip(out + 0.5, 0, 255).astype(np.uint8)


# -- calibrating -------------------------------------------------------------

def straight_edges(gray):
    """Long, smooth, almost straight edges, as lists of points."""
    edges = cv2.Canny(cv2.GaussianBlur(gray, (5, 5), 0), 40, 110)
    shapes, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)
    out = []
    for shape in shapes:
        shape, i = shape[:, 0].astype(float), 0
        while i < len(shape) - 90:
            j, best = i + 90, None
            while j <= len(shape):
                part = shape[i:j]
                way = part[-1] - part[0]
                length = np.hypot(*way)
                if length < 0.65 * (j - i):
                    break
                along, across = (part - part[0]) @ way / length**2, (part - part[0]) @ [-way[1], way[0]] / length
                bend = np.polyfit(along, across, 2)
                if np.abs(np.polyval(bend, along) - across).max() > 1.8 or abs(bend[0]) > 0.12 * length:
                    break
                best, j = part, j + 25
            if best is None:
                i += 25
            else:
                out.append(best[::8])
                i += len(best)
    return out


def find_down(normals):
    """normals (n, 3): one per straight edge, at right angles to the plane it is seen in. Upright edges all lie
    in planes through "down". Returns the direction most agree on, near to straight down for the camera, and how many."""
    best = (0, None)
    pairs = np.array([(i, j) for i in range(len(normals)) for j in range(i)][:40000])
    if not len(pairs):
        return None, 0
    way = np.cross(normals[pairs[:, 0]], normals[pairs[:, 1]])
    size = np.linalg.norm(way, axis=1)
    way = way[size > 0.25] / size[size > 0.25][:, None]
    way *= np.sign(way[:, 1:2])
    way = way[(np.abs(way[:, 0]) < np.sin(np.radians(12))) & (np.abs(way[:, 2]) < np.sin(np.radians(45)))]
    for start in range(0, len(way), 2000):
        count = (np.abs(way[start : start + 2000] @ normals.T) < 0.012).sum(1)
        if len(count) and count.max() > best[0]:
            best = (int(count.max()), way[start + int(count.argmax())])
    if best[1] is None:
        return None, 0
    agree = np.abs(normals @ best[1]) < 0.012
    down = np.linalg.svd(normals[agree])[2][-1]
    return down * np.sign(down[1]), int(agree.sum())


def matches(frames, data):
    """The same things as both eyes see them: pixels (n, 2) in each eye's picture. data: how they're turned, roughly."""
    whole = Panorama({**data, "view": [-420, -560, 840, 1120], "join": 420})
    y, x = np.mgrid[0:1120, 0:840]
    tables = [whole.table(x, y, eye) for eye in (0, 1)]
    clear, sift = cv2.createCLAHE(3.0, (8, 8)), cv2.SIFT_create(contrastThreshold=0.01, edgeThreshold=15)
    seen = cv2.erode((tables[0][1] & tables[1][1]).astype(np.uint8) * 255, np.ones((15, 15)))
    found = []
    for frame in frames:
        spots = [sift.detectAndCompute(clear.apply(cv2.cvtColor(cv2.remap(frame, t, None, cv2.INTER_LINEAR), cv2.COLOR_BGR2GRAY)), seen)
                 for t, _ in tables]
        if any(d is None or len(k) < 2 for k, d in spots):
            continue
        for best, second in cv2.BFMatcher().knnMatch(spots[0][1], spots[1][1], k=2):
            a, b = spots[0][0][best.queryIdx].pt, spots[1][0][best.trainIdx].pt
            if best.distance < 0.75 * second.distance and abs(a[0] - b[0]) < 130 and abs(a[1] - b[1]) < 60:
                found.append((*a, *b))
    found = np.array(found).reshape(-1, 4)
    if len(found):  # one thing may have been found in every frame
        found = found[np.unique((found[:, :2] / 6).astype(int), axis=0, return_index=True)[1]]
    return [np.stack(whole.spots(found[:, 2 * e], found[:, 2 * e + 1], e)[:2], 1) for e in (0, 1)]


def calibrate(frames, layout, say=print):
    """frames: some of the recording, taken shortly after one another. Returns the calibration."""
    lens = list(LENS)
    data = dict(lens=lens, layout=layout, gain=[1.0, 1.0, 1.0])

    centers = [list(c) for c in CENTERS]

    def turned(p):
        """p: how the right eye is turned against the left one"""
        return [rotation(-p / 2), rotation(p / 2)]

    def gaps(p, a, b):
        turns = turned(p)
        # an eye's directions -> directions between the eyes
        return (from_eye(a, lens, centers[0]) @ turns[0] - from_eye(b, lens, centers[1]) @ turns[1]) * FOCAL

    # Only the turn is searched. Near things are at different places for the two eyes, and with the lens left
    # free it would bend to explain that: then distances on the field come out wrong.
    p = np.array([0, -BETWEEN, 0])
    for limit in (40.0, 8.0):  # again with better matches, once it's known how the eyes are turned
        a, b = matches(frames, {**data, "turns": turned(p), "centers": centers})
        if len(a) < 30:
            raise ValueError(f"only {len(a)} spots were found in both pictures. Choose a moment with more detail in the middle, and no players there.")
        for _ in range(25):  # Gauss-Newton; matches that are far off hardly count
            gap = gaps(p, a, b)
            off = np.linalg.norm(gap, axis=1)
            weight = 1 / np.sqrt(1 + (off / max(1.5, min(limit, 1.5 * float(np.median(off))))) ** 2)[:, None]
            slope = np.stack([((gaps(p + 1e-4 * e, a, b) - gap) * weight).ravel() / 1e-4 for e in np.eye(3)], 1)
            step = np.linalg.lstsq(slope, -(gap * weight).ravel(), rcond=None)[0]
            p = p + step
            if np.abs(step).max() < 1e-7:
                break
    turns = turned(p)
    off = np.linalg.norm(gaps(p, a, b), axis=1)
    fit = int((off < 15).sum())
    angle = np.degrees(np.linalg.norm(p))
    say(f"[align] {len(a)} spots seen by both eyes, {fit} of them fit (median {np.median(off):.1f} px off); the eyes are {angle:.1f} degrees apart")
    if fit < 25 or fit < 0.35 * len(a) or not 50 < angle < 75:
        raise ValueError("the two pictures couldn't be fitted together. Choose a moment with more detail in the middle, and no players there.")

    normals = []
    for eye in (0, 1):
        y, x = np.mgrid[0 : EYE[1], 0 : EYE[0]]
        fx, fy = in_frame(x, y, eye, layout)
        first, columns = COLUMNS[layout][eye]
        empty = fx > min(first + columns, FRAME[0]) - 1
        upright = cv2.remap(frames[0], fx.astype(np.float32), fy.astype(np.float32), cv2.INTER_LINEAR)
        for edge in straight_edges(cv2.cvtColor(upright, cv2.COLOR_BGR2GRAY)):
            way = np.abs(edge[-1] - edge[0])
            at = np.clip(edge.round().astype(int), 0, [EYE[0] - 1, EYE[1] - 1])
            # not the frame's own edge, and nothing that can't be upright
            if way[1] > 0.7 * way[0] and not empty[at[:, 1], at[:, 0]].any() and 8 < edge[:, 0].mean() < EYE[0] - 8:
                normals.append(np.linalg.svd(from_eye(edge, lens, centers[eye]) @ turns[eye])[2][-1])
    down, agree = find_down(np.array(normals).reshape(-1, 3))
    if agree >= 8:
        say(f"[align] level: {agree} upright edges agree, the camera looks {np.degrees(np.arcsin(down[2])):.0f} degrees down")
    else:
        down = np.array([0, np.cos(np.radians(18)), np.sin(np.radians(18))])
        say("[align] WARNING: too few upright edges to tell what's level. Assuming that the camera looks 18 degrees down. "
            "If posts lean in the preview, choose another moment.")
    ahead = np.array([0, 0, 1.0]) - down * down[2]
    ahead /= np.linalg.norm(ahead)
    level = np.stack([np.cross(down, ahead), down, ahead])  # directions between the eyes -> level
    data.update(turns=[(t @ level.T).tolist() for t in turns], centers=centers, upright=agree)
    data["view"], data["join"] = view_of(data)

    # How much brighter one eye is, where both see the same
    p = Panorama(data)
    half = min(200, p.join, p.width - p.join)
    y, x = np.mgrid[0 : p.height : 3, p.join - half : p.join + half : 3]
    tables = [p.table(x, y, eye) for eye in (0, 1)]
    both, ratios = tables[0][1] & tables[1][1], []
    for frame in frames:
        a, b = (cv2.GaussianBlur(cv2.remap(frame, t, None, cv2.INTER_LINEAR), (0, 0), 3).astype(np.float32) for t, _ in tables)
        fine = both & (a.min(2) > 12) & (b.min(2) > 12) & (a.max(2) < 235) & (b.max(2) < 235)
        if fine.sum() > 500:
            ratios.append(np.median(b[fine] / a[fine], 0))
    if ratios:
        data["gain"] = [float(g) for g in np.clip(np.sqrt(np.median(ratios, 0)), 0.8, 1.25)]
    say(f"[align] picture {p.width}x{p.height}, join at {p.join}, brightness evened out by {np.round(data['gain'], 3).tolist()}")
    return data


def best_of(found, say=print):
    """found: calibrations of several moments of one recording. Returns the one that most others agree with, so that
    a moment with players in the way, or a short look at something else, doesn't count."""
    def apart(a, b):  # degrees
        turns = [np.array(x) @ np.array(y).T for x, y in zip(a["turns"], b["turns"])]
        return max(np.degrees(np.linalg.norm(cv2.Rodrigues(t)[0])) for t in turns)

    level = [d for d in found if d["upright"] >= 8]
    if len(level) < 2:
        raise ValueError(f"only {len(level)} moments of this recording could be used")
    gaps = np.array([[apart(a, b) for b in level] for a in level])
    close = gaps < 1.0
    order = sorted(range(len(level)), key=lambda i: (-close[i].sum(), gaps[i][close[i]].mean()))
    best, agree = order[0], close[order[0]]
    if agree.sum() < max(2, len(level) / 3):
        raise ValueError("the moments of this recording gave different results")
    say(f"[align] {agree.sum()} of {len(level)} moments agree, within {gaps[best][agree].max():.1f} degrees")
    if (~agree).any() and np.median(gaps[best][~agree]) < 20 and (~agree).sum() >= 2:
        say("[align] The others differ. Maybe the camera was moved during the recording.")
    gain = np.median([level[i]["gain"] for i in np.where(agree)[0]], 0)
    return {**level[best], "gain": [float(g) for g in gain]}
