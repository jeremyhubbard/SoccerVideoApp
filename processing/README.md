# Processing

The scripts that do the work for the Soccer Video app. The app starts them; they also run on their own.

| | |
|---|---|
| `stitching/` | joins the camera's two pictures into one wide video. How to use it: [GUIDE.md](stitching/GUIDE.md) |
| `metrics/` | finds the players in the stitched video and measures them |

Install both with `uv sync` in this folder.

## What does the stitching: video card or processor

With an NVIDIA card, the card reads the video, joins the pictures and saves the result. Otherwise the processor does it,
with the same picture. The script chooses by itself and says which it uses.

| Option of `process` | Default | |
|---|---|---|
| `--encoder auto/cpu/nvenc` | `auto` | what saves the video. `cpu` also joins the pictures on the processor, unless `--join card` is given |
| `--join auto/cpu/card` | `auto` | what joins the pictures |
| `--crf` | 24 if the card saves the video, 18 if the processor does | quality: lower is better, and larger |
| `--preset` | `medium` | only for the processor |

* Saving with the card needs a driver that fits the ffmpeg version. ffmpeg 9.1 needs NVIDIA driver 610 or newer.
* The card can't save H.264 wider than 4096 pixels. With a wider result it joins the pictures and the
  processor saves the video. Calibrations made with `--model panorama` stay below that.
* `--scale` turns joining on the card off.

### Speed

Ryzen 7 9800X3D and GeForce RTX 5070, output 3976x1072, December 2026:

| | Frames per second | Measured on |
|---|---|---|
| Processor only | 17 | 30 seconds |
| Processor joins, card saves | 20 | 30 seconds |
| **Card does everything** | **154** | a whole game: 62.8 minutes of video in 12 min 50 s |

With a calibration made with `--model panorama` (output about 3200x1450), stitching does about 118 frames per second with
the join evened out, measured on one minute of a game on 2026-12-31. The processor finds what's near the camera while the
card joins the frames before; when they took turns it was 60.

For comparing computers, start at the beginning of the video (`--start 0`). The script reads through everything before
the starting point, and that counts in the time.

## Why crf 24: the quality test of 2026-12-26

The same crf number doesn't mean the same quality on the card and the processor. At crf 18 the card made files twice as
large as the processor's. This test looked for the setting that matches the videos the processor made before.

**How:** 30 seconds of the BU16 game of 2026-12-12, from 17:00 in the stitched video, with the ball in play. It was
stitched once without any loss, and every version was made from that copy and compared with it.

* **Size** is calculated for that whole game (62.8 minutes).
* **VMAF** is a measure of visible quality, up to 100. "Worst" is the level that 95% of the measured frames are above.
* **Far players** is how many of the smallest third of the people that `detect.py` finds in the lossless copy it also
  finds in this version.

| Version | GB per game | Mbit/s | VMAF | Worst | Far players |
|---|---|---|---|---|---|
| Card, H.264, crf 18 (default before) | 11.7 | 24.8 | 97.2 | 96.9 | 97.7% |
| Card, H.264, crf 21 | 7.8 | 16.6 | 96.7 | 96.3 | 98.0% |
| **Card, H.264, crf 24 (default now)** | **4.5** | **9.5** | **95.7** | **95.2** | **97.4%** |
| Card, H.264, crf 27 | 2.4 | 5.0 | 94.3 | 93.7 | 96.7% |
| Card, HEVC, crf 18 | 9.4 | 20.0 | 96.7 | 96.1 | 97.8% |
| Card, HEVC, crf 21 | 6.4 | 13.7 | 96.2 | 95.8 | 97.9% |
| Card, HEVC, crf 24 | 3.6 | 7.5 | 95.2 | 94.7 | 97.1% |
| Card, HEVC, crf 27 | 1.9 | 4.0 | 94.0 | 93.3 | 97.2% |
| Processor, H.264, crf 18 | 5.9 | 12.5 | 95.8 | 95.2 | 97.3% |

Card presets and extras, all H.264 at crf 18:

| Version | GB per game | VMAF | Far players |
|---|---|---|---|
| p4 | 11.6 | 97.1 | 98.1% |
| **p5 (used)** | **11.7** | **97.2** | **97.7%** |
| p6 | 11.9 | 97.2 | 98.2% |
| p7 | 11.9 | 97.2 | 97.8% |
| p5 with adaptive quality and two passes | 13.2 | 96.9 | 97.4% |

**Result**

* **crf 24** on the card is as good as crf 18 on the processor, and about a quarter smaller.
* **HEVC** is about 20% smaller at the same crf, and slightly less good. Not used, because H.264 plays in more programs.
* **The preset** makes almost no difference, so it stays at p5.
* People that were found with a confidence above 0.4 in the lossless copy were found in at least 99.7% of cases in
  every version. Differences below 1% in "Far players" are too small to mean anything.

**Limits:** one indoor game with one calibration. An earlier test, 30 seconds of the same game while the players mostly
stood around, led to the same choice. Only finding the players was tested, not the distances and speeds measured from it.
Grass outdoors, rain or low light may need a lower crf.

**To repeat it:** stitch the same 30 seconds with different values of `--crf`, and compare them side by side at full size.

```
python stitching/stereo_stitch.py process VIDEO -c CALIBRATION --start 990 --end 1020 --crf 21 -o crf21.mp4
```

`crf` is passed to the card as `-cq`, one higher. HEVC and the other presets have no option: they were made with ffmpeg
directly (`hevc_nvenc`, `-preset p4` to `p7`, and `-spatial-aq 1 -temporal-aq 1 -multipass fullres`).
