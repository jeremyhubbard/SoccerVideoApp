# Stereo Stitch: Setup and Run Guide (Windows)

How to set up Python with uv and run `stereo_stitch.py` on a video from the dual-camera rig. Run every command in PowerShell.

## 1. One-time setup

### Install uv and Python

```
winget install astral-sh.uv
uv python install 3.12
```

Close PowerShell and open a new window afterwards so the PATH change takes effect.

### Install ffmpeg (needed by `process`)

```
winget install Gyan.FFmpeg
```

Open a new PowerShell window, then check it with `ffmpeg -version`.

### Create the project environment

Go to the folder that holds `stereo_stitch.py`:

```
cd C:\path\to\your\stitch\folder
uv venv --python 3.12
.venv\Scripts\activate
uv pip install opencv-python numpy
python stereo_stitch.py --help
```

If PowerShell refuses to run the activate script, run this once and try again:

```
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

## 2. Every new session

Open PowerShell, go to the stitch folder and activate the environment:

```
cd C:\path\to\your\stitch\folder
.venv\Scripts\activate
```

You should see `(.venv)` at the start of the prompt. Without it, the script won't find OpenCV.

## 3. Calibrate (once per camera mount, and once for the new recording layout)

This reads one frame from the video and saves the alignment to a config file. You can skip it if you already have a config for this mount. Use the file name you give with `-c` in step 4.

```
python stereo_stitch.py align "D:\TestFolder\STEREOREC\<session>\video.ts" --time 12 -c config_1920.json --correct-aspect --width 4056 --no-fisheye --rotate-halves 180 --blend-width 0 --model homography --ransac-thresh 3
```

### Old and new recordings need different calibrations

StereoRec was updated in December 2026 to record both eyes completely. Older recordings have the outer edge of the right eye cut off. Both are 1920x1080, but the two eyes meet in a different place, so a calibration only works for the layout it was made on.

| Recording | Calibration |
|---|---|
| Made before the update | `config_video3_homography.json` or `config_lens12.json` |
| Made after the update | A new one, made with the command above |

- Keep the old config files for old recordings. Don't calibrate a new recording into one of them.
- `align` saves the layout in the config. `process`, `stitch-preview` and `queue-add` check it, and stop right away if the calibration doesn't fit the recording.
- To calibrate an old recording again, leave out `--width 4056`.

What the options mean:

- `--time 12` is the moment in the video used for matching. Pick a frame with players away from the seam.
- `--correct-aspect` stretches each frame back to the right aspect ratio before stitching.
- `--width 4056` is the stretched width for new recordings. It gives players the same shape as in videos made from old recordings.
- `--no-fisheye` skips the lens-dewarp step.
- `--rotate-halves 180` is for cameras mounted upside down. Leave it out for upright cameras.
- `--blend-width 0` makes a hard cut at the seam instead of feathering.
- `--model homography` and `--ransac-thresh 3` give the best fit for the elevated, tilted mount. A smooth lens-distortion correction is added automatically, and the output is cropped to a rectangle.
- `--no-crop` keeps the full irregular canvas instead.

What to look for in the output: `RANSAC inliers` should be well above 50 (183 and 196 in earlier calibrations), and a `rectangular crop` line should appear. If the inliers are low, try a different `--time`.

Recalibrate whenever the rig is moved or the cameras are adjusted.

## 4. Render the video

Test a short slice first:

```
python stereo_stitch.py process "D:\TestFolder\STEREOREC\<session>\video.ts" -c config_1920.json -o test_slice.mp4 --start 0 --end 10
```

Then the full video:

```
python stereo_stitch.py process "D:\TestFolder\STEREOREC\<session>\video.ts" -c config_1920.json -o "D:\TestFolder\STEREOREC\<session>\video_stitched.mp4" --keep-audio
```

Notes:

- The full-size output is large (3500 to 4000 pixels wide). Add `--scale 0.5` for a half-size render that is smaller. It turns joining on the video card off.
- With an NVIDIA card and PyTorch (`uv sync` in the `processing` folder), a full game takes less time than the game itself. Without them, rendering runs well below real time, so expect a long run.
- `--crf` sets the quality. How the default was chosen, and what the other options do: [processing/README.md](../README.md).
- Drop `--keep-audio` if the source has no audio.

## 5. Other useful commands

- Single-frame preview of a stitch: `python stereo_stitch.py stitch-preview <video> --time 5 -c config_1920.json -o preview.png`
- List all commands: `python stereo_stitch.py --help`
- Run the script without activating the environment: `uv run python stereo_stitch.py ...`

## 6. Managing Python versions with uv

```
uv python list                 # versions available and installed
uv python install 3.13         # add another version
uv venv --python 3.13          # new environment using that version
```

Each project folder keeps its own `.venv`, so packages never conflict between projects.

## 7. Troubleshooting

- **`python` not found:** activate the environment (`.venv\Scripts\activate`) or use `uv run python ...`.
- **`No module named cv2`:** the environment is not active, or run `uv pip install opencv-python numpy` inside it.
- **`ffmpeg` is not recognized:** open a new PowerShell window after installing, or reinstall with `winget install Gyan.FFmpeg`.
- **"The calibration doesn't fit this recording":** the config was made for the other recording layout. See the table in step 3.
- **"can't tell the layout":** the video is too dark or partly unreadable. It still runs; check a short slice first.
- **Frame-size error from `process`:** the config was calibrated on a different video. Rerun the `align` step on the video you are processing.
- **`uv` not found right after install:** open a new PowerShell window.
