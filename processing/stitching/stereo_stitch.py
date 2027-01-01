#!/usr/bin/env python3
"""
stereo_stitch.py
=================

Turns side-by-side dual-fisheye video from a stereorec-style RasPi camera
(https://github.com/jeremyhubbard/stereorec) into a single fisheye-corrected,
stitched panorama video.

The video frame is assumed to be [left_camera | right_camera] side by side,
each half the same fisheye lens.

WORKFLOW
--------
1. Pick fisheye-correction parameters (there's a decent default baked in,
   but every rig/lens is a bit different, so tune it if needed):

       python stereo_stitch.py undistort-preview video.ts --time 30 -o preview.png

   Look at preview.png. Straight lines in the real world (walls, fences,
   door frames) should look straight, not curved. Adjust --k1/--k2/--fx-scale
   /--zoom and re-run until it looks right.

2. Figure out how the two undistorted halves line up (this only needs to be
   done ONCE for a given camera rig -- the physical alignment between the
   two lenses doesn't change frame to frame).

   Try the automatic method first:

       python stereo_stitch.py align video.ts --time 30 -c config.json

   It'll report how many confident matches it found. If it's low confidence
   (which is common -- dual fisheye overlap zones are often low-texture,
   e.g. sky/grass, and there's real parallax between the two lenses that
   confuses feature matching), use the manual point-click tool instead
   (needs a display / X11, run this on your own desktop, not over SSH
   headless):

       python stereo_stitch.py align-manual video.ts --time 30 -c config.json

   Click the same real-world point in the left and right (undistorted)
   preview windows, alternating L, R, L, R... for at least 4-6 clearly
   identifiable points (fence post bases, corners, high-contrast edges --
   avoid people/moving objects if you can, and avoid the blurry outer
   edges of each lens). Press 's' to solve + save, 'r' to undo last click,
   'q' to quit.

3. Process the full video using the saved config:

       python stereo_stitch.py process video.ts -c config.json -o stitched.mp4

   Use --start/--end (seconds) to test on a short clip first before
   committing to the whole video, and --keep-audio to mux the original
   audio back in (requires ffmpeg on PATH).

NOTES
-----
- This does a single fixed alignment for the whole video (appropriate for a
  rigidly mounted rig -- recomputing per frame would just add jitter).
- Because the two lenses are physically separated (parallax), a flat
  homography/affine stitch will look great for background/far objects and
  can show some ghosting or double-edges on near objects in the overlap
  zone. That's inherent to stitching a stereo pair into a single panorama,
  not a bug in this script.
"""

import argparse
import json
import os
import subprocess
import sys
import time

import cv2
import numpy as np

import panorama
from speed import Speed

DEFAULT_FISHEYE = dict(
    fx_scale=0.7,   # focal length as a fraction of half-frame width; smaller = more aggressive dewarp
    fy_scale=0.7,
    k1=-0.4,
    k2=0.05,
    k3=0.0,
    k4=0.0,
    zoom=0.75,      # <1 zooms out (shows more of the corrected image, avoids heavy cropping)
)


# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------
class Config:
    def __init__(self, path=None):
        self.fisheye = dict(DEFAULT_FISHEYE)
        self.lens = None             # mild radial-distortion model {k1, k2, zoom}; replaces fisheye when set
        self.fisheye_enabled = True  # set False to stitch raw (still-fisheye) halves, no dewarp
        self.correct_aspect = False  # if True, apply aspect correction to every frame before splitting
        self.aspect_width = None     # target width/height/ratio for that correction (None = auto-double width)
        self.aspect_height = None
        self.aspect_ratio = None
        self.rotate_halves = 0       # 180 = rotate each half 180deg in place (cameras mounted upside down)
        self.transform = None       # 3x3 list, maps undistorted-RIGHT pixel -> undistorted-LEFT frame coords
        self.canvas_size = None     # [w, h]
        self.canvas_offset = None   # [ox, oy] -- left frame is pasted at this offset in the canvas
        self.blend_width = 30       # feather width (px) around the seam; 0 = hard cut, no blending at all
        self.half_size = None       # [w, h] of one undistorted half, cached for convenience
        self.crop = None            # [x, y, w, h] in canvas coords: largest all-valid rectangle
        self.crop_full = None       # the untrimmed crop (set by set-trim so trims never stack)
        self.residual = None        # smooth quadratic correction applied on top of `transform`
                                     # (fixes leftover lens distortion a homography cannot model)
        self.layout = "cut"         # where the two eyes meet in the recording, see detect_layout().
                                     # Configs saved before this existed are all for "cut" recordings.
        self.panorama = None        # the lens correction, see panorama.py. Replaces everything above
                                     # except half_size and layout.
        self.seam = None            # list of length canvas_h: x-coordinate (canvas coords) of the
                                     # low-difference cut line through the overlap, per row
        if path and os.path.exists(path):
            self.load(path)

    def load(self, path):
        with open(path) as f:
            d = json.load(f)
        self.fisheye.update(d.get("fisheye", {}))
        self.fisheye_enabled = d.get("fisheye_enabled", True)
        self.lens = d.get("lens")
        self.correct_aspect = d.get("correct_aspect", False)
        self.aspect_width = d.get("aspect_width")
        self.aspect_height = d.get("aspect_height")
        self.aspect_ratio = d.get("aspect_ratio")
        self.rotate_halves = d.get("rotate_halves", 0)
        self.transform = d.get("transform")
        self.canvas_size = d.get("canvas_size")
        self.canvas_offset = d.get("canvas_offset")
        self.blend_width = d.get("blend_width", self.blend_width)
        self.half_size = d.get("half_size")
        self.seam = d.get("seam")
        self.residual = d.get("residual")
        self.crop = d.get("crop")
        self.crop_full = d.get("crop_full")
        self.layout = d.get("layout", "cut")
        self.panorama = d.get("panorama")

    def save(self, path):
        d = dict(
            fisheye=self.fisheye,
            fisheye_enabled=self.fisheye_enabled,
            lens=self.lens,
            correct_aspect=self.correct_aspect,
            aspect_width=self.aspect_width,
            aspect_height=self.aspect_height,
            aspect_ratio=self.aspect_ratio,
            rotate_halves=self.rotate_halves,
            transform=self.transform,
            canvas_size=self.canvas_size,
            canvas_offset=self.canvas_offset,
            blend_width=self.blend_width,
            half_size=self.half_size,
            seam=self.seam,
            residual=self.residual,
            crop=self.crop,
            crop_full=self.crop_full,
            layout=self.layout,
            panorama=self.panorama,
        )
        with open(path, "w") as f:
            json.dump(d, f, indent=2)
        print(f"[config] saved to {path}")


# --------------------------------------------------------------------------
# Fisheye undistortion
# --------------------------------------------------------------------------
def build_undistort_maps(w, h, params):
    """Build remap tables for cv2.fisheye correction.

    Deliberately does NOT use cv2.fisheye.estimateNewCameraMatrixForUndistortRectify
    -- with this OpenCV build it produces inf/garbage new-camera-matrices for a lot
    of reasonable (negative k1) parameter choices. Instead we build new_K by hand
    from K and a simple zoom factor, which is robust and easy to reason about.
    """
    fx = w * params["fx_scale"]
    fy = w * params.get("fy_scale", params["fx_scale"])
    K = np.array([[fx, 0, w / 2], [0, fy, h / 2], [0, 0, 1]])
    D = np.array([params["k1"], params["k2"], params.get("k3", 0.0), params.get("k4", 0.0)])

    new_K = K.copy()
    zoom = params.get("zoom", 1.0)
    new_K[0, 0] *= zoom
    new_K[1, 1] *= zoom

    map1, map2 = cv2.fisheye.initUndistortRectifyMap(K, D, np.eye(3), new_K, (w, h), cv2.CV_16SC2)
    return map1, map2


def undistort(img, maps):
    map1, map2 = maps
    return cv2.remap(img, map1, map2, interpolation=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT)


def build_lens_maps(w, h, lens):
    """Remap tables for a mild radial lens-distortion correction (Brown model).

    Radius is measured in units of half the image width, so k1 = -0.05 means roughly a 5% pull-in
    at the left/right edge of the half-frame. A negative k1 describes a lens with barrel
    distortion (straight lines bow outward), which this undoes; a positive k1 describes pincushion.
    """
    f = w / 2.0
    K = np.array([[f, 0, w / 2.0], [0, f, h / 2.0], [0, 0, 1]], dtype=np.float64)
    D = np.array([lens.get("k1", 0.0), lens.get("k2", 0.0), 0, 0], dtype=np.float64)
    new_K = K.copy()
    z = lens.get("zoom", 1.0)
    new_K[0, 0] *= z
    new_K[1, 1] *= z
    return cv2.initUndistortRectifyMap(K, D, np.eye(3), new_K, (w, h), cv2.CV_16SC2)


def maybe_build_maps(w, h, cfg):
    """Returns undistort maps, or None if lens correction is turned off in the config."""
    if cfg.lens:
        return build_lens_maps(w, h, cfg.lens)
    if not cfg.fisheye_enabled:
        return None
    return build_undistort_maps(w, h, cfg.fisheye)


def maybe_undistort(img, maps):
    if maps is None:
        return img
    return undistort(img, maps)


def split_frame(frame):
    w = frame.shape[1]
    half = w // 2
    return frame[:, :half], frame[:, half:]


