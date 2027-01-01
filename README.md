# Soccer Video

Starts and stops the StereoRec camera, copies its games, stitches the two pictures into one wide video, and measures
the players. Everything stays on this computer: nothing is uploaded.

## Start it

Double-click `Soccer Video.bat` (Windows), or run `.venv/bin/python -m soccervideo` (Mac, Linux).

## Install

Get the project together with the camera's software, which is a submodule:

```
git clone --recurse-submodules https://github.com/jeremyhubbard/SoccerVideoApp.git
```

If the folder `stereorec` is empty, run `git submodule update --init`.

Needs [uv](https://docs.astral.sh/uv/) and [ffmpeg](https://ffmpeg.org/). In this folder:

```
uv sync
cd processing
uv sync
```

The second one is large (PyTorch). Without it the app still copies videos.

The player metrics also need two model files that aren't in Git. Download them and save them in
`processing/metrics` under these names:

| Save as | Download | SHA-256 |
|---|---|---|
| `yolo11s.pt` | [Ultralytics](https://github.com/ultralytics/assets/releases/download/v8.3.0/yolo11s.pt) | `85a76fe86dd8afe384648546b56a7a78580c7cb7b404fc595f97969322d502d5` |
| `reid_model/osnet_ain_x1_0_msmt17.pth` | [Torchreid](https://huggingface.co/kaiyangzhou/osnet/resolve/main/osnet_ain_x1_0_msmt17_256x128_amsgrad_ep50_lr0.0015_coslr_b64_fb10_softmax_labsmth_flip_jitter.pth) (has a longer name there) | `8a07e8da38946f7cee37f4561617bf8b6d2fe8f3a4027852893ea092e46d919f` |

To check a download on Windows, run `Get-FileHash` and the file's name in PowerShell. It has to show the same SHA-256;
capital letters don't matter.

## Connect the camera

1. Connect the camera to your router with the network cable, switch it on and wait a minute.
2. Click **Camera...**. The first time, click **Find camera**, enter the user name you
   log in to the Raspberry Pi with, then click **Set up connection (once)...** and type its password.
   After that no password is needed.

## Record

While the camera is connected to a network, it records only when you click **Start recording** in the
**Camera...** window. **Stop recording** waits until the video is saved. Closing the app doesn't stop
a recording.

**Without a network the camera records by itself,** as at the field. That also happens a minute after
the cable is unplugged, so switch the camera off first. Plugging the cable back in stops it.

## Test

The **Tests** tab shows whether everything works. Every result is kept, with a picture, so you can
compare versions and enclosures.

* **Ready for the game?** With the camera connected, before you leave: checks the drives and their free
  space, the microphone, power, temperature and software, and makes a 10-second test recording to
  check both lenses, the frame rate and the sound. That recording isn't kept.
* **Field rehearsal:** like at a game, in about 6 minutes. The app switches the camera off, and then
  says what to do: unplug the network cable, switch the camera on, let it record, plug the cable back
  in. It then copies what the camera recorded by itself and checks it. The recording also stays on the
  camera, until you delete it in the **Camera...** window.
* **Endurance test:** a normal recording on the camera's drives, as long as a game. Meanwhile the app
  asks every 15 seconds how it's going, and shows graphs of the temperatures, the frame rate, and how
  many seconds of video are waiting for the drive. Leave the app open and the cable connected. **Stop**
  ends the recording and still gives a report. The recording stays on the camera: copy it to check it.
* **Drive test**, for the camera's USB drives. Two parts:
  * **Measure the speed** writes test data to each drive and deletes it again. It shows how fast each one
    is and how long it pauses. About 2 minutes. The recordings aren't touched.
  * **Pull out a drive...** shows whether the camera goes on by itself with the other drive. It makes a
    recording, and says when to pull out the main drive and when to plug it back in. Then it copies both
    parts to `Tests`, checks them, and measures how much video is missing in between. About 6 minutes.
    Up to 50 seconds missing is normal: the camera's system holds the newest video back before it's really
    on the drive, so that part is gone when the drive is pulled out.
    Copy the recordings you want to keep first: pulling out a drive while it's in use can damage what's on
    it, though that's rare.
* **Check a recording** reads a whole recording on this computer, and looks for gaps, damaged
  pictures, missing sound, and a covered, dark or frozen lens. For gaps in the picture and in the sound it
  says how many there are, how long they are in all, and where they are, also in the stitched video: its times
  are different, because stitching leaves out the pauses. About 5 minutes for a whole game.
  **Full report** shows everything that was measured, with every single skip. It's saved with the result, also
  for the other tests that make a video. Results from before 2026-12-28 don't have one.
* **Record to this computer:** the video comes straight here while it's recorded. Nothing is stored on
  the camera's USB drives, and it doesn't need one. **Stop** ends it. If the connection drops, the
  recording stops and what arrived is kept. These recordings are marked "Test" in the list of games.

Everything is in the folder `Tests` inside the storage folder. The pictures show whoever was in view.

## Look after the camera

Also in the **Camera...** window:

* **Check camera:** whether it's recording, its software version, temperature, and free space.
* **Update now:** installs the newest version from GitHub right away. Otherwise the camera looks for
  one every 5 minutes. It says so if there's nothing newer.
* **More, LED colors...:** choose a color for every state, for errors and for when it's hot or too hot. The camera's LEDs show
  each color while you choose it, because it looks different there than on a screen. **Save on the camera**
  changes them for good, without a restart; **Undo changes** goes back to how they were when you opened the window.
  The camera keeps the previous settings as `config.json.old`. Doesn't work while it's recording.
* **More:** the live view's passwords, saving the camera's logs as a file, a terminal on the camera,
  restart, and switch off.

Update, restart and switch off don't work while it's recording. The app can only send the commands
it has buttons for: its key for the camera allows nothing else.

**Open a terminal on the camera (SSH)...** opens a separate window where you log in with the Raspberry
Pi's own password, and can do anything on it. Don't change files on the drives there while it's
recording.

## Copy recordings

1. In the **Camera...** window click **Copy recordings...**, select the games and click **Copy selected**.
2. Once the app says everything is copied and checked, switch the camera off, then unplug the cable.

Copying stops a recording that's still running. It changes nothing on the camera's drives. If copying is interrupted, start it again: it goes on from there.

## Delete games from the camera

In the same list, select the games and click **Delete from the camera...**. The app asks first, and
only games that are completely on this computer can be deleted. The camera then compares its videos
with the copies, and deletes a game only if they're exactly the same. After **Stop** or a broken
connection, the game it was busy with is still on the camera.

After that, the copies on this computer are the only ones. Keep a backup of games that matter.

**Find camera** searches only this computer's own network. The camera has to be on the same router.

The camera needs a StereoRec version with `tools/copy_videos.py`.

## Play and rename

Select a game and click **Play**, or double-click it. The stitched video plays if there is one; the
list next to the slider has the recording itself. Space pauses, the arrow keys jump 10 seconds.
**Turn 180°** is for recordings of a camera that hangs upside down. **Normal proportions** undoes the
squeezing that fits both lenses into one picture. Neither changes anything in the file, and the app
remembers both.

**Rename...** gives a game a name, such as the opponent's. It's shown in the app, next to the date. The
files and folders keep their names, because the measuring scripts remember where they are.

## Right-click on a game

Right-click on a game for a menu: play, stitch, check the recording, rename, open its folder, or delete. Select several games first to stitch or delete them together.

If stitching was stopped, the status says how far it got. **Start** (or **Stitch again...** if there's an older stitched
video) goes on from there.

**Stitch again...** is for games that are stitched already, for example before the lens correction. The old
video is replaced once the new one is complete, so don't have it open then. Field marks, measurements and ball
positions aren't changed, and don't fit the new video: mark the field again.

**Calibrate by hand...** is only needed if stitching says that it couldn't calibrate the game, or if posts lean in the
stitched video. Choose a moment, look at the preview, then stitch.

**Delete the stitched video...** keeps the recording and the measurements. **Delete the game...** removes its whole
folder from this computer, but nothing from the camera. Both ask first, and move the files to the recycle bin.
Videos that are too large for the recycle bin may be deleted for good.

## Process a game

While the app is working, Windows doesn't put the computer to sleep by itself. The screen may still turn off. Closing the lid or
choosing Sleep still works.

Your options are kept in `options.json`, one file per user account: `%APPDATA%\SoccerVideoApp` on Windows. The app makes it on the
first run, and saves your choices there when it closes. **Open the options file** on the **Advanced options** tab shows
it. What you change in the file counts from the next start. To give somebody the same options, copy it to their folder.
Where the games are and how to reach the camera is in `settings.json` next to it.

Select one or more games, tick what you want, and click **Start**. Steps that are done aren't
repeated, and after **Stop** it goes on where it left off.

* **Stitching** first calibrates each game by itself: it works out from nine moments of the recording how the two
  pictures fit together, and what's upright. It also straightens what the wide-angle lenses bend: posts and people stand
  upright up to the edges.
  People are kept from jumping where the two pictures meet (**Clean up the seam**, on the **Advanced options** tab, is
  on unless you turn it off). With it, stitching takes about
  a quarter as long as the game (NVIDIA RTX 5070). 
  **Remove Edge Distortion (Odd Video Outline)**, on the same tab, keeps people and lines in their natural shape up to the sides, which gives the
  video black, curved edges. Without it, the video is a full rectangle: the sides are enlarged to fill it, so long lines
  bend more, and people at the sides look larger. They stand upright either way, and measuring is just as exact.
  The choice counts for the games you stitch next. Changing it, or **Clean up the seam**, for a game that was stopped partway
  starts its stitching over. After stitching, the recording is checked, like with **Check a recording**. The result is on
  the **Tests** tab. Whatever it finds, the stitched video stays and measuring goes on.

  **Is the computer not fully busy?** Right-click on the game and choose **Stitching speed**. It opens
  `stitching_notes.txt` from the game's folder: how busy the processor, the graphics card, memory and disks were, how long each part of
  the work took, and what the rest was waiting for. The same notes appear in the details during stitching (lines with
  `[speed]`), about every 1800 frames.
* **Measuring** needs a stitched video, and two things from you:
  1. **Mark the field...** Click 4 to 6 line corners in a picture of the empty field. The app shows which
     ones, measures the field (about 2 minutes), and asks if the result fits.
  2. Click **Start**. Finding the players takes about as long as the game. It can run overnight.
  3. **Name the players...** Say who is in each row of pictures, and if you know it, who started and
     who was substituted when. Click **Sort the players** (about half a minute). Then click pictures
     that are in the wrong row, say who it is, and sort again.

  **Position map...** then shows where on the field each player spent their time. Our team attacks to
  the right in both halves. The picture is saved as `metrics/positions.png` in the game's folder.

  **Ball and shots...** is for watching the game and counting. Press **W** when our team wins the ball, **L** when
  it loses it, **S** for our shot, and **G** for our goal. The video waits while you click on the ground where the
  ball was, and then goes on. The left and right arrow keys move half a second until the moment is right. **Enter**
  saves only the time, and **Esc** cancels. The mouse wheel enlarges the picture. It needs only the stitched video.
  Once the field is marked too, it shows everything on a drawing of the field, and counts it for our own third, the
  middle and the front third. A goal also counts as a shot. Every click is saved at once in `metrics/ball.json`.

  Marking works on the fields in `fields/`, in games stitched since 2026-12-31. For earlier ones, use
  **Stitch again...** first.

## Where things are

| | |
|---|---|
| `soccervideo/` | the app |
| `processing/stitching/`, `processing/metrics/` | the scripts that do the work, with their own Python environment. Speed, quality settings and tests: [processing/README.md](processing/README.md) |
| `fields/` | the fields that were measured, and the spots to click |
| `tests/` | `.venv\Scripts\python -m unittest discover tests` |
| `stereorec/` | the camera's software, for the copying tests. A Git submodule: its own project, [stereorec](https://github.com/jeremyhubbard/stereorec), at a fixed version |

The scripts were copied from `VideoEditingScripts` and `PlayerMetrics` on 2026-12-23. Different from those:
any graphics card PyTorch supports can be used, and stitching clips under 10 seconds no longer hangs.

## License

Copyright 2026 jeremyhubbard. Licensed under the [GNU Affero General Public License, version 3](LICENSE) (AGPL-3.0),
because the player metrics use [Ultralytics YOLO](https://github.com/ultralytics/ultralytics), which has that license.

Parts with a license of their own:

* `stereorec/`: [Apache License 2.0](https://github.com/jeremyhubbard/stereorec/blob/main/LICENSE)
* `processing/metrics/reid_model/osnet_ain.py`, from Torchreid: [MIT License](processing/metrics/reid_model/LICENSE)

## Next

- [ ] Try recording with and copying from the real camera
- [x] Mark the field by clicking on the picture
- [x] Name the players by clicking on their pictures
- [x] Click when and where the ball is won, lost and shot
- [ ] Measure both fields again with a new recording (`fit_field.py`, then `add_field.py`)
- [ ] Copy from a USB drive that was taken out of the camera
- [x] Delete copied games from the camera, only after asking (try it on the real camera)
- [ ] Installers for Windows, Mac and Linux
- [ ] Try a Radeon card and a Mac
