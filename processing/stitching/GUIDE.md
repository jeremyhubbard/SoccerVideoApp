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

This reads three pictures, one second apart, and saves how the two eyes fit together in a config file. You can skip it if you already have a config for this mount. Use the file name you give with `-c` in step 4.

```
python stereo_stitch.py align "D:\TestFolder\STEREOREC\<session>\video.ts" --time 12 -c my_mount.json --rotate-halves 180 --model panorama
```

The app calibrates every game like this, with `--auto` instead of `--time 12`: it tries nine moments all through the video and takes what most of them agree on.

What the options mean:

- `--time 12` is the moment in the video used for matching. Pick one with much detail in the middle and no players there. Posts or walls should be visible: they show what's upright.
- `--rotate-halves 180` is for cameras mounted upside down, and needed for this model.
- `--model panorama` corrects the lens: both pictures are laid on an upright cylinder, so posts and people stand upright and keep their width up to the edges. Long level lines stay slightly curved. How it works: [panorama.py](panorama.py).

The result has a black outline, because the lenses see less height to the sides. To fill a whole rectangle instead, with more distortion at the sides, run this before step 4 (`natural` goes back):

```
python stereo_stitch.py shape rectangle -c my_mount.json
```

What to look for in the output: most of the "spots seen by both eyes" should fit (more than 9 of 10 in the recordings tried), and there should be a line that starts with `level:`. A warning about upright edges means that it had to guess what's level: try a different `--time`.

Recalibrate whenever the rig is moved or the cameras are adjusted.

### Old and new recordings need different calibrations

StereoRec was updated in December 2026 to record both eyes completely. Older recordings have the outer edge of the right eye cut off. Both are 1920x1080, but the two eyes meet in a different place, so a calibration only works for the layout it was made on. The command above works for both. `align` saves the layout in the config; `process`, `stitch-preview` and `queue-add` check it, and stop right away if the calibration doesn't fit the recording.

The calibrations without lens correction (`config_video3_homography.json` and `config_lens12.json`) were removed on 2026-12-31. They're still in the Git history. The other models of `align` still work, but the app doesn't use them.

## 4. Render the video

Test a short slice first:

```
python stereo_stitch.py process "D:\TestFolder\STEREOREC\<session>\video.ts" -c my_mount.json -o test_slice.mp4 --start 0 --end 10
```

Then the full video:

```
python stereo_stitch.py process "D:\TestFolder\STEREOREC\<session>\video.ts" -c my_mount.json -o "D:\TestFolder\STEREOREC\<session>\video_stitched.mp4" --keep-audio
```

Notes:

- The full-size output is large (about 3200 pixels wide). Add `--scale 0.5` for a half-size render that is smaller. It turns joining on the video card off.
- With an NVIDIA card and PyTorch (`uv sync` in the `processing` folder), a full game takes less time than the game itself. Without them, rendering runs well below real time, so expect a long run.
- People near the camera are at slightly different places for the two eyes. `process` evens that out for every picture, so that they don't jump at the join. Things right behind somebody very close can bend a little. `--no-even-join` turns it off, which is faster.
- Lines with `[speed]` say how busy the computer is, and what holds the stitching up. `--notes FILE` also adds them to a text file.
- `--crf` sets the quality. How the default was chosen, and what the other options do: [processing/README.md](../README.md).
- Drop `--keep-audio` if the source has no audio.

## 5. Other useful commands

- Single-frame preview of a stitch: `python stereo_stitch.py stitch-preview <video> --time 5 -c my_mount.json -o preview.png`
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