# --------------------------------------------------------------------------
# Seam finding -- pick the path through the overlap zone where the two
# cameras agree the most, so we can hard-cut there instead of blending
# across the whole overlap (which is what causes ghosting on anything
# that doesn't perfectly align, e.g. near/moving objects).
# --------------------------------------------------------------------------
def find_seam(canvas_l, canvas_r, left_valid, right_valid):
    """Dynamic-programming minimum-difference vertical-ish seam through the
    overlap region. Returns an array of length canvas_h giving the seam's
    x-coordinate (canvas space) for every row. Rows outside the overlap's
    vertical extent get the nearest valid row's seam x (flat extension)."""
    h, w = left_valid.shape
    overlap = left_valid & right_valid
    row_has_overlap = overlap.any(axis=1)

    if not row_has_overlap.any():
        # No overlap at all (degenerate alignment) -- fall back to a plain midline.
        return np.full(h, w // 2, dtype=np.int32)

    y0 = int(np.argmax(row_has_overlap))
    y1 = int(h - 1 - np.argmax(row_has_overlap[::-1]))

    diff = np.abs(canvas_l.astype(np.int32) - canvas_r.astype(np.int32)).sum(axis=2).astype(np.float64)
    BIG = 1e9
    cost = np.where(overlap, diff, BIG)
    sub = cost[y0:y1 + 1]  # rows we'll actually run DP over
    n_rows = sub.shape[0]

    dp = sub.copy()
    back = np.zeros((n_rows, w), dtype=np.int8)
    for y in range(1, n_rows):
        prev = dp[y - 1]
        left_shift = np.concatenate([[BIG], prev[:-1]])
        right_shift = np.concatenate([prev[1:], [BIG]])
        stacked = np.stack([left_shift, prev, right_shift])
        min_idx = np.argmin(stacked, axis=0)
        dp[y] = sub[y] + stacked[min_idx, np.arange(w)]
        back[y] = min_idx - 1  # -1, 0, +1

    seam_sub = np.zeros(n_rows, dtype=np.int32)
    seam_sub[-1] = int(np.argmin(dp[-1]))
    for y in range(n_rows - 2, -1, -1):
        nxt = seam_sub[y + 1]
        seam_sub[y] = np.clip(nxt + back[y + 1, nxt], 0, w - 1)

    seam = np.zeros(h, dtype=np.int32)
    seam[y0:y1 + 1] = seam_sub
    if y0 > 0:
        seam[:y0] = seam_sub[0]
    if y1 < h - 1:
        seam[y1 + 1:] = seam_sub[-1]
    return seam


# --------------------------------------------------------------------------
# Frame access helpers
# --------------------------------------------------------------------------
def resolve_target_dims(in_width, in_height, width=None, height=None, aspect_ratio=None):
    """
    Resolution order:
      1. Both width and height given -> use as-is.
      2. aspect_ratio given -> derive the missing dimension
         (using width or height if one was given, else the input's height).
      3. Only width given -> pair with input height.
      4. Only height given -> pair with input width.
      5. Nothing given -> default: double the input width, keep input height.
    """
    if width and height:
        return width, height

    if aspect_ratio:
        ratio = _parse_aspect_ratio(aspect_ratio)  # width / height
        if width:
            return width, round(width / ratio)
        if height:
            return round(height * ratio), height
        return round(in_height * ratio), in_height

    if width:
        return width, in_height

    if height:
        return in_width, height

    # Default behavior: double the width, keep the height
    return in_width * 2, in_height


def apply_rotate_halves(frame, rotate_halves):
    """Rotate each half of the side-by-side frame 180deg in place. For a rig mounted
    upside down this makes the picture upright AND puts the overlapping edges back
    next to each other in the middle of the frame."""
    if rotate_halves != 180:
        return frame
    left, right = split_frame(frame)
    return np.hstack([cv2.rotate(left, cv2.ROTATE_180), cv2.rotate(right, cv2.ROTATE_180)])


def grab_frame(video_path, t_seconds, correct_aspect=False, width=None, height=None, aspect_ratio=None,
               rotate_halves=0):
    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        sys.exit(f"Could not open video: {video_path}")
    cap.set(cv2.CAP_PROP_POS_MSEC, t_seconds * 1000.0)
    ok, frame = cap.read()
    cap.release()
    if not ok:
        sys.exit(f"Could not read a frame at t={t_seconds}s from {video_path}")
    if correct_aspect:
        in_h, in_w = frame.shape[:2]
        tw, th = resolve_target_dims(in_w, in_h, width, height, aspect_ratio)
        frame = cv2.resize(frame, (tw, th), interpolation=cv2.INTER_LINEAR)
    return apply_rotate_halves(frame, rotate_halves)


# --------------------------------------------------------------------------
# cmd: correct-aspect
#
# Ported from CorrectAspectRatio.py -- fixes aspect-ratio-distorted video
# from anamorphic / non-square-pixel dual-camera capture (e.g. a rig that
# writes horizontally-squeezed side-by-side frames). Same CLI, folded into
# this script so the whole pipeline (aspect correction -> align -> process)
# is one tool.
# --------------------------------------------------------------------------
ASPECT_EXTENSION_TO_FOURCC = {
    ".mp4": "mp4v",   # widely compatible; try --fourcc avc1 for H.264-in-mp4 if your build supports it
    ".m4v": "mp4v",
    ".mov": "mp4v",
    ".avi": "XVID",
    ".mkv": "X264",
    ".h264": "h264",
    ".264": "h264",
    # MPEG-TS (.ts) is more finicky -- support varies by OpenCV/FFmpeg build.
    # If VideoWriter.isOpened() fails for a .ts output, try in this order:
    #   --fourcc h264  (alternate FOURCC tag for the same codec)
    #   --fourcc mpg2  (MPEG-2, more universally supported for .ts, larger files)
    ".ts": "avc1",
}


def _parse_aspect_ratio(ratio_str):
    try:
        num_str, den_str = ratio_str.split(":")
        ratio = float(num_str) / float(den_str)
        if ratio <= 0:
            raise ValueError
        return ratio
    except (ValueError, ZeroDivisionError):
        sys.exit(f"Invalid --aspect-ratio '{ratio_str}'. Expected format like '32:9'.")


def _compute_target_dims(args, in_width, in_height):
    return resolve_target_dims(in_width, in_height, args.width, args.height, args.aspect_ratio)


def _resolve_aspect_fourcc(args):
    if args.fourcc:
        return args.fourcc
    ext = os.path.splitext(args.output)[1].lower()
    if ext in ASPECT_EXTENSION_TO_FOURCC:
        return ASPECT_EXTENSION_TO_FOURCC[ext]
    sys.exit(
        f"Don't know a default codec for output extension '{ext}'. "
        f"Pass --fourcc explicitly (e.g. --fourcc XVID)."
    )


def cmd_correct_aspect(args):
    cap = cv2.VideoCapture(args.input)
    if not cap.isOpened():
        sys.exit(f"Could not open input video: {args.input}")

    in_width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    in_height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0

    target_width, target_height = _compute_target_dims(args, in_width, in_height)
    fourcc_str = _resolve_aspect_fourcc(args)

    print(f"[correct-aspect] input:  {args.input} ({in_width}x{in_height} @ {fps:.2f} fps)")
    print(f"[correct-aspect] output: {args.output} ({target_width}x{target_height}, codec={fourcc_str})")

    fourcc = cv2.VideoWriter_fourcc(*fourcc_str)
    out = cv2.VideoWriter(args.output, fourcc, fps, (target_width, target_height))
    if not out.isOpened():
        cap.release()
        sys.exit(f"Could not open output writer for: {args.output}\n"
                  f"(Usually means your OpenCV/FFmpeg build doesn't have a muxer/encoder for "
                  f"this container+codec combo -- try a different --fourcc, see the "
                  f"ASPECT_EXTENSION_TO_FOURCC comment in this script for suggestions.)")

    frame_count = 0
    while cap.isOpened():
        ret, frame = cap.read()
        if not ret:
            break
        resized_frame = cv2.resize(
            frame, (target_width, target_height), interpolation=cv2.INTER_LINEAR
        )
        out.write(resized_frame)
        frame_count += 1
        if frame_count % 300 == 0:
            print(f"[correct-aspect] {frame_count} frames done")

    cap.release()
    out.release()
    print(f"[correct-aspect] done, wrote {frame_count} frames to {args.output}")


# --------------------------------------------------------------------------
# cmd: undistort-preview
# --------------------------------------------------------------------------
def _aspect_kwargs(args):
    return dict(correct_aspect=args.correct_aspect, width=args.width,
                height=args.height, aspect_ratio=args.aspect_ratio,
                rotate_halves=args.rotate_halves)


def cmd_undistort_preview(args):
    frame = grab_frame(args.video, args.time, **_aspect_kwargs(args))
    left, right = split_frame(frame)
    h, w = left.shape[:2]

    params = dict(DEFAULT_FISHEYE)
    if args.fx_scale is not None:
        params["fx_scale"] = params["fy_scale"] = args.fx_scale
    if args.k1 is not None:
        params["k1"] = args.k1
    if args.k2 is not None:
        params["k2"] = args.k2
    if args.k3 is not None:
        params["k3"] = args.k3
    if args.k4 is not None:
        params["k4"] = args.k4
    if args.zoom is not None:
        params["zoom"] = args.zoom

    maps = build_undistort_maps(w, h, params)
    ul = undistort(left, maps)
    ur = undistort(right, maps)

    before = np.hstack([left, right])
    after = np.hstack([ul, ur])
    combo = np.vstack([before, after])
    cv2.imwrite(args.output, combo)
    print(f"[undistort-preview] params used: {params}")
    print(f"[undistort-preview] top row = original, bottom row = corrected -> {args.output}")


# --------------------------------------------------------------------------
# cmd: align (automatic)
# --------------------------------------------------------------------------
def _three_frames(video, seconds):
    """Three pictures, one second apart. Fewer or none if they can't be read."""
    cap, frames = cv2.VideoCapture(video), []
    if seconds:
        cap.set(cv2.CAP_PROP_POS_MSEC, seconds * 1000.0)
    for i in range(61):
        ok, frame = cap.read() if i % 30 == 0 else (cap.grab(), None)
        if not ok:
            break
        if i % 30 == 0:
            frames.append(frame)
    cap.release()
    return frames


def _calibrate_by_itself(video, layout, moments=9):
    """Calibrates at several moments all through the recording, and takes what most of them agree on."""
    from concurrent.futures import ThreadPoolExecutor
    cap = cv2.VideoCapture(video)
    seconds = cap.get(cv2.CAP_PROP_FRAME_COUNT) / (cap.get(cv2.CAP_PROP_FPS) or 30.0)
    cap.release()

    def at(moment):
        said = []
        try:
            frames = _three_frames(video, moment)
            data = panorama.calibrate(frames, layout, said.append) if frames else None
        except ValueError as ex:
            data, said = None, [f"[align] {ex}"]
        return data, said or ["[align] no picture could be read"]

    found = []
    with ThreadPoolExecutor(3) as pool:
        times = [seconds * (i + 0.5) / moments for i in range(moments)]
        for moment, (data, said) in zip(times, pool.map(at, times)):
            print(f"[align] at {int(moment) // 60}:{int(moment) % 60:02}: {'ok' if data else said[-1].removeprefix('[align] ')}", flush=True)
            if data:
                found.append(data)
    try:
        return panorama.best_of(found)
    except ValueError as ex:
        raise ValueError(f"This recording couldn't be calibrated by itself: {ex}.") from None


def _align_panorama(args):
    """A calibration with the lens correction: see panorama.py."""
    if args.rotate_halves != 180:
        sys.exit("--model panorama is for cameras that hang upside down: add --rotate-halves 180")
    cfg = Config()
    cfg.fisheye_enabled, cfg.half_size = False, [960, 1080]
    cfg.layout = detect_layout(args.video)
    if cfg.layout is None:
        sys.exit("[align] Can't tell this recording's layout: it's too dark or partly unreadable. Use another recording.")
    print(f"[layout] {LAYOUT_NAMES[cfg.layout]}")
    try:
        if args.auto:
            cfg.panorama = _calibrate_by_itself(args.video, cfg.layout)
        else:
            frames = _three_frames(args.video, args.time)
            if not frames:
                sys.exit(f"Could not read a frame at t={args.time}s from {args.video}")
            cfg.panorama = panorama.calibrate(frames, cfg.layout)
    except ValueError as ex:
        sys.exit(f"[align] {ex}")
    cfg.save(args.config)


def cmd_shape(args):
    """Choose the outline of the picture. Leaves the file alone if nothing changes, so that stitching can go on."""
    cfg = Config(args.config)
    if not cfg.panorama:
        sys.exit("[shape] Only calibrations made with --model panorama can be shaped.")
    data = {k: v for k, v in cfg.panorama.items() if k != "rectangle"}
    if args.shape == "rectangle":
        data["rectangle"] = panorama.rectangle(data)
    if data != cfg.panorama:
        cfg.panorama = data
        cfg.save(args.config)
    p = panorama.Panorama(data)
    print(f"[shape] {args.shape}: {p.width}x{p.height}")


def cmd_align(args):
    if args.model == "panorama":
        return _align_panorama(args)
    cfg = Config(args.config if os.path.exists(args.config) else None)
    if args.no_fisheye:
        cfg.fisheye_enabled = False
    cfg.lens = None
    if args.lens_k1 is not None or args.lens_k2 is not None:
        cfg.lens = dict(k1=args.lens_k1 or 0.0, k2=args.lens_k2 or 0.0, zoom=args.lens_zoom)
        cfg.fisheye_enabled = False
        print(f"[align] mild lens correction: {cfg.lens}")
    cfg.correct_aspect = args.correct_aspect
    cfg.aspect_width = args.width
    cfg.aspect_height = args.height
    cfg.aspect_ratio = args.aspect_ratio
    cfg.rotate_halves = args.rotate_halves
    cfg.layout = _layout_for_config(args.video)

    frame = grab_frame(args.video, args.time, **_aspect_kwargs(args))
    left, right = split_frame(frame)
    h, w = left.shape[:2]
    cfg.half_size = [w, h]

    maps = maybe_build_maps(w, h, cfg)
    ul = maybe_undistort(left, maps)
    ur = maybe_undistort(right, maps)
    cv2.imwrite("align_debug_left.png", ul)
    cv2.imwrite("align_debug_right.png", ur)

    g1 = cv2.cvtColor(ul, cv2.COLOR_BGR2GRAY)
    g2 = cv2.cvtColor(ur, cv2.COLOR_BGR2GRAY)
    clahe = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8))
    g1 = clahe.apply(g1)
    g2 = clahe.apply(g2)

    sift = cv2.SIFT_create(nfeatures=0, contrastThreshold=0.01, edgeThreshold=15)
    kp1, des1 = sift.detectAndCompute(g1, None)
    kp2, des2 = sift.detectAndCompute(g2, None)

    if des1 is None or des2 is None or len(kp1) < 4 or len(kp2) < 4:
        print("[align] Not enough keypoints detected. Use align-manual instead.")
        return

    bf = cv2.BFMatcher()
    matches = bf.knnMatch(des1, des2, k=2)
    good = [m for m, n in matches if m.distance < args.ratio * n.distance]

    # Restrict to matches that are geometrically plausible for a left-camera /
    # right-camera overlap: the left keypoint should be in the right portion
    # of the left image, and the right keypoint in the left portion of the
    # right image.
    frac = args.overlap_frac
    filtered = []
    for m in good:
        xl = kp1[m.queryIdx].pt[0]
        xr = kp2[m.trainIdx].pt[0]
        if xl > w * (1 - frac) and xr < w * frac:
            filtered.append(m)

    print(f"[align] keypoints L/R: {len(kp1)}/{len(kp2)}  ratio-test matches: {len(good)}  "
          f"region-filtered: {len(filtered)}")

    if len(filtered) < 4:
        print("[align] Too few candidate matches survive region filtering.")
        print("[align] Try --time at a different point in the video (more texture "
              "in the overlap zone helps), or use align-manual.")
        return

    src = np.float32([kp1[m.queryIdx].pt for m in filtered])
    dst = np.float32([kp2[m.trainIdx].pt for m in filtered])

    if getattr(args, "model", "similarity") == "homography":
        M, inliers = cv2.findHomography(dst, src, cv2.RANSAC, args.ransac_thresh,
                                        maxIters=10000, confidence=0.995)
    else:
        M, inliers = cv2.estimateAffinePartial2D(
            dst, src, method=cv2.RANSAC, ransacReprojThreshold=args.ransac_thresh,
            confidence=0.995, maxIters=10000
        )

    n_inliers = int(inliers.sum()) if inliers is not None else 0
    print(f"[align] RANSAC inliers: {n_inliers} / {len(filtered)}")

    if M is None or n_inliers < args.min_inliers:
        print(f"[align] Confidence too low (need >= {args.min_inliers} inliers).")
        print("[align] This is common for dual-fisheye rigs -- low texture and real")
        print("[align] parallax between the lenses confuse automatic matching.")
        print("[align] Recommended: python stereo_stitch.py align-manual "
              f"{args.video} --time {args.time} -c {args.config}")
        return

    H = M if M.shape[0] == 3 else np.vstack([M, [0, 0, 1]])
    ok, dmin, mmax = _homography_is_sane(H, w, h)
    if not ok:
        if getattr(args, "model", "similarity") != "homography":
            print(f"[align] The fitted alignment is geometrically unstable (denominator {dmin:.2f}). "
                  f"Try a different --time. Nothing was saved.")
            return
        keep = inliers.ravel().astype(bool) if inliers is not None else np.ones(len(src), bool)
        H2, kept, rms = _tame_homography(H, src[keep], dst[keep], w, h)
        print(f"[align] The full perspective fit is unstable here (denominator {dmin:.2f}); "
              f"keeping {kept * 100:.0f}% of its perspective, with a smooth correction on top "
              f"(rms before that correction: {rms:.1f}px).")
        H = H2
    cfg.residual = None
    cfg.want_crop = not getattr(args, "no_crop", False)
    if getattr(args, "residual", False) and getattr(args, "model", "") == "homography":
        pr = cv2.perspectiveTransform(dst.reshape(-1, 1, 2).astype(np.float64),
                                      H.astype(np.float64)).reshape(-1, 2)
        cfg.residual = fit_residual(src.astype(np.float64), pr, w, h)
        print(f"[align] residual correction: {cfg.residual['n']} matches, "
              f"rms {cfg.residual['rms_before']:.1f}px -> {cfg.residual['rms_after']:.1f}px")
    if args.blend_width is not None:
        cfg.blend_width = args.blend_width
    _finish_alignment(cfg, H, w, h, args.config, ul=ul, ur=ur)
    print("[align] Confidence looks reasonable, but please sanity-check with "
          "`process --start ... --end ...` on a short clip before running the "
          "full video.")


