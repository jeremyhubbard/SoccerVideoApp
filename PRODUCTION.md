# Before selling cameras

What has to change between the cameras we use now and a product. Started 2027-01-01. Costs and laws below are
from memory: check them before deciding anything.

## Must be done before the first sale

- [ ] **Signed updates.** Cameras install only releases signed with our key. Built 2027-01-01, not yet tried on a
      camera. See "Signed releases" in `stereorec/README_pi4.md`.
- [ ] **Two signing keys** from the first camera on, the second one kept offline somewhere else. If the only key is
      lost, no camera that's been sold can ever be updated. Neither key is ever on a server or a camera.
      Both exist, with copies in `release_keys` here (not in Git). Still to do: a copy that isn't on this computer.
- [x] **No update during a recording.** The update waits until it's over. Built 2027-01-01, not yet tried on a camera.
- [ ] **No shared secrets in the image.** Build it with `rpi-image-gen` or `pi-gen`, never by copying our own SD card.
      Each camera makes its SSH host keys, machine ID and live view passwords on its first start.
- [ ] **Pairing instead of a login.** The customer never logs in to the Pi: they hold a button, and type the setup
      code from that camera's label into the app. The app's key goes in, then pairing closes. Today the customer
      would need the Pi's password (`setup_command` in `soccervideo/pi.py`).
- [ ] **Lock the login.** No SSH passwords, no root login, and an account whose `sudo` covers only
      `copy_videos.py`. Today it relies on `sudo` without a password for everything.
- [ ] **Factory reset** that erases keys and passwords, for resale or a lost laptop.
- [ ] **Updates for Raspberry Pi OS,** not only for StereoRec. RAUC can do both, and goes back if a new system doesn't
      start. It needs two system partitions, so decide before the first sale: changing that later is risky.
- [ ] **Python packages.** `pip` still downloads from PyPI, and only the main packages have a fixed version. The
      signature doesn't cover them. Ship them inside the update, or pin every one by its hash.
- [ ] **Tell customers** that whoever has the SD card or USB drive can see the videos, which show children.
- [ ] **Laws where we sell,** checked by someone who knows them: UK PSTI Act, EU Radio Equipment Directive and Cyber
      Resilience Act, California SB-327. They also cover how long we provide updates and how people report problems.

## Where updates come from

GitHub is fine for writing the code. Customers' cameras shouldn't depend on it. Because the camera checks the
signature, the place the files come from doesn't have to be trusted and can change later.

**Plan:** signed files on cloud storage (Cloudflare R2, Amazon S3) under our own domain. The app downloads them and
passes them to the camera over the network cable, so the camera never needs the internet.

- [ ] An "install this file" command on the camera, with the same signature check. A `git bundle` of a release
      contains its signed tag, so it could be the file until RAUC replaces it.
- [ ] The app downloads updates, sends them, and clearly asks for security updates. A camera is only updated when
      its owner opens the app.
- [ ] The update timer is off in the product's image.
- [ ] Updates go to our own cameras first, then to a few customers, then to everyone.
- [ ] Our own domain in the app, never the storage provider's address. Two-factor login and automatic renewal for
      the domain and hosting accounts.

### If we run a server after all

| | Simple file server | Update server (hawkBit, Mender) |
|---|---|---|
| Does | hands out files | knows every camera, controls who gets what |
| Setup | about a day | several days |
| Cost per month | about $5-20 | about $30-100 or more |
| Upkeep | about an hour a month | a few hours a month, and someone to fix it when it breaks |
| Also needs | HTTPS, firewall, automatic security updates, monitoring | the same, plus a database, tested backups, an identity per camera, care with customer data, and cameras that are online |

Worth it only if cameras are often online and have to be managed from afar. Compare the price of hosted Mender first.

**On a Raspberry Pi: for testing only.**

- If the Pi, its drive, our power or our internet fails, updates stop for everyone.
- It has to be reachable from the internet, which could give someone a way into the rest of our network.
- Upload speed: 500 MB to 100 cameras takes about 6 hours at 20 Mbps.
- It saves little compared with a small rented server.
- For a test: a Pi 5 with 8 GB and an SSD. hawkBit fits better. Mender needs MongoDB, whose official versions from 5
  on don't run on a Pi 4. Use a separate signing key for the test.

## Still open

- How many cameras in the first year, and will they usually be online? That decides between files and a server.