def _tame_homography(H, src, dst, w, h, min_den=0.5, max_mag=8.0):
    """Reduce the perspective terms of H (right -> left) until the picture stays well inside the
    stable region, refitting the affine part to the matches for each trial. Returns (H2, s, rms)
    where s in [0, 1] is the fraction of the original perspective that was kept."""
    H = H / H[2, 2]
    p0 = H[2, :2].copy()
    x, y = dst[:, 0].astype(np.float64), dst[:, 1].astype(np.float64)
    X, Y = src[:, 0].astype(np.float64), src[:, 1].astype(np.float64)

    def build(sc):
        p = p0 * sc
        d = 1.0 + p[0] * x + p[1] * y
        A = np.column_stack([x, y, np.ones_like(x)])
        abc, *_ = np.linalg.lstsq(A, X * d, rcond=None)
        dfe, *_ = np.linalg.lstsq(A, Y * d, rcond=None)
        Hs = np.array([[abc[0], abc[1], abc[2]], [dfe[0], dfe[1], dfe[2]], [p[0], p[1], 1.0]])
        ok, _, _ = _homography_is_sane(Hs, w, h, max_mag=max_mag, min_den=min_den)
        pr = cv2.perspectiveTransform(dst.reshape(-1, 1, 2).astype(np.float64), Hs).reshape(-1, 2)
        rms = float(np.sqrt(np.mean(np.sum((pr - src) ** 2, axis=1))))
        return Hs, ok, rms

    Hs, ok, rms = build(1.0)
    if ok:
        return Hs, 1.0, rms
    lo, hi = 0.0, 1.0
    best = build(0.0)
    best_s = 0.0
    for _ in range(14):
        mid = (lo + hi) / 2
        cand = build(mid)
        if cand[1]:
            lo, best, best_s = mid, cand, mid
        else:
            hi = mid
    return best[0], best_s, best[2]


def _homography_is_sane(H, w, h, max_mag=10.0, min_den=0.3):
    """A planar stitch of two strongly rotated wide-angle views can degenerate (the horizon line of
    the homography crosses the picture). Returns (ok, min_denominator, max_area_magnification)."""
    xs, ys = np.meshgrid(np.linspace(0, w, 41), np.linspace(0, h, 23))
    P = np.stack([xs.ravel(), ys.ravel(), np.ones(xs.size)])
    den = (H @ P)[2]
    if den.min() <= 1e-6:
        return False, float(den.min()), float("inf")
    mag = abs(np.linalg.det(H)) / np.abs(den) ** 3
    return bool(den.min() >= min_den and mag.max() <= max_mag), float(den.min()), float(mag.max())


def _finish_alignment(cfg, H, w, h, config_path, ul=None, ur=None):
    """Given transform H (maps undistorted-right -> undistorted-left coords),
    compute the output canvas, the low-ghost seam, and save everything to config."""
    corners_r = np.float32([[0, 0], [w, 0], [w, h], [0, h]]).reshape(-1, 1, 2)
    warped_corners = cv2.perspectiveTransform(corners_r, H).reshape(-1, 2)
    corners_l = np.float32([[0, 0], [w, 0], [w, h], [0, h]])

    all_corners = np.vstack([corners_l, warped_corners])
    min_x, min_y = np.floor(all_corners.min(axis=0)).astype(int)
    max_x, max_y = np.ceil(all_corners.max(axis=0)).astype(int)

    canvas_w = max_x - min_x
    canvas_h = max_y - min_y
    offset = (-min_x, -min_y)

    cfg.transform = H.tolist()
    cfg.canvas_size = [int(canvas_w), int(canvas_h)]
    cfg.canvas_offset = [int(offset[0]), int(offset[1])]
    cfg.half_size = [int(w), int(h)]

    if ul is not None and ur is not None:
        ox, oy = cfg.canvas_offset
        T = np.array([[1, 0, ox], [0, 1, oy], [0, 0, 1]], dtype=np.float64)
        M_right = T @ H

        canvas_l = np.zeros((canvas_h, canvas_w, 3), dtype=np.uint8)
        canvas_l[oy:oy + h, ox:ox + w] = ul
        rmap = build_right_map(cfg)
        canvas_r = warp_right(ur, M_right, (canvas_w, canvas_h), rmap)

        left_mask = np.zeros((canvas_h, canvas_w), dtype=bool)
        left_mask[oy:oy + h, ox:ox + w] = True
        right_mask = warp_right(np.full((h, w), 255, dtype=np.uint8),
                                M_right, (canvas_w, canvas_h), rmap) > 0

        seam = find_seam(canvas_l, canvas_r, left_mask, right_mask)
        cfg.seam = seam.tolist()
        if getattr(cfg, "want_crop", True):
            cfg.crop = largest_valid_rect(left_mask | right_mask)
            cfg.crop_full = None
            print(f"[align] rectangular crop [x,y,w,h] = {cfg.crop} "
                  f"(of canvas {canvas_w}x{canvas_h})")
        else:
            cfg.crop = None
        overlap_cols = int((left_mask & right_mask).any(axis=0).sum())
        print(f"[align] seam computed (overlap ~{overlap_cols}px wide, "
              f"blend_width={cfg.blend_width}px feather around the cut)")
    else:
        cfg.seam = None

    cfg.save(config_path)
    print(f"[align] canvas size: {cfg.canvas_size}, offset: {cfg.canvas_offset}")


# --------------------------------------------------------------------------
# cmd: align-manual
# --------------------------------------------------------------------------
def cmd_align_manual(args):
    cfg = Config(args.config if os.path.exists(args.config) else None)
    if args.no_fisheye:
        cfg.fisheye_enabled = False
    cfg.correct_aspect = args.correct_aspect
    cfg.aspect_width = args.width
    cfg.aspect_height = args.height
    cfg.aspect_ratio = args.aspect_ratio
    cfg.rotate_halves = args.rotate_halves
    cfg.layout = _layout_for_config(args.video)

    frame = grab_frame(args.video, args.time, **_aspect_kwargs(args))
    left, right = split_frame(frame)
    h, w = left.shape[:2]

    maps = maybe_build_maps(w, h, cfg)
    ul = maybe_undistort(left, maps)
    ur = maybe_undistort(right, maps)

    gap = 20
    canvas_h = h
    canvas_w = w * 2 + gap
    display = np.zeros((canvas_h, canvas_w, 3), dtype=np.uint8)
    display[:, :w] = ul
    display[:, w + gap:] = ur

    points_left = []
    points_right = []
    window = "align-manual  |  click matching pt in LEFT then RIGHT, repeating.  " \
             "keys: s=solve&save  r=undo  q=quit"

    def redraw():
        img = display.copy()
        for i, p in enumerate(points_left):
            cv2.circle(img, p, 6, (0, 255, 0), 2)
            cv2.putText(img, str(i + 1), (p[0] + 8, p[1] - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 0), 2)
        for i, p in enumerate(points_right):
            pr = (p[0] + w + gap, p[1])
            cv2.circle(img, pr, 6, (0, 128, 255), 2)
            cv2.putText(img, str(i + 1), (pr[0] + 8, pr[1] - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 128, 255), 2)
        cv2.imshow(window, img)

    def on_mouse(event, x, y, flags, param):
        if event != cv2.EVENT_LBUTTONDOWN:
            return
        if x < w:
            if len(points_left) == len(points_right):
                points_left.append((x, y))
            else:
                print("[align-manual] click the matching point in the RIGHT image next")
        else:
            rx = x - (w + gap)
            if not (0 <= rx < w):
                return
            if len(points_right) < len(points_left):
                points_right.append((rx, y))
            else:
                print("[align-manual] click the matching point in the LEFT image next")
        redraw()

    cv2.namedWindow(window)
    cv2.setMouseCallback(window, on_mouse)
    redraw()
    print("[align-manual] Click the SAME real-world point in left, then right image.")
    print("[align-manual] Repeat for >=4 (6-8 recommended) well-spread, non-moving points.")
    print("[align-manual] Prefer sharp corners/edges; avoid the blurry outer edge of each lens.")

    while True:
        key = cv2.waitKey(20) & 0xFF
        if key == ord("q"):
            break
        elif key == ord("r"):
            if len(points_right) > len(points_left):
                points_right.pop()
            elif points_left:
                points_left.pop()
            redraw()
        elif key == ord("s"):
            if len(points_left) < 4 or len(points_left) != len(points_right):
                print(f"[align-manual] Need >=4 completed pairs. Have "
                      f"{len(points_left)} left / {len(points_right)} right.")
                continue
            src = np.float32(points_left)
            dst = np.float32(points_right)
            if len(points_left) == 4:
                H = cv2.getPerspectiveTransform(dst, src)
            else:
                H, inliers = cv2.findHomography(dst, src, cv2.RANSAC, 5.0)
                if H is None:
                    print("[align-manual] Homography solve failed, try different/more points.")
                    continue
            if args.blend_width is not None:
                cfg.blend_width = args.blend_width
            _finish_alignment(cfg, H, w, h, args.config, ul=ul, ur=ur)
            print("[align-manual] Saved. Press q to exit, or keep clicking + 's' again to refine.")

    cv2.destroyAllWindows()


# --------------------------------------------------------------------------
# cmd: set-blend-width (quick tweak, no realignment needed)
# --------------------------------------------------------------------------
def cmd_set_blend_width(args):
    cfg = Config(args.config)
    if cfg.seam is None:
        print("[set-blend-width] Warning: config has no seam yet (old alignment). "
              "Blend width will use the legacy full-overlap ramp until you re-run align.")
    cfg.blend_width = args.width
    cfg.save(args.config)


def cmd_set_trim(args):
    """Cut a strip off the left/right edge of the saved rectangular crop (no realignment)."""
    cfg = Config(args.config)
    if not cfg.crop:
        sys.exit("[set-trim] this config has no rectangular crop; re-run align without --no-crop")
    if cfg.crop_full is None:
        cfg.crop_full = [int(v) for v in cfg.crop]
    full = [int(v) for v in cfg.crop_full]
    x, y, w, h = full
    tl, tr = int(args.left), int(args.right)
    nw = w - tl - tr
    nw -= nw % 2
    if nw < 200:
        sys.exit("[set-trim] that would remove too much")
    cfg.crop = [x + tl, y, nw, h]
    cfg.save(args.config)
    print(f"[set-trim] crop is now {cfg.crop} (output {nw}x{h}; trimmed {tl}px left, {tr}px right)")


def _check_frame_size(cap, cfg, video_path, config_path):
    """Catch the common mistake of running process/stitch-preview against a
    different video than the one align/align-manual was calibrated on --
    otherwise this fails deep inside numpy with a confusing broadcast error."""
    if not cfg.half_size:
        return
    actual_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    actual_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    if cfg.correct_aspect:
        actual_w, actual_h = resolve_target_dims(actual_w, actual_h, cfg.aspect_width,
                                                  cfg.aspect_height, cfg.aspect_ratio)
    _check_dims(actual_w, actual_h, cfg, video_path, config_path)


def _check_dims(actual_w, actual_h, cfg, video_path, config_path):
    if not cfg.half_size:
        return
    expected_w = cfg.half_size[0] * 2
    expected_h = cfg.half_size[1]
    if actual_w != expected_w or actual_h != expected_h:
        sys.exit(
            f"[error] '{video_path}' is {actual_w}x{actual_h}, but '{config_path}' was "
            f"calibrated against a {expected_w}x{expected_h} video (halves of "
            f"{cfg.half_size[0]}x{cfg.half_size[1]} each).\n"
            f"This usually means you ran align/align-manual on one video (e.g. after "
            f"correct-aspect) and process/stitch-preview on a different one. Point "
            f"them at the same file, or re-run align on '{video_path}' to make a "
            f"config for it."
        )


# --------------------------------------------------------------------------
# Recording layout
#
# StereoRec recordings are 1920x1080 in two different layouts:
#   "cut"    until December 2026: the Pi's encoder dropped the last 108 of 2028 columns
#            (part of the right eye), so the eyes meet near column 1011.
#   "whole"  after that: the whole picture is squeezed to 1920, so they meet near 957.
# The frame size is the same, but a calibration made on one layout stitches the other
# wrongly (players show up twice). The line where the eyes meet tells them apart.
# --------------------------------------------------------------------------
LAYOUT_COLUMNS = {"whole": (952, 964), "cut": (1005, 1017)}
LAYOUT_NAMES = {"whole": "new layout: both eyes complete",
                "cut": "old layout: right eye cut off, recorded before the 1920x1080 update"}


def detect_layout(video_path, samples=8):
    """"whole", "cut", or None if it can't be told (too dark, unreadable, another frame size)."""
    cap = cv2.VideoCapture(video_path)
    seconds = cap.get(cv2.CAP_PROP_FRAME_COUNT) / (cap.get(cv2.CAP_PROP_FPS) or 30.0)
    edges = []
    for i in range(2 * samples):
        if i < samples:
            cap.set(cv2.CAP_PROP_POS_MSEC, 1000.0 * max(0.0, seconds) * (i + 0.5) / samples)
        elif edges:
            break
        elif i == samples:   # seeking fails on files with a jump in their timestamps: use the start
            cap.release()
            cap = cv2.VideoCapture(video_path)
        ok, frame = cap.read()
        if not ok:
            continue
        if frame.shape[:2] != (1080, 1920):
            break
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY).astype(np.float32)
        edges.append(np.abs(np.diff(gray, axis=1)).mean(axis=0))
    cap.release()
    if not edges:
        return None
    edge = np.mean(edges, axis=0)
    typical = max(float(np.median(edge[900:1080])), 0.5)
    score = {name: float(edge[a:b].max()) / typical for name, (a, b) in LAYOUT_COLUMNS.items()}
    best, other = sorted(score, key=score.get, reverse=True)
    return best if score[best] >= 3.0 and score[best] >= 1.5 * score[other] else None


def _check_layout(videos, cfg, config_path):
    """Stop before hours of work if the calibration is for the other recording layout."""
    if not (cfg.transform or cfg.panorama) or cfg.layout not in LAYOUT_COLUMNS:
        return
    for video in videos:
        found = detect_layout(video)
        if found is None:
            print(f"[layout] WARNING: can't tell the layout of {video}. Check a short slice "
                  f"before rendering all of it.")
        elif found != cfg.layout:
            sys.exit(
                f"[error] The calibration doesn't fit this recording, so the result would be wrong "
                f"(players would show up twice).\n"
                f"  recording:   {video}\n"
                f"               {LAYOUT_NAMES[found]}\n"
                f"  calibration: {config_path}\n"
                f"               {LAYOUT_NAMES[cfg.layout]}\n"
                f"Use a calibration made on a recording with the same layout, or run `align` on "
                f"this recording with a new config name (-c)."
            )


def _layout_for_config(video):
    layout = detect_layout(video)
    if layout is None:
        print("[layout] WARNING: can't tell this recording's layout, so later runs won't check it.")
        return "unknown"
    print(f"[layout] {LAYOUT_NAMES[layout]}")
    return layout


# --------------------------------------------------------------------------
# Residual (non-planar / leftover distortion) correction
# --------------------------------------------------------------------------
def _poly_terms(x, y):
    return np.stack([np.ones_like(x), x, y, x * x, x * y, y * y], axis=-1)


def fit_residual(src, p, w, h, max_resid=40.0):
    """Fit a smooth quadratic displacement field e(q) so that p - src ~= e(src).
    src: matched points in left coords, p: right points mapped by H into left coords."""
    e = p - src
    keep = np.linalg.norm(e, axis=1) < max_resid
    for _ in range(3):
        x = src[keep, 0] / w
        y = src[keep, 1] / h
        A = _poly_terms(x, y)
        cx, *_ = np.linalg.lstsq(A, e[keep, 0], rcond=None)
        cy, *_ = np.linalg.lstsq(A, e[keep, 1], rcond=None)
        xa, ya = src[:, 0] / w, src[:, 1] / h
        At = _poly_terms(xa, ya)
        res = np.hypot(At @ cx - e[:, 0], At @ cy - e[:, 1])
        thr = max(2.0, 3.0 * float(np.median(res[keep])))
        keep = res < thr
    return dict(cx=cx.tolist(), cy=cy.tolist(),
                bbox=[float(src[keep, 0].min()), float(src[keep, 1].min()),
                      float(src[keep, 0].max()), float(src[keep, 1].max())],
                n=int(keep.sum()),
                rms_before=float(np.sqrt(np.mean(np.sum(e[keep] ** 2, axis=1)))),
                rms_after=float(np.sqrt(np.mean(res[keep] ** 2))))


def largest_valid_rect(valid, step=4):
    """Largest axis-aligned rectangle fully inside `valid` (bool HxW) -> [x, y, w, h]."""
    small = cv2.resize(valid.astype(np.uint8), None, fx=1.0 / step, fy=1.0 / step,
                       interpolation=cv2.INTER_NEAREST)
    small = cv2.erode(small, np.ones((3, 3), np.uint8)) > 0   # 1-cell safety margin
    hh, ww = small.shape
    hist = np.zeros(ww, dtype=np.int64)
    best = (0, 0, 0, 0, 0)
    for y in range(hh):
        hist = np.where(small[y], hist + 1, 0)
        stack = []
        for x in range(ww + 1):
            cur = int(hist[x]) if x < ww else 0
            start = x
            while stack and stack[-1][1] >= cur:
                start, height = stack.pop()
                area = height * (x - start)
                if area > best[0]:
                    best = (area, start, y - height + 1, x - start, height)
            stack.append((start, cur))
    _, x, y, w, h = best
    H, W = valid.shape
    x, y, w, h = x * step, y * step, w * step, h * step
    w -= w % 2
    h -= h % 2
    return [int(x), int(y), int(min(w, W - x)), int(min(h, H - y))]


def build_right_map(cfg):
    """Per-canvas-pixel source coordinates in the right image (None if no residual)."""
    if not cfg.residual or cfg.transform is None:
        return None
    w, h = cfg.half_size
    ox, oy = cfg.canvas_offset
    cw, ch = cfg.canvas_size
    r = cfg.residual
    u, v = np.meshgrid(np.arange(cw, dtype=np.float64), np.arange(ch, dtype=np.float64))
    qx, qy = u - ox, v - oy
    x0, y0, x1, y1 = r["bbox"]
    ex_in = np.clip(qx, x0, x1) / w
    ey_in = np.clip(qy, y0, y1) / h
    A = _poly_terms(ex_in, ey_in)
    ex = A @ np.array(r["cx"])
    ey = A @ np.array(r["cy"])
    # Only the overlap needs the correction; fade it out past the left image's
    # right edge so the far side of the right camera isn't sheared.
    fade = np.clip(1.0 - (qx - w) / (0.45 * w), 0.0, 1.0)
    ex *= fade
    ey *= fade
    Hinv = np.linalg.inv(np.array(cfg.transform, dtype=np.float64))
    px, py = qx + ex, qy + ey
    d = Hinv[2, 0] * px + Hinv[2, 1] * py + Hinv[2, 2]
    mx = (Hinv[0, 0] * px + Hinv[0, 1] * py + Hinv[0, 2]) / d
    my = (Hinv[1, 0] * px + Hinv[1, 1] * py + Hinv[1, 2]) / d
    return mx.astype(np.float32), my.astype(np.float32)


def warp_right(img, M_right, size, rmap=None):
    if rmap is None:
        return cv2.warpPerspective(img, M_right, size)
    return cv2.remap(img, rmap[0], rmap[1], cv2.INTER_LINEAR,
                     borderMode=cv2.BORDER_CONSTANT, borderValue=0)


# --------------------------------------------------------------------------
# Stitching core (shared by preview & process)
# --------------------------------------------------------------------------
class Stitcher:
    def __init__(self, cfg: Config):
        if cfg.transform is None or cfg.canvas_size is None:
            sys.exit("Config has no alignment yet. Run `align` or `align-manual` first.")
        self.cfg = cfg
        w, h = cfg.half_size
        self.w, self.h = w, h
        self.maps = maybe_build_maps(w, h, cfg)

        H = np.array(cfg.transform, dtype=np.float64)
        ox, oy = cfg.canvas_offset
        T = np.array([[1, 0, ox], [0, 1, oy], [0, 0, 1]], dtype=np.float64)
        self.M_right = T @ H          # undistorted-right -> canvas
        self.M_left_offset = (ox, oy)  # undistorted-left is just pasted, no warp
        self.canvas_w, self.canvas_h = cfg.canvas_size
        self.rmap = build_right_map(cfg)
        if self.rmap is not None:
            # fixed-point maps remap noticeably faster than float32 ones
            self.rmap = cv2.convertMaps(self.rmap[0], self.rmap[1], cv2.CV_16SC2)
        if cfg.crop:
            self.crop = tuple(cfg.crop)
            self.out_w, self.out_h = self.crop[2], self.crop[3]
        else:
            self.crop = None
            self.out_w, self.out_h = self.canvas_w, self.canvas_h

        self._build_blend_alpha()

    def _build_blend_alpha(self):
        w, h, cw, ch = self.w, self.h, self.canvas_w, self.canvas_h
        ox, oy = self.M_left_offset

        left_mask = np.zeros((ch, cw), dtype=np.uint8)
        left_mask[oy:oy + h, ox:ox + w] = 255

        right_valid = np.full((h, w), 255, dtype=np.uint8)
        right_mask = warp_right(right_valid, self.M_right, (cw, ch), self.rmap)

        left_b = left_mask > 0
        right_b = right_mask > 0
        overlap = left_b & right_b
        left_only = left_b & ~right_b
        right_only = right_b & ~left_b

        alpha = np.zeros((ch, cw), dtype=np.float32)
        alpha[left_only] = 1.0
        alpha[right_only] = 0.0

        bw = max(0, self.cfg.blend_width)
        seam = self.cfg.seam

        if seam is not None:
            # Hard cut at the pre-computed low-difference seam, with only a
            # narrow feather (bw px) right at the cut -- this is what keeps
            # ghosting from smearing across the whole overlap band.
            seam = np.asarray(seam, dtype=np.int32)
            xs_grid = np.arange(cw)[None, :]
            seam_col = seam[:, None]
            if bw == 0:
                row_alpha = (xs_grid < seam_col).astype(np.float32)
            else:
                half = bw / 2.0
                row_alpha = np.clip(0.5 - (xs_grid - seam_col) / bw, 0.0, 1.0)
            alpha = np.where(overlap, row_alpha, alpha)
        else:
            # Fallback (no seam stored, e.g. old config): ramp across the
            # full overlap band like before.
            for y in range(ch):
                xs = np.where(overlap[y])[0]
                if xs.size == 0:
                    continue
                x0, x1 = xs.min(), xs.max()
                if x1 == x0:
                    alpha[y, x0] = 0.5
                else:
                    ramp = 1.0 - (np.arange(x0, x1 + 1) - x0) / (x1 - x0)
                    alpha[y, x0:x1 + 1] = ramp

        self.alpha = alpha[:, :, None]  # HxWx1, broadcastable
        self.left_b = left_b
        self.right_b = right_b

    def stitch(self, frame):
        left, right = split_frame(frame)
        ul = maybe_undistort(left, self.maps)
        ur = maybe_undistort(right, self.maps)

        canvas_l = np.zeros((self.canvas_h, self.canvas_w, 3), dtype=np.uint8)
        ox, oy = self.M_left_offset
        canvas_l[oy:oy + self.h, ox:ox + self.w] = ul

        canvas_r = warp_right(ur, self.M_right, (self.canvas_w, self.canvas_h), self.rmap)

        out = (canvas_l.astype(np.float32) * self.alpha +
               canvas_r.astype(np.float32) * (1.0 - self.alpha))
        out = out.astype(np.uint8)
        if self.crop:
            x, y, cw_, ch_ = self.crop
            out = out[y:y + ch_, x:x + cw_]
        return out


def make_stitcher(cfg, even_join=True):
    return panorama.PanoramaStitcher(cfg, even_join) if cfg.panorama else Stitcher(cfg)


# --------------------------------------------------------------------------
# cmd: stitch-preview  (single frame, for sanity-checking before full process)
# --------------------------------------------------------------------------
def cmd_stitch_preview(args):
    cfg = Config(args.config)
    stitcher = make_stitcher(cfg, args.even_join)
    _check_layout([args.video], cfg, args.config)
    frame = grab_frame(args.video, args.time, correct_aspect=cfg.correct_aspect,
                        width=cfg.aspect_width, height=cfg.aspect_height, aspect_ratio=cfg.aspect_ratio,
                        rotate_halves=cfg.rotate_halves)
    _check_dims(frame.shape[1], frame.shape[0], cfg, args.video, args.config)
    out = stitcher.stitch(frame)
    cv2.imwrite(args.output, out)
    print(f"[stitch-preview] wrote {args.output}  ({out.shape[1]}x{out.shape[0]})")


# --------------------------------------------------------------------------
# cmd: process (full video)
# --------------------------------------------------------------------------
def _have_ffmpeg():
    try:
        subprocess.run(["ffmpeg", "-version"], capture_output=True, check=True)
        return True
    except Exception:
        return False


def _natural_key(path):
    import re
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", os.path.basename(path))]


def _read_state(path):
    """Read a stereorec state.json (or a session folder holding one).
    Returns (video paths in recording order, session folder, state dict)."""
    state_path = os.path.join(path, "state.json") if os.path.isdir(path) else path
    if not os.path.isfile(state_path):
        sys.exit(f"No state.json found at: {state_path}")
    try:
        with open(state_path, "r", encoding="utf-8") as f:
            st = json.load(f)
    except (OSError, ValueError) as e:
        sys.exit(f"Could not read {state_path}: {e}")
    names = st.get("video_files")
    if not names:
        sys.exit(f"{state_path} has no 'video_files' list.")
    folder = os.path.dirname(os.path.abspath(state_path))
    return [os.path.join(folder, n) for n in names], folder, st


def _expand_inputs(items, exclude=()):
    """Expand wildcards (PowerShell does not) and natural-sort each pattern's matches.
    A session folder or a state.json is expanded to its listed video_files in order."""
    import glob
    out = []
    for it in items:
        if os.path.isdir(it) or os.path.basename(it).lower() == "state.json":
            files, folder, st = _read_state(it)
            if st.get("recording_active"):
                print(f"[process] WARNING: state.json says recording is still active "
                      f"(state={st.get('state')}); the last file may be incomplete.")
            print(f"[process] session {st.get('session_id', '?')}: "
                  f"{len(files)} file(s) from {os.path.join(folder, 'state.json')}")
            out.extend(files)
        elif any(ch in it for ch in "*?["):
            hits = sorted(glob.glob(it), key=_natural_key)
            if not hits:
                sys.exit(f"No files match: {it}")
            out.extend(hits)
        else:
            out.append(it)
    if exclude:
        ex = {os.path.basename(e).lower() for e in exclude}
        skipped = [p for p in out if os.path.basename(p).lower() in ex]
        out = [p for p in out if os.path.basename(p).lower() not in ex]
        for p in skipped:
            print(f"[process] excluding {os.path.basename(p)}")
        if not out:
            sys.exit("--exclude removed every input file.")
    return out


def cmd_process(args):
    with _KeepAwake():
        _cmd_process_impl(args)


def _cmd_process_impl(args):
    inputs = _expand_inputs(args.video, args.exclude)
    for p in inputs:
        if not os.path.isfile(p):
            sys.exit(f"Input not found: {p}")
    _check_layout(inputs, Config(args.config), args.config)
    if args.output is None:
        first = args.video[0]
        if os.path.isdir(first) or os.path.basename(first).lower() == "state.json":
            _, folder, st = _read_state(first)
            args.output = os.path.join(folder, f"{st.get('session_id', 'session')}_stitched.mp4")
        else:
            args.output = "stitched.mp4"
    if len(inputs) == 1:
        args.video = inputs[0]
        return _cmd_process_single(args)

    if not _have_ffmpeg():
        sys.exit("Joining several input files needs ffmpeg on your PATH.")
    print(f"[process] joining {len(inputs)} files in this order:")
    for p in inputs:
        print(f"           {p}")
    ext = os.path.splitext(inputs[0])[1] or ".ts"
    joined = os.path.abspath(args.output) + ".joined" + ext
    sigfile = joined + ".json"
    listfile = joined + ".list.txt"
    sigs = [_file_sig(p) for p in inputs]
    reuse = False
    if os.path.exists(joined) and os.path.exists(sigfile):
        try:
            with open(sigfile, "r", encoding="utf-8") as f:
                reuse = json.load(f) == json.loads(json.dumps(sigs))
        except Exception:
            reuse = False
    if reuse:
        print("[process] reusing the joined input file from the previous run")
    else:
        with open(listfile, "w", encoding="utf-8") as f:
            for p in inputs:
                f.write("file '%s'\n" % os.path.abspath(p).replace("\\", "/").replace("'", "'\\''"))
        r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0",
                            "-i", listfile, "-c", "copy", joined])
        if r.returncode != 0 or not os.path.exists(joined):
            sys.exit("ffmpeg could not join the input files (they must share codec/resolution).")
        with open(sigfile, "w", encoding="utf-8") as f:
            json.dump(sigs, f)
    args.video = joined
    _cmd_process_single(args)
    # only reached when the render finished; on any failure the joined file is kept for a resume
    for tmp in (joined, sigfile, listfile):
        try:
            os.remove(tmp)
        except OSError:
            pass


def _cmd_process_single(args):
    cfg = Config(args.config)
    if args.blend_width is not None:
        cfg.blend_width = args.blend_width
    stitcher = make_stitcher(cfg, args.even_join)

    cap = cv2.VideoCapture(args.video)
    if not cap.isOpened():
        sys.exit(f"Could not open video: {args.video}")
    _check_frame_size(cap, cfg, args.video, args.config)
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))

    start_frame = int(args.start * fps) if args.start else 0
    end_certain = True
    if args.end:
        end_frame = int(args.end * fps)
    else:
        true_total = _count_video_packets(args.video) if _have_ffmpeg() else 0
        if true_total > 0:
            if true_total != total_frames:
                print(f"[process] file reports {total_frames} frames but holds {true_total}; "
                      f"using {true_total}")
            end_frame = true_total
        else:
            end_frame, end_certain = total_frames, False
    if start_frame:
        cap.set(cv2.CAP_PROP_POS_FRAMES, start_frame)

    out_w, out_h = stitcher.out_w, stitcher.out_h
    if args.scale != 1.0:
        out_w = int(out_w * args.scale)
        out_h = int(out_h * args.scale)
    # libx264 + yuv420p require even width/height
    out_w -= out_w % 2
    out_h -= out_h % 2

    print(f"[process] frames {start_frame}..{end_frame} of {total_frames}, "
          f"output {out_w}x{out_h} @ {fps:.2f}fps -> {args.output}")

    use_ffmpeg = _have_ffmpeg()
    if use_ffmpeg:
        encoder = _pick_encoder(args.encoder, out_w, out_h)
        crf = args.crf if args.crf is not None else DEFAULT_CRF[encoder]
        args._codec_args = _codec_args(encoder, crf, args.preset)
        workers = args.workers if args.workers > 0 else max(1, min(6, (os.cpu_count() or 2) // 2))
        if encoder == "h264_nvenc":
            workers = min(workers, 6)   # consumer GPUs limit simultaneous NVENC sessions
        print(f"[process] encoder: {encoder}, crf {crf}")
        # --encoder cpu means the processor does everything, unless --join says otherwise
        if args.join == "card" or (args.join == "auto" and args.encoder != "cpu"):
            problem = _card_problem(args, cfg)
            if problem is None:
                print("[process] joining the pictures on the graphics card")
                size = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
                try:
                    processed = _process_on_card(args, stitcher, *size, fps, out_w, out_h, start_frame, end_frame,
                                                 args._codec_args, end_certain)
                    cap.release()
                    print(f"[process] wrote {processed} frames -> {args.output}")
                    return
                except Exception as ex:
                    problem = f"{type(ex).__name__}: {ex}"
            print(f"[process] not using the graphics card to join the pictures: {problem}")
            args._no_card = f"The graphics card isn't used: {problem}."
        if workers > 1 and (end_frame - start_frame) >= 300:
            cap.release()
            processed = _process_parallel(args, fps, out_w, out_h, start_frame, end_frame,
                                          args._codec_args, workers, end_certain)
            print(f"[process] wrote {processed} frames -> {args.output}")
            return
        processed = _process_via_ffmpeg(cap, stitcher, args, fps, out_w, out_h, start_frame, end_frame)
    else:
        print("[process] ffmpeg not found on PATH, falling back to OpenCV's mp4v writer "
              "(lower quality, no audio support).")
        processed = _process_via_opencv(cap, stitcher, args, fps, out_w, out_h, start_frame, end_frame)

    cap.release()
    print(f"[process] wrote {processed} frames -> {args.output}")


def _read_frame(cap, cfg):
    ok, frame = cap.read()
    if not ok:
        return False, None
    if cfg.correct_aspect:
        h, w = frame.shape[:2]
        tw, th = resolve_target_dims(w, h, cfg.aspect_width, cfg.aspect_height, cfg.aspect_ratio)
        frame = cv2.resize(frame, (tw, th), interpolation=cv2.INTER_LINEAR)
    return True, apply_rotate_halves(frame, cfg.rotate_halves)


def _nvenc_works():
    try:
        r = subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
             "color=c=black:s=640x360:d=0.2", "-frames:v", "2", "-c:v", "h264_nvenc",
             "-f", "null", "-"], capture_output=True, timeout=60)
        return r.returncode == 0
    except Exception:
        return False


def _pick_encoder(choice, out_w, out_h):
    """Return 'libx264' or 'h264_nvenc' for --encoder auto|cpu|nvenc."""
    if choice == "cpu":
        return "libx264"
    if out_w > 4096 or out_h > 4096:
        if choice == "nvenc":
            print("[process] NVENC H.264 supports at most 4096 px per side; using the CPU encoder.")
        return "libx264"
    if _nvenc_works():
        return "h264_nvenc"
    if choice == "nvenc":
        print("[process] NVENC is not available (needs an NVIDIA GPU, a current driver and an "
              "ffmpeg build with NVENC); using the CPU encoder.")
    return "libx264"


# These look equally good. How they were chosen: processing/README.md
DEFAULT_CRF = {"h264_nvenc": 24, "libx264": 18}


def _codec_args(encoder, crf, preset):
    if encoder == "h264_nvenc":
        return ["-c:v", "h264_nvenc", "-pix_fmt", "yuv420p", "-rc", "vbr",
                "-cq", str(crf + 1), "-b:v", "0", "-preset", "p5"]
    return ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", str(crf), "-preset", preset]


def _file_sig(path):
    st = os.stat(path)
    return [os.path.abspath(path), st.st_size, int(st.st_mtime)]


class _KeepAwake:
    """Stop Windows sleeping while a long render runs (sleep stalls and breaks the decoder)."""
    def __enter__(self):
        try:
            import ctypes
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)  # CONTINUOUS|SYSTEM
        except Exception:
            pass
        return self

    def __exit__(self, *exc):
        try:
            import ctypes
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)
        except Exception:
            pass
        return False


def _count_video_packets(path):
    """True number of video frames in the file (the container's reported count can be wrong)."""
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-count_packets", "-select_streams", "v:0",
                            "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", path],
                           capture_output=True, text=True, timeout=3600)
        return int(r.stdout.strip().split()[0])
    except Exception:
        return 0


def _chunk_worker(job):
    """Stitch frames [s, e) into a video-only temp file (runs in a worker process).
    Returns (idx, part_path or None, frames_written, error or None)."""
    (idx, video, config, blend_width, s, e, fps, out_w, out_h, codec_args, part_path, cv_threads, even_join) = job
    try:
        cv2.setNumThreads(cv_threads)
        cfg = Config(config)
        if blend_width is not None:
            cfg.blend_width = blend_width
        stitcher = make_stitcher(cfg, even_join)
        cap = cv2.VideoCapture(video)
        if not cap.isOpened():
            return idx, None, 0, f"could not open {video}"
        # Seeking by frame number can be off by a frame on transport streams whose reported
        # frame count is wrong, so read forward instead (grab() decodes without converting).
        for k in range(s):
            if not cap.grab():
                cap.release()
                return idx, None, 0, f"decoder stopped after {k} of {s} frames while skipping ahead"
        cmd = ["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-vcodec", "rawvideo",
               "-pix_fmt", "bgr24", "-s", f"{out_w}x{out_h}", "-r", str(fps), "-i", "-",
               "-an"] + codec_args + [part_path]
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        done = 0
        try:
            for _ in range(e - s):
                ok, frame = _read_frame(cap, cfg)
                if not ok:
                    break
                out = stitcher.stitch(frame)
                if out.shape[1] != out_w or out.shape[0] != out_h:
                    out = cv2.resize(out, (out_w, out_h), interpolation=cv2.INTER_AREA)
                try:
                    proc.stdin.write(out.tobytes())
                except BrokenPipeError:
                    break
                done += 1
        finally:
            try:
                proc.stdin.close()
            except Exception:
                pass
            err = proc.stderr.read()
            proc.wait()
        cap.release()
        if proc.returncode != 0:
            return idx, None, 0, "ffmpeg encode failed: " + err.decode(errors="ignore")[-800:]
        if done == 0:
            return idx, None, 0, "no frames could be read"
        return idx, part_path, done, None
    except Exception as ex:  # keep one bad chunk from killing the whole run
        return idx, None, 0, f"{type(ex).__name__}: {ex}"


def _open_work_dir(args, manifest):
    """The folder for the finished parts. Parts made with other settings are deleted."""
    work_dir = os.path.abspath(args.output) + ".chunks"
    import shutil
    mpath = os.path.join(work_dir, "manifest.json")
    if os.path.isdir(work_dir):
        try:
            with open(mpath, "r", encoding="utf-8") as f:
                same = json.load(f) == json.loads(json.dumps(manifest))
        except Exception:
            same = False
        if not same:
            print("[process] settings changed since the last run; discarding old partial chunks")
            shutil.rmtree(work_dir, ignore_errors=True)
    os.makedirs(work_dir, exist_ok=True)
    with open(mpath, "w", encoding="utf-8") as f:
        json.dump(manifest, f)
    return work_dir


def _join_chunks(args, work_dir, files):
    """Put the finished parts together, with the sound if asked, and delete them."""
    import shutil
    listfile = os.path.join(work_dir, "list.txt")
    with open(listfile, "w", encoding="utf-8") as f:
        for p in files:
            p = p.replace("\\", "/").replace("'", "'\\''")
            f.write(f"file '{p}'\n")
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", listfile]
    audio_present = args.keep_audio and _source_has_audio(args.video)
    if audio_present:
        if args.start:
            cmd += ["-ss", str(args.start)]
        cmd += ["-i", args.video]
        if args.end:
            cmd += ["-t", str(args.end - (args.start or 0))]
    elif args.keep_audio:
        print("[process] --keep-audio requested but source has no audio stream, skipping.")
    cmd += ["-map", "0:v:0", "-c:v", "copy"]
    if audio_present:
        cmd += ["-map", "1:a:0", "-c:a", "aac", "-shortest"]
    cmd += [args.output]
    r = subprocess.run(cmd, capture_output=True)
    if r.returncode != 0:
        print(r.stderr.decode(errors="ignore")[-2000:])
        sys.exit(f"[process] ffmpeg could not join the chunks (they are kept in {work_dir}).")
    shutil.rmtree(work_dir, ignore_errors=True)


def _card_problem(args, cfg):
    """Why the graphics card can't join the pictures of this video, or None if it can."""
    if args.scale != 1.0:
        return "--scale needs the processor"
    try:
        import torch
    except Exception as ex:
        return f"PyTorch can't be used ({type(ex).__name__})"
    if not torch.cuda.is_available() or torch.version.cuda is None:
        return "PyTorch finds no NVIDIA card"
    info = _color_info(args.video)
    if info.get("pix_fmt") != "yuv420p" or info.get("color_range") == "pc":
        return f"the video's color format isn't supported ({info.get('pix_fmt')}, {info.get('color_range')})"
    return None


def _color_info(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream=pix_fmt,color_range,color_space", "-of", "json", path],
                       capture_output=True, text=True)
    try:
        return json.loads(r.stdout)["streams"][0]
    except (ValueError, LookupError):
        return {}


def _yuv_to_rgb(kr, kb):
    """Matrix from (Y - 16, U - 128, V - 128) to RGB from 0 to 1."""
    y, c, kg = 1 / 219, 1 / 224, 1 - kr - kb
    return np.array([[y, 0, 2 * (1 - kr) * c],
                     [y, -2 * kb * (1 - kb) / kg * c, -2 * kr * (1 - kr) / kg * c],
                     [y, 2 * (1 - kb) * c, 0]])


class _CardStitcher:
    """Does what _read_frame() and Stitcher.stitch() do, on the graphics card and for several frames
    at once. All the steps (widen, turn, lens correction, warp, crop) are combined into one table that
    says for each pixel of the result where it is in the recording. Works on the video's own YUV
    planes, so nothing has to be converted to RGB and back."""

    def __init__(self, stitcher, frame_w, frame_h, out_w, out_h, bt709):
        import torch
        self.torch, self.w, self.h, self.out_w, self.out_h = torch, frame_w, frame_h, out_w, out_h
        cfg = stitcher.cfg
        cx, cy = stitcher.crop[:2] if stitcher.crop else (0, 0)
        view = np.s_[cy:cy + out_h, cx:cx + out_w]
        ox, oy = stitcher.M_left_offset
        u, v = np.meshgrid(np.arange(cx, cx + out_w, dtype=np.float32), np.arange(cy, cy + out_h, dtype=np.float32))
        right = build_right_map(cfg)
        if right is None:
            m = np.linalg.inv(stitcher.M_right)
            d = m[2, 0] * u + m[2, 1] * v + m[2, 2]
            right = ((m[0, 0] * u + m[0, 1] * v + m[0, 2]) / d, (m[1, 0] * u + m[1, 1] * v + m[1, 2]) / d)
        else:
            right = right[0][view], right[1][view]
        lens = stitcher.maps and cv2.convertMaps(stitcher.maps[0], stitcher.maps[1], cv2.CV_32FC1)
        a, a_ok = self._source(cfg, u - ox, v - oy, lens, 0)
        b, b_ok = self._source(cfg, *right, lens, 1)
        alpha = stitcher.alpha[view][:, :, 0]
        if ((alpha == 0) | (alpha == 1)).all():  # a hard cut: every pixel comes from one side
            one = alpha == 1
            self.layers = [self._layer(np.where(one, a[0], b[0]), np.where(one, a[1], b[1]), np.where(one, a_ok, b_ok))]
        else:
            self.layers = [self._layer(*a, alpha * a_ok), self._layer(*b, (1 - alpha) * b_ok)]
        # OpenCV reads video marked BT.709 as such, but the result is saved as BT.601. The same is done
        # here, so that colors are the same whichever way a game was stitched.
        self.colors = None
        if bt709:
            m = np.linalg.inv(_yuv_to_rgb(0.299, 0.114)) @ _yuv_to_rgb(0.2126, 0.0722)
            self.colors = [[float(x) for x in row] for row in m]

    def _source(self, cfg, x, y, lens, side):
        """Where these pixels of one corrected half are in the recorded frame, and which exist at all."""
        hw, hh = cfg.half_size
        x, y = np.asarray(x, np.float32), np.asarray(y, np.float32)
        ok = (x > -0.5) & (x < hw - 0.5) & (y > -0.5) & (y < hh - 0.5)
        if lens:
            x, y = (cv2.remap(m, x, y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE) for m in lens)
            ok &= (x > -0.5) & (x < hw - 0.5) & (y > -0.5) & (y < hh - 0.5)
        x, y = np.clip(x, 0, hw - 1), np.clip(y, 0, hh - 1)
        if cfg.rotate_halves == 180:
            x, y = hw - 1 - x, hh - 1 - y
        x = (x + side * hw + 0.5) * self.w / (2 * hw) - 0.5
        y = (y + 0.5) * self.h / hh - 0.5
        return (x, y), ok

    def _layer(self, x, y, weight):
        """(places in the brightness plane, places in the color planes, weights for both)"""
        def places(x, y, w, h):
            g = np.stack([(x + 0.5) * 2 / w - 1, (y + 0.5) * 2 / h - 1], -1).astype(np.float32)
            return self.torch.from_numpy(g).cuda()[None]
        weight = self.torch.from_numpy(np.ascontiguousarray(weight, np.float32)).cuda()
        full = places((x + 0.5) / 2 - 0.5, (y + 0.5) / 2 - 0.5, self.w // 2, self.h // 2)
        return places(x, y, self.w, self.h), full, weight

    ahead = 0  # how many batches to start before the first one is finished
    waited = 0.0  # seconds that finish() waited for the processor

    def start(self, frames):
        return frames

    def finish(self, started):
        return self.stitch(started)

    def stitch(self, frames):
        """NV12 frames (n, bytes) -> NV12 frames (n, bytes)"""
        torch, w, h, n = self.torch, self.w, self.h, len(frames)
        with torch.inference_mode():
            raw = torch.from_numpy(frames).cuda()
            y = raw[:, :w * h].view(n, 1, h, w).float() - 16
            c = raw[:, w * h:].view(n, h // 2, w // 2, 2).permute(0, 3, 1, 2).float() - 128
            out_y = out_c = 0
            for at_y, at_c, weight in self.layers:
                out_y = out_y + self._sample(y, at_y) * weight
                # color at every pixel: the brightness needs it for the color conversion
                out_c = out_c + self._sample(c, at_c) * weight
            if self.colors:
                (yy, yu, yv), (_, uu, uv), (_, vu, vv) = self.colors
                cu, cv = out_c[:, :1], out_c[:, 1:]
                out_y = yy * out_y + yu * cu + yv * cv
                out_c = torch.cat([uu * cu + uv * cv, vu * cu + vv * cv], 1)
            out_c = torch.nn.functional.avg_pool2d(out_c, 2)
            out_y = (out_y + 16).round().clamp(16, 235).byte().reshape(n, -1)
            out_c = (out_c + 128).round().clamp(16, 240).byte().permute(0, 2, 3, 1).reshape(n, -1)
            return torch.cat([out_y, out_c], 1).cpu().numpy()

    def _sample(self, planes, places):
        return self.torch.nn.functional.grid_sample(planes, places.expand(len(planes), -1, -1, -1), mode="bilinear",
                                                    padding_mode="border", align_corners=False)


class _CardPanorama(_CardStitcher):
    """Does what PanoramaStitcher does, on the graphics card. Only how far things are apart at the join is
    worked out on the processor, for several frames at once, while the card goes on with the frames before."""

    def __init__(self, stitcher, frame_w, frame_h, out_w, out_h, bt709):
        import torch
        from concurrent.futures import ThreadPoolExecutor
        self.torch, self.w, self.h, self.out_w, self.out_h = torch, frame_w, frame_h, out_w, out_h
        self.join = j = stitcher.join
        view = np.s_[:out_h, :out_w]
        table = stitcher.table[view]
        self.layers = [self._layer(table[..., 0], table[..., 1], stitcher.seen[view])]
        # The colors as in _CardStitcher, and the brightness of each column: (Y, U, V) times a matrix per column
        back = np.linalg.inv(_yuv_to_rgb(0.299, 0.114))
        read = _yuv_to_rgb(0.2126, 0.0722) if bt709 else _yuv_to_rgb(0.299, 0.114)

        def matrices(gain):  # gain: (columns, 3) in the order B, G, R
            return self._to_card(np.einsum("ij,cj,jk->cik", back, gain[:, ::-1], read))
        self.columns = matrices(stitcher.gain[:out_w])
        if j:
            self.band = slice(j.first, j.first + j.columns)
            self.tables = [self._to_card(t[:out_h]).permute(2, 0, 1)[None] for t in stitcher.eyes]
            self.small = [self._grid(self._to_card(t[j.small_places]), frame_w, frame_h) for t in stitcher.eyes]
            self.weights = [self._to_card(w[:out_h]) for w in stitcher.weights]
            self.gains = [matrices(g) for g in stitcher.gains]
            self.parts = [self._to_card(p[:out_h]) for p in (-j.share, 1 - j.share)]
            self.places = self._to_card(np.stack([stitcher.bx, stitcher.by], -1)[:out_h])
            self.full_h = len(j.share)
            self.ahead = 2
            self.pool = ThreadPoolExecutor(max(1, (os.cpu_count() or 2) // 2))

    def _to_card(self, array):
        return self.torch.from_numpy(np.ascontiguousarray(array, np.float32)).cuda()

    def _grid(self, places, w, h):
        """Pixels (..., h, w, 2) -> what grid_sample wants"""
        out = (places + 0.5) * 2 / self.torch.tensor([w, h], device="cuda") - 1
        return out if out.dim() == 4 else out[None]

    def _colored(self, y, c, matrix):
        yuv = self.torch.cat([y, c], 1)
        return self.torch.einsum("cij,njhc->nihc", matrix, yuv)

    def start(self, frames):
        """Brings the frames to the card, and lets the processor begin with the join. For finish()."""
        torch, w, h, n = self.torch, self.w, self.h, len(frames)
        with torch.inference_mode():
            raw = torch.from_numpy(frames).cuda()
            y = raw[:, :w * h].view(n, 1, h, w).float() - 16
            c = raw[:, w * h:].view(n, h // 2, w // 2, 2).permute(0, 3, 1, 2).float() - 128
            searches = []
            if self.join:
                small = [(self._sample(y, g) * 255 / 219).round().clamp(0, 255).byte()[:, 0].cpu().numpy() for g in self.small]
                searches = [self.pool.submit(self.join.shifts, a, b) for a, b in zip(*small)]
        return y, c, searches

    def finish(self, started):
        """What start() returned -> NV12 frames (n, bytes)"""
        y, c, searches = started
        torch, w, h, n, j = self.torch, self.w, self.h, len(y), self.join
        began = time.perf_counter()
        shifts = [search.result() for search in searches]
        self.waited = time.perf_counter() - began
        with torch.inference_mode():
            at_y, at_c, seen = self.layers[0]
            out = self._colored(self._sample(y, at_y), self._sample(c, at_c), self.columns) * seen
            if j:
                shifts = np.stack(shifts)
                shifts = torch.from_numpy(shifts).cuda().permute(0, 3, 1, 2)
                shifts = torch.nn.functional.interpolate(shifts, (self.full_h, j.columns), mode="bilinear", align_corners=False)
                shifts = shifts[:, :, :self.out_h].permute(0, 2, 3, 1) * j.SMALL
                band = 0
                for table, part, weight, gain in zip(self.tables, self.parts, self.weights, self.gains):
                    grid = self._grid(self.places + part[..., None] * shifts, j.columns, table.shape[2])
                    at = self._sample_each(table.expand(n, -1, -1, -1), grid).permute(0, 2, 3, 1)
                    # the color planes are half as large, with the same corners
                    band = band + self._colored(self._sample_each(y, self._grid(at, w, h)),
                                                self._sample_each(c, self._grid((at + 0.5) / 2 - 0.5, w // 2, h // 2)), gain) * weight
                out[..., self.band] = band
            out_y, out_c = out[:, :1], torch.nn.functional.avg_pool2d(out[:, 1:], 2)
            out_y = (out_y + 16).round().clamp(16, 235).byte().reshape(n, -1)
            out_c = (out_c + 128).round().clamp(16, 240).byte().permute(0, 2, 3, 1).reshape(n, -1)
            return torch.cat([out_y, out_c], 1).cpu().numpy()

    def stitch(self, frames):
        """NV12 frames (n, bytes) -> NV12 frames (n, bytes)"""
        return self.finish(self.start(frames))

    def _sample_each(self, planes, grids):
        return self.torch.nn.functional.grid_sample(planes, grids, mode="bilinear", padding_mode="border", align_corners=False)


def _process_on_card(args, stitcher, frame_w, frame_h, fps, out_w, out_h, start_frame, end_frame, codec_args,
                     end_certain=True):
    """Reads, joins and saves with the graphics card, in one pass through the video. Finished parts
    are kept on disk as in _process_parallel(), so running the same command again continues."""
    import collections
    import queue
    import tempfile
    import threading
    part_len, batch = 1800, 6
    total = end_frame - start_frame
    parts = [(s, min(s + part_len, end_frame)) for s in range(start_frame, end_frame, part_len)]
    work_dir = _open_work_dir(args, dict(
        video=_file_sig(args.video), config=_file_sig(args.config), start=start_frame, end=end_frame,
        chunk_len=part_len, codec=codec_args, size=[out_w, out_h], blend=args.blend_width, join="card", even_join=args.even_join))

    def path(i):
        return os.path.join(work_dir, f"chunk_{i:05d}.mp4")

    counts = []
    while len(counts) < len(parts) and os.path.exists(path(len(counts)) + ".done"):
        with open(path(len(counts)) + ".done") as f:
            counts.append(int(f.read()))
    if counts:
        print(f"[process] resuming: {len(counts)} of {len(parts)} chunks are already finished")
    if len(counts) < len(parts):
        kind = _CardPanorama if stitcher.cfg.panorama else _CardStitcher
        card = kind(stitcher, frame_w, frame_h, out_w, out_h,
                             _color_info(args.video).get("color_space") == "bt709")
        size = frame_w * frame_h * 3 // 2
        pool = getattr(card, "pool", None)
        speed = Speed(args.notes, pool._max_workers if pool else 0)
        speed.begin(f"Stitching {total} frames on the graphics card, output {out_w}x{out_h}, from frame {sum(counts)}"
                    + ("" if pool else ", without evening out the join"))
        first = parts[len(counts)][0]
        log = tempfile.TemporaryFile()  # not a pipe: nobody reads it until the end
        # Counts frames from the beginning, because seeking in these recordings can be off by some.
        # passthrough: every frame once, whatever its time says, like OpenCV.
        reader = subprocess.Popen(
            ["ffmpeg", "-nostdin", "-loglevel", "error", "-hwaccel", "cuda", "-i", args.video, "-map", "0:v:0",
             "-vf", f"trim=start_frame={first}:end_frame={end_frame}", "-fps_mode", "passthrough",
             "-f", "rawvideo", "-pix_fmt", "nv12", "-"], stdout=subprocess.PIPE, stderr=log, bufsize=0)
        waiting, ready, stop, failed = queue.Queue(3), queue.Queue(3), threading.Event(), []

        def put(q, item):
            while not stop.is_set():
                try:
                    return q.put(item, timeout=0.5)
                except queue.Full:
                    pass

        def get(q):
            while not stop.is_set():
                try:
                    return q.get(timeout=0.5)
                except queue.Empty:
                    pass

        def read():
            try:
                for i in range(len(counts), len(parts)):
                    left = parts[i][1] - parts[i][0]
                    while left:
                        want = min(batch, left)
                        buf, got = bytearray(want * size), 0
                        began = time.perf_counter()
                        while got < len(buf):
                            n = reader.stdout.readinto(memoryview(buf)[got:])
                            if not n:
                                break
                            got += n
                        speed.add("read", time.perf_counter() - began)
                        frames = got // size
                        if frames:
                            put(waiting, (i, np.frombuffer(buf, np.uint8, frames * size).reshape(frames, size)))
                        if frames < want or stop.is_set():
                            return
                        left -= want
            except Exception as ex:
                failed.append(ex)
                stop.set()
            finally:
                put(waiting, None)

        t0, already = time.time(), sum(counts)
        savers = []

        def save():
            current, saver, n = None, None, 0

            def finish():
                saver.stdin.close()
                if saver.wait():
                    raise RuntimeError("ffmpeg could not save the video")
                os.replace(path(current) + ".part.mp4", path(current))
                with open(path(current) + ".done", "w") as f:
                    f.write(str(n))
                counts.append(n)
                speed.part(n, sum(counts) - already == n)
                done = sum(counts)
                rate = (done - already) / max(0.001, time.time() - t0)
                print(f"[process] {done}/{total} frames done ({len(counts)}/{len(parts)} chunks), {rate:.1f} fps, "
                      f"about {(total - done) / rate / 3600:.2f} h left", flush=True)

            try:
                while (item := get(ready)) is not None:
                    i, frames = item
                    if i != current:
                        if saver:
                            finish()
                        current, n = i, 0
                        saver = subprocess.Popen(
                            ["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "nv12",
                             "-s", f"{out_w}x{out_h}", "-r", str(fps), "-i", "-", "-an"] + codec_args
                            + [path(i) + ".part.mp4"], stdin=subprocess.PIPE, stderr=log)
                        savers.append(saver)
                    began = time.perf_counter()
                    saver.stdin.write(frames)
                    speed.add("save", time.perf_counter() - began)
                    n += len(frames)
                if saver and not stop.is_set():
                    finish()
            except Exception as ex:
                failed.append(ex)
                stop.set()

        threads = [threading.Thread(target=t, daemon=True) for t in (read, save)]
        for t in threads:
            t.start()
        cv_threads = cv2.getNumThreads()
        cv2.setNumThreads(1)  # the frames are spread over threads already: more per frame is slower
        try:
            def timed(what, act, *values):
                began = time.perf_counter()
                result = act(*values)
                speed.add(what, time.perf_counter() - began)
                return result

            started, more = collections.deque(), True  # the processor is busy with these, the oldest first
            while more or started:
                while more and len(started) <= card.ahead:
                    item = timed("wait_read", get, waiting)
                    if item is None:
                        more = False
                    else:
                        started.append((item[0], timed("card", card.start, item[1])))
                if started:
                    i, frames = started.popleft()
                    out = timed("card", card.finish, frames)
                    speed.add("wait_shifts", card.waited)
                    speed.add("card", -card.waited)
                    timed("wait_save", put, ready, (i, out))
            put(ready, None)
            threads[1].join()
            if not failed:
                speed.end(sum(counts) - already)
        finally:
            stop.set()
            speed.done.set()
            cv2.setNumThreads(cv_threads)
            for p in [reader, *savers]:
                if p.poll() is None:
                    p.kill()
            for t in threads:
                t.join(10)
        if failed:
            log.seek(0)
            print(log.read()[-1500:].decode(errors="ignore"))
            raise failed[0]
    done = sum(counts)
    if done < total and (not done or (end_certain and total - done > 300)):
        raise RuntimeError(f"only {done} of {total} frames were read")
    _join_chunks(args, work_dir, [path(i) for i in range(len(counts))])
    return done


def _process_parallel(args, fps, out_w, out_h, start_frame, end_frame, codec_args, workers,
                      end_certain=True):
    """Resumable parallel render: finished chunks are kept on disk, so after a crash, a sleep
    or Ctrl+C, running the same command again continues where it stopped."""
    import multiprocessing as mp
    import time
    total = end_frame - start_frame
    chunk_len = max(150, -(-total // (workers * 4)))
    bounds = []
    s = start_frame
    while s < end_frame:
        bounds.append((s, min(s + chunk_len, end_frame)))
        s += chunk_len
    n_chunks = len(bounds)

    work_dir = _open_work_dir(args, dict(video=_file_sig(args.video), config=_file_sig(args.config), start=start_frame,
                    end=end_frame, chunk_len=chunk_len, scale=args.scale, codec=codec_args,
                    size=[out_w, out_h], blend=args.blend_width, even_join=args.even_join))

    def final_path(i):
        return os.path.join(work_dir, f"chunk_{i:05d}.mp4")

    accepted = {}
    for i in range(n_chunks):
        fp, dp = final_path(i), final_path(i) + ".done"
        if os.path.exists(fp) and os.path.exists(dp):
            try:
                accepted[i] = int(open(dp).read().strip())
            except Exception:
                pass
    if accepted:
        print(f"[process] resuming: {len(accepted)} of {n_chunks} chunks are already finished")

    def expected(i):
        return bounds[i][1] - bounds[i][0]

    def acceptable(i, n):
        if n == expected(i):
            return True
        # the very end of the file may hold fewer frames than the container claimed
        if i == n_chunks - 1 and n > 0 and (not end_certain or expected(i) - n <= 300):
            return True
        if not end_certain and i >= n_chunks - 2 and n >= 0:
            return True
        return False

    cv_threads = max(1, (os.cpu_count() or 2) // workers)
    t0 = time.time()
    frames_this_run = 0
    last_error = {}
    speed = Speed(args.notes)
    speed.begin(f"Stitching {total} frames with the processor, output {out_w}x{out_h}. {getattr(args, '_no_card', '')}".rstrip())
    for attempt in range(3):
        todo = [i for i in range(n_chunks) if i not in accepted]
        if not todo:
            break
        if attempt:
            print(f"[process] retrying {len(todo)} chunk(s) that did not finish (attempt {attempt + 1})")
        jobs = [(i, args.video, args.config, args.blend_width, bounds[i][0], bounds[i][1], fps,
                 out_w, out_h, codec_args, final_path(i) + ".part.mp4", cv_threads, args.even_join) for i in todo]
        print(f"[process] {workers} workers, {len(jobs)} chunks to do "
              f"(chunks of up to {chunk_len} frames)")
        with mp.get_context("spawn").Pool(min(workers, len(jobs))) as pool:
            for idx, part, n, err in pool.imap_unordered(_chunk_worker, jobs):
                if part and acceptable(idx, n):
                    os.replace(part, final_path(idx))
                    with open(final_path(idx) + ".done", "w") as f:
                        f.write(str(n))
                    accepted[idx] = n
                    frames_this_run += n
                    el = time.time() - t0
                    rate = frames_this_run / el if el > 0 else 0
                    remaining = sum(expected(i) for i in range(n_chunks) if i not in accepted)
                    eta = remaining / rate if rate > 0 else 0
                    print(f"[process] {sum(accepted.values())}/{total} frames done "
                          f"({len(accepted)}/{n_chunks} chunks), {rate:.1f} fps, "
                          f"about {eta / 3600:.1f} h left")
                else:
                    last_error[idx] = err or f"only {n} of {expected(idx)} frames were read"
                    if part and os.path.exists(part):
                        os.remove(part)
    speed.end(frames_this_run, "Without the graphics card, the processor joins the pictures, which takes much longer.")
    missing = [i for i in range(n_chunks) if i not in accepted]
    if missing:
        for i in missing[:5]:
            print(f"[process] chunk {i} failed: {last_error.get(i, 'unknown error')}")
        sys.exit(f"[process] {len(missing)} chunk(s) could not be finished. Finished chunks are kept "
                 f"in {work_dir}; run the same command again to resume.")

    _join_chunks(args, work_dir, [final_path(i) for i in range(n_chunks) if accepted.get(i, 0)])
    return sum(accepted.values())


def _process_via_opencv(cap, stitcher, args, fps, out_w, out_h, start_frame, end_frame):
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(args.output, fourcc, fps, (out_w, out_h))
    if not writer.isOpened():
        sys.exit("Could not open output video writer.")
    n, processed = start_frame, 0
    while n < end_frame:
        ok, frame = _read_frame(cap, stitcher.cfg)
        if not ok:
            break
        out = stitcher.stitch(frame)
        if out.shape[1] != out_w or out.shape[0] != out_h:
            out = cv2.resize(out, (out_w, out_h), interpolation=cv2.INTER_AREA)
        writer.write(out)
        n += 1
        processed += 1
        if processed % 60 == 0:
            print(f"[process] {processed} frames done (video position {n}/{end_frame})")
    writer.release()
    return processed


def _process_via_ffmpeg(cap, stitcher, args, fps, out_w, out_h, start_frame, end_frame):
    cmd = [
        # Only errors: stderr is read at the very end, so more would fill the pipe and hang both sides.
        "ffmpeg", "-y", "-loglevel", "error",
        "-f", "rawvideo", "-vcodec", "rawvideo",
        "-pix_fmt", "bgr24", "-s", f"{out_w}x{out_h}", "-r", str(fps),
        "-i", "-",
    ]
    audio_present = args.keep_audio and _source_has_audio(args.video)
    if audio_present:
        if args.start:
            cmd += ["-ss", str(args.start)]
        cmd += ["-i", args.video]
        if args.end:
            cmd += ["-t", str(args.end - (args.start or 0))]
    elif args.keep_audio:
        print("[process] --keep-audio requested but source has no audio stream, skipping.")

    codec = getattr(args, "_codec_args", None) or _codec_args("libx264", 18, "medium")
    cmd += ["-map", "0:v:0"] + codec
    if audio_present:
        cmd += ["-map", "1:a:0", "-c:a", "aac"]
    cmd += [args.output]

    print("[process] ffmpeg:", " ".join(cmd))
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)

    n, processed = start_frame, 0
    try:
        while n < end_frame:
            ok, frame = _read_frame(cap, stitcher.cfg)
            if not ok:
                break
            out = stitcher.stitch(frame)
            if out.shape[1] != out_w or out.shape[0] != out_h:
                out = cv2.resize(out, (out_w, out_h), interpolation=cv2.INTER_AREA)
            try:
                proc.stdin.write(out.tobytes())
            except BrokenPipeError:
                break
            n += 1
            processed += 1
            if processed % 60 == 0:
                print(f"[process] {processed} frames done (video position {n}/{end_frame})")
    finally:
        proc.stdin.close()
        err = proc.stderr.read()
        proc.wait()
        if proc.returncode != 0:
            print(err.decode(errors="ignore")[-3000:])
            sys.exit("[process] ffmpeg encode failed, see output above.")
    return processed


def _source_has_audio(video_path):
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
         "stream=codec_type", "-of", "csv=p=0", video_path],
        capture_output=True, text=True,
    )
    return bool(r.stdout.strip())


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
# Job queue: add more videos while a render is running
# --------------------------------------------------------------------------
_QUEUE_STATES = ("pending", "running", "done", "failed")


def _queue_dir(args):
    d = getattr(args, "queue_dir", None) or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "stitch_queue")
    for st in _QUEUE_STATES + ("logs",):
        os.makedirs(os.path.join(d, st), exist_ok=True)
    return d


def _queue_jobs(qd, state):
    out = []
    folder = os.path.join(qd, state)
    for name in sorted(os.listdir(folder)):
        if name.endswith(".json"):
            try:
                with open(os.path.join(folder, name), "r", encoding="utf-8") as f:
                    out.append((name, json.load(f)))
            except Exception:
                pass
    return out


def _pid_alive(pid):
    if pid <= 0:
        return False
    if os.name == "nt":
        r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                           capture_output=True, text=True)
        return str(pid) in r.stdout
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _job_label(job):
    a = job["argv"]
    inputs = []
    for tok in a:
        if tok.startswith("-"):
            break
        inputs.append(tok)
    return ", ".join(os.path.basename(x.rstrip("\\/")) or x for x in inputs) or "(no input)"


def cmd_queue_add(args):
    """Validate a `process` command line and store it as a queued job."""
    argv = list(args.job_args)
    if argv and argv[0] == "process":
        argv = argv[1:]
    if not argv:
        sys.exit("Nothing to queue. Example:\n  python stereo_stitch.py queue-add "
                 "\"D:\\...\\20260822_101500\" -c my_mount.json --keep-audio")
    parser = build_parser()
    try:
        parsed = parser.parse_args(["process"] + argv)
    except SystemExit:
        sys.exit("The job's options were not accepted (see the message above); nothing queued.")
    # fail now, not hours later, on a missing input or config
    inputs = _expand_inputs(parsed.video, parsed.exclude)
    for p in inputs:
        if not os.path.isfile(p):
            sys.exit(f"Input not found: {p}")
    cfg_path = os.path.abspath(parsed.config)
    if not os.path.isfile(cfg_path):
        sys.exit(f"Config not found: {parsed.config}")
    _check_layout(inputs, Config(cfg_path), parsed.config)
    qd = _queue_dir(args)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    existing = sum(len(os.listdir(os.path.join(qd, st))) for st in _QUEUE_STATES)
    name = f"{stamp}_{existing:04d}.json"
    job = dict(argv=argv, cwd=os.getcwd(), added=time.strftime("%Y-%m-%d %H:%M:%S"),
               files=[os.path.abspath(p) for p in inputs])
    with open(os.path.join(qd, "pending", name), "w", encoding="utf-8") as f:
        json.dump(job, f, indent=2)
    n = len(_queue_jobs(qd, "pending"))
    print(f"[queue] added: {_job_label(job)}  ({n} waiting)")
    print(f"[queue] queue folder: {qd}")
    if not _queue_runner_alive(qd):
        print("[queue] no runner is active. Start one with:  python stereo_stitch.py queue-run")


def _queue_runner_alive(qd):
    try:
        with open(os.path.join(qd, "runner.lock"), "r") as f:
            return _pid_alive(int(f.read().strip()))
    except Exception:
        return False


def cmd_queue_list(args):
    qd = _queue_dir(args)
    for state in ("running", "pending", "failed", "done"):
        jobs = _queue_jobs(qd, state)
        if state == "done" and not args.all:
            print(f"done: {len(jobs)} (use --all to list)")
            continue
        print(f"{state}: {len(jobs)}")
        for name, job in jobs:
            print(f"   {name}  {_job_label(job)}   [{' '.join(job['argv'][-6:])}]")
    print("runner:", "active" if _queue_runner_alive(qd) else "not running")


def cmd_queue_remove(args):
    qd = _queue_dir(args)
    hits = [(n, j) for n, j in _queue_jobs(qd, "pending") if args.job in n]
    if len(hits) != 1:
        sys.exit(f"{len(hits)} pending jobs match '{args.job}'. Use `queue-list` and give a unique part of the name.")
    os.remove(os.path.join(qd, "pending", hits[0][0]))
    print(f"[queue] removed {hits[0][0]}")


def _wait_until_finished(args):
    if args.wait_for_pid:
        print(f"[queue] waiting for process {args.wait_for_pid} to finish ...")
        while _pid_alive(args.wait_for_pid):
            time.sleep(10)
    if args.wait_for_file:
        path = args.wait_for_file
        print(f"[queue] waiting for {path} to appear and stop growing ...")
        last = -1
        while True:
            if os.path.exists(path):
                size = os.path.getsize(path)
                if size == last and size > 0:
                    break
                last = size
            time.sleep(15)


def cmd_queue_run(args):
    """Run queued jobs one after another. Jobs added while it runs are picked up."""
    qd = _queue_dir(args)
    lock = os.path.join(qd, "runner.lock")
    if _queue_runner_alive(qd):
        sys.exit("Another queue-run is already active for this queue. "
                 "Add jobs with `queue-add`; it will pick them up.")
    with open(lock, "w") as f:
        f.write(str(os.getpid()))
    try:
        _wait_until_finished(args)
        with _KeepAwake():
            while True:
                pending = _queue_jobs(qd, "pending")
                if not pending:
                    if args.keep_waiting:
                        time.sleep(15)
                        continue
                    print("[queue] queue is empty; finished.")
                    return
                name, job = pending[0]
                src = os.path.join(qd, "pending", name)
                run = os.path.join(qd, "running", name)
                try:
                    os.replace(src, run)
                except OSError:
                    continue
                logp = os.path.join(qd, "logs", name.replace(".json", ".log"))
                waiting = len(pending) - 1
                print(f"\n[queue] === starting {_job_label(job)}  ({waiting} more waiting) ===")
                cmd = [sys.executable, "-u", os.path.abspath(__file__), "process"] + job["argv"]
                t0 = time.time()
                rc = -1
                try:
                    with open(logp, "w", encoding="utf-8", errors="replace") as lf:
                        proc = subprocess.Popen(cmd, cwd=job.get("cwd") or None,
                                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                                text=True, errors="replace")
                        for line in proc.stdout:
                            sys.stdout.write(line)
                            sys.stdout.flush()
                            lf.write(line)
                        rc = proc.wait()
                except KeyboardInterrupt:
                    print("\n[queue] stopped. The job stays in 'running'; move it back to 'pending' "
                          "to resume it (partial work is kept).")
                    try:
                        proc.terminate()
                    except Exception:
                        pass
                    os.replace(run, src)
                    return
                final = "done" if rc == 0 else "failed"
                job["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
                job["minutes"] = round((time.time() - t0) / 60, 1)
                job["exit_code"] = rc
                with open(run, "w", encoding="utf-8") as f:
                    json.dump(job, f, indent=2)
                os.replace(run, os.path.join(qd, final, name))
                print(f"[queue] {final}: {_job_label(job)} in {job['minutes']} min"
                      + ("" if rc == 0 else f"  (log: {logp})"))
    finally:
        try:
            os.remove(lock)
        except OSError:
            pass


# --------------------------------------------------------------------------
# cmd: lens-test  (look for a mild lens-distortion correction)
# --------------------------------------------------------------------------
def _draw_grid(img, n=8, color=(255, 255, 0)):
    out = img.copy()
    h, w = out.shape[:2]
    for i in range(1, n):
        x = int(round(w * i / n))
        y = int(round(h * i / n))
        cv2.line(out, (x, 0), (x, h - 1), color, 1, cv2.LINE_AA)
        cv2.line(out, (0, y), (w - 1, y), color, 1, cv2.LINE_AA)
    return out


def cmd_lens_test(args):
    """Contact sheet of one half-frame under several k1 values, with a straight-line grid on top.
    Pick the tile where lines that should be straight (field lines, goal frames, walls) follow the grid."""
    frame = grab_frame(args.video, args.time, **_aspect_kwargs(args))
    left, right = split_frame(frame)
    half = left if args.half == "left" else right
    h, w = half.shape[:2]
    if args.k1:
        values = [float(v) for v in args.k1.split(",")]
    else:
        values = [-0.12, -0.08, -0.04, 0.0, 0.04, 0.08]
    tile_w = args.tile_width
    tiles = []
    for k1 in values:
        if k1 == 0.0:
            img = half.copy()
        else:
            img = undistort(half, build_lens_maps(w, h, dict(k1=k1, k2=args.k2, zoom=args.zoom)))
        tile = cv2.resize(img, (tile_w, int(round(h * tile_w / w))), interpolation=cv2.INTER_AREA)
        if args.grid > 1:
            tile = _draw_grid(tile, args.grid)
        label = f"k1={k1:+.3f}" + ("  (no correction)" if k1 == 0.0 else "")
        cv2.rectangle(tile, (0, 0), (tile_w, 26), (0, 0, 0), -1)
        cv2.putText(tile, label, (8, 19), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 255), 2, cv2.LINE_AA)
        tiles.append(tile)
    cols = min(args.cols, len(tiles))
    rows = []
    for i in range(0, len(tiles), cols):
        row = tiles[i:i + cols]
        while len(row) < cols:
            row.append(np.zeros_like(tiles[0]))
        rows.append(np.hstack(row))
    cv2.imwrite(args.output, np.vstack(rows))
    print(f"[lens-test] {len(values)} candidates on the {args.half} half -> {args.output}")
    print("[lens-test] Look for the tile where long straight lines follow the grid lines, "
          "especially near the left and right edges. Then run lens-test again with a finer "
          "--k1 list around it, e.g. --k1 -0.05,-0.04,-0.03")


def build_parser():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    p_ca = sub.add_parser("correct-aspect",
                           help="fix aspect-ratio-distorted (e.g. anamorphic/squeezed) source video")
    p_ca.add_argument("input", nargs="?", default="2028x1520x8bit.h264",
                       help="path to input video")
    p_ca.add_argument("-o", "--output", default="corrected_video.h264",
                       help="path to output video")
    p_ca.add_argument("--width", type=int, default=None,
                       help="target width in px (default: derived from --aspect-ratio, or 2x input width)")
    p_ca.add_argument("--height", type=int, default=None,
                       help="target height in px (default: input height, or derived from --aspect-ratio)")
    p_ca.add_argument("--aspect-ratio", type=str, default=None, metavar="W:H",
                       help='target aspect ratio, e.g. "32:9"')
    p_ca.add_argument("--fourcc", type=str, default=None,
                       help="FOURCC codec override; auto-picked from output extension if omitted")
    p_ca.set_defaults(func=cmd_correct_aspect)

    def _add_aspect_flags(sp):
        sp.add_argument("--correct-aspect", action="store_true",
                         help="apply aspect-ratio correction to each frame before anything else "
                              "(in-memory, no intermediate file -- see the correct-aspect command "
                              "for what this does)")
        sp.add_argument("--rotate-halves", type=int, choices=[0, 180], default=0,
                         help="180 = rotate each half 180 degrees in place (use if the cameras are mounted "
                              "upside down: the picture is inverted and the overlap shows up on the outer "
                              "edges instead of the middle)")
        sp.add_argument("--width", type=int, default=None, help="target width for --correct-aspect")
        sp.add_argument("--height", type=int, default=None, help="target height for --correct-aspect")
        sp.add_argument("--aspect-ratio", type=str, default=None, metavar="W:H",
                         help='target aspect ratio for --correct-aspect, e.g. "32:9"')

    p_up = sub.add_parser("undistort-preview", help="preview fisheye correction on one frame")
    p_up.add_argument("video")
    p_up.add_argument("--time", type=float, default=5.0)
    p_up.add_argument("-o", "--output", default="undistort_preview.png")
    p_up.add_argument("--fx-scale", type=float, default=None)
    p_up.add_argument("--k1", type=float, default=None)
    p_up.add_argument("--k2", type=float, default=None)
    p_up.add_argument("--k3", type=float, default=None)
    p_up.add_argument("--k4", type=float, default=None)
    p_up.add_argument("--zoom", type=float, default=None)
    _add_aspect_flags(p_up)
    p_up.set_defaults(func=cmd_undistort_preview)

    p_al = sub.add_parser("align", help="automatic alignment between the two undistorted halves")
    p_al.add_argument("video")
    p_al.add_argument("--time", type=float, default=5.0)
    p_al.add_argument("--auto", action="store_true",
                       help="with --model panorama: try several moments instead of --time, and take what most agree on")
    p_al.add_argument("-c", "--config", default="config.json")
    p_al.add_argument("--lens-k1", type=float, default=None,
                       help="mild radial lens correction (use instead of fisheye); negative = undo barrel "
                            "distortion. Find a candidate value with lens-test.")
    p_al.add_argument("--lens-k2", type=float, default=None, help="second radial term (rarely needed)")
    p_al.add_argument("--lens-zoom", type=float, default=1.0,
                       help="<1 shows more of the corrected image (black corners), default 1.0")
    p_al.add_argument("--overlap-frac", type=float, default=0.45,
                       help="fraction of half-width assumed to be the overlap zone")
    p_al.add_argument("--ratio", type=float, default=0.85, help="Lowe's ratio test threshold")
    p_al.add_argument("--ransac-thresh", type=float, default=6.0)
    p_al.add_argument("--min-inliers", type=int, default=15)
    p_al.add_argument("--no-crop", action="store_true",
                       help="keep the full irregular canvas instead of cropping to a rectangle")
    p_al.add_argument("--residual", action=argparse.BooleanOptionalAction, default=True,
                       help="add a smooth quadratic correction on top of the alignment (default on)")
    p_al.add_argument("--model", choices=["similarity", "homography", "panorama"], default="similarity",
                       help="alignment model; homography handles perspective/tilted mounts better")
    p_al.add_argument("--blend-width", type=int, default=None,
                       help="feather width in px around the seam (0 = hard cut, no blending)")
    p_al.add_argument("--no-fisheye", action="store_true",
                       help="skip fisheye correction entirely, stitch the raw distorted halves")
    _add_aspect_flags(p_al)
    p_al.set_defaults(func=cmd_align)

    p_sh = sub.add_parser("shape", help="choose the outline of the picture, for a calibration made with --model panorama")
    p_sh.add_argument("shape", choices=["natural", "rectangle"],
                       help="natural: least distortion, black outline. rectangle: no black, the sides are enlarged to fill it")
    p_sh.add_argument("-c", "--config", default="config.json")
    p_sh.set_defaults(func=cmd_shape)

    p_am = sub.add_parser("align-manual", help="interactive point-click alignment (needs a display)")
    p_am.add_argument("video")
    p_am.add_argument("--time", type=float, default=5.0)
    p_am.add_argument("-c", "--config", default="config.json")
    p_am.add_argument("--blend-width", type=int, default=None,
                       help="feather width in px around the seam (0 = hard cut, no blending)")
    p_am.add_argument("--no-fisheye", action="store_true",
                       help="skip fisheye correction entirely, stitch the raw distorted halves")
    _add_aspect_flags(p_am)
    p_am.set_defaults(func=cmd_align_manual)

    p_bw = sub.add_parser("set-blend-width", help="tweak the seam feather width without redoing alignment")
    p_bw.add_argument("-c", "--config", default="config.json")
    p_bw.add_argument("width", type=int, help="feather width in px (0 = hard cut, no blending)")
    p_bw.set_defaults(func=cmd_set_blend_width)

    p_tr = sub.add_parser("set-trim", help="trim pixels off the left/right edge of the saved crop (no realignment)")
    p_tr.add_argument("-c", "--config", default="config.json")
    p_tr.add_argument("--left", type=int, default=0, help="pixels to remove from the left edge")
    p_tr.add_argument("--right", type=int, default=0, help="pixels to remove from the right edge")
    p_tr.set_defaults(func=cmd_set_trim)

    p_sp = sub.add_parser("stitch-preview", help="stitch a single frame using saved config")
    p_sp.add_argument("video")
    p_sp.add_argument("--time", type=float, default=5.0)
    p_sp.add_argument("-c", "--config", default="config.json")
    p_sp.add_argument("-o", "--output", default="stitch_preview.png")
    p_sp.add_argument("--even-join", action=argparse.BooleanOptionalAction, default=True,
                      help="only for calibrations made with --model panorama: shift near things so that they don't jump "
                           "where the two pictures meet")
    p_sp.set_defaults(func=cmd_stitch_preview)

    p_pr = sub.add_parser("process", help="stitch the whole video")
    p_pr.add_argument("video", nargs="+",
                       help="input videos (joined in the order given), wildcards like video_*.ts, "
                            "or a stereorec session folder / state.json whose video_files list "
                            "is used in recording order")
    p_pr.add_argument("-c", "--config", default="config.json")
    p_pr.add_argument("-o", "--output", default=None,
                       help="output file (default: stitched.mp4, or <session_id>_stitched.mp4 "
                            "inside the session folder when a folder/state.json is given)")
    p_pr.add_argument("--exclude", action="append", default=[], metavar="FILE",
                       help="skip a file by name, e.g. --exclude video.ts (repeatable)")
    p_pr.add_argument("--start", type=float, default=None, help="start time (s)")
    p_pr.add_argument("--end", type=float, default=None, help="end time (s)")
    p_pr.add_argument("--scale", type=float, default=1.0, help="output scale factor")
    p_pr.add_argument("--workers", type=int, default=0,
                       help="parallel worker processes (default: auto = half the CPU threads, max 6); "
                            "1 = single process")
    p_pr.add_argument("--encoder", choices=["auto", "cpu", "nvenc"], default="auto",
                       help="video encoder: nvenc = NVIDIA GPU, cpu = libx264, auto = nvenc if it works")
    p_pr.add_argument("--join", choices=["auto", "cpu", "card"], default="auto",
                       help="what joins the two pictures: card = NVIDIA GPU (needs PyTorch, much faster), "
                            "cpu = processor, auto = card if it works and --encoder isn't cpu")
    p_pr.add_argument("--crf", type=int, default=None,
                       help="quality, lower = better (default: 24 with nvenc, 18 with the CPU encoder)")
    p_pr.add_argument("--preset", default="medium",
                       help="libx264 speed preset, e.g. veryfast, fast, medium (default medium)")
    p_pr.add_argument("--notes", default=None, metavar="FILE",
                       help="also add the notes about the speed, and what limits it, to this text file")
    p_pr.add_argument("--keep-audio", action="store_true", help="mux original audio (needs ffmpeg)")
    p_pr.add_argument("--blend-width", type=int, default=None,
                       help="override the config's seam feather width for this run")
    p_pr.add_argument("--even-join", action=argparse.BooleanOptionalAction, default=True,
                      help="only for calibrations made with --model panorama: shift near things so that they don't jump "
                           "where the two pictures meet")
    p_pr.set_defaults(func=cmd_process)

    p_lt = sub.add_parser("lens-test", help="contact sheet of mild lens corrections with a straight-line grid")
    p_lt.add_argument("video")
    p_lt.add_argument("--time", type=float, default=12.0)
    p_lt.add_argument("--half", choices=["left", "right"], default="left")
    p_lt.add_argument("--k1", default=None, metavar="A,B,C",
                      help="comma list of k1 values to try (default -0.12,-0.08,-0.04,0,0.04,0.08)")
    p_lt.add_argument("--k2", type=float, default=0.0)
    p_lt.add_argument("--zoom", type=float, default=1.0)
    p_lt.add_argument("--grid", type=int, default=8, help="grid divisions drawn over each tile (0 = none)")
    p_lt.add_argument("--cols", type=int, default=3)
    p_lt.add_argument("--tile-width", type=int, default=640)
    p_lt.add_argument("-o", "--output", default="lens_test.png")
    _add_aspect_flags(p_lt)
    p_lt.set_defaults(func=cmd_lens_test)

    def _qd(sp):
        sp.add_argument("--queue-dir", default=None,
                        help="queue folder (default: stitch_queue next to this script)")

    p_qa = sub.add_parser("queue-add", help="add a `process` job to the queue (works while a render runs)",
                          description="Everything after queue-add is a normal `process` command line, "
                                      "e.g.: queue-add \"D:\\...\\session\" -c config.json --keep-audio")
    _qd(p_qa)
    p_qa.add_argument("job_args", nargs=argparse.REMAINDER, help="the arguments you would give `process`")
    p_qa.set_defaults(func=cmd_queue_add)

    p_qr = sub.add_parser("queue-run", help="run queued jobs one after another; new jobs are picked up")
    _qd(p_qr)
    p_qr.add_argument("--keep-waiting", action="store_true",
                      help="stay running when the queue is empty and wait for new jobs")
    p_qr.add_argument("--wait-for-file", default=None, metavar="OUTPUT",
                      help="first wait until this file (the output of a render already running) "
                           "has appeared and stopped growing")
    p_qr.add_argument("--wait-for-pid", type=int, default=None, metavar="PID",
                      help="first wait until this process ID has exited")
    p_qr.set_defaults(func=cmd_queue_run)

    p_ql = sub.add_parser("queue-list", help="show waiting, running and finished jobs")
    _qd(p_ql)
    p_ql.add_argument("--all", action="store_true", help="also list finished jobs")
    p_ql.set_defaults(func=cmd_queue_list)

    p_qx = sub.add_parser("queue-remove", help="remove a waiting job")
    _qd(p_qx)
    p_qx.add_argument("job", help="part of the job's file name (see queue-list)")
    p_qx.set_defaults(func=cmd_queue_remove)

    return p


def _join_negative_values(argv):
    """argparse mistakes `--k1 -0.12,-0.08` for two options; turn `--opt -0.12,...` into `--opt=-0.12,...`."""
    import re
    out, i = [], 0
    while i < len(argv):
        tok = argv[i]
        if (tok.startswith("--") and "=" not in tok and i + 1 < len(argv)
                and re.match(r"^-\.?\d", argv[i + 1])):
            out.append(tok + "=" + argv[i + 1])
            i += 2
        else:
            out.append(tok)
            i += 1
    return out


def main():
    args = build_parser().parse_args(_join_negative_values(sys.argv[1:]))
    args.func(args)


if __name__ == "__main__":
    main()
