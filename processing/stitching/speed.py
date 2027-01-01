"""Notes on how fast stitching goes and what holds it up, for people who wonder why the computer isn't fully busy."""

import datetime
import os
import subprocess
import threading
import time

# What the stitching on the graphics card spends its time on. These follow each other, so together they make up all the
# time. Reading, saving, and the processor's search for what's near the camera run next to them.
TURNS = {
    "card": "joining the pictures (graphics card)",
    "wait_shifts": "waiting for the processor, which finds what's near the camera",
    "wait_read": "waiting for the video to be read",
    "wait_save": "waiting for the result to be saved",
}


def explain(share, threads, cores):
    """share: {turn: part of the time}. In plain words, what holds it up."""
    if share["wait_read"] > 0.1:  # the queues are only empty, or full, for long if that side is the slowest
        return "Reading the video is the slowest part. Everything else waits for it, so nothing is fully busy."
    if share["wait_save"] > 0.1:
        return "Saving the video is the slowest part. Everything else waits for the card's video encoder, which has its own graph in Task Manager: \"Video Encode\"."
    if share["wait_shifts"] > 0.1:
        return (
            f"The processor is the slowest part. It finds what's near the camera, on up to {threads} of its {cores} threads, and the "
            f"graphics card waits for it {share['wait_shifts']:.0%} of the time. It's only needed for \"Clean up the seam\"."
        )
    if threads:
        return (
            "The graphics card's part is the slowest, including bringing the pictures to the card and back. The processor finds what's "
            "near the camera at the same time, and keeps up."
        )
    return "The graphics card's part is the slowest, including bringing the pictures to the card and back. The processor has little to do."


class Speed:
    """Collects how long everything takes, and how busy the computer is. Never stops the stitching if that fails."""

    def __init__(self, file=None, threads=0):
        self.file, self.threads, self.cores = file, threads, os.cpu_count() or 1
        self.spent, self.since, self.usage = {}, time.time(), []
        self.total, self.start, self.all_usage = {}, self.since, []
        self.done = threading.Event()
        self.watcher = threading.Thread(target=self._watch, daemon=True)
        self.watcher.start()

    def add(self, what, seconds):
        self.spent[what] = self.spent.get(what, 0.0) + seconds

    def _watch(self):
        try:
            import psutil
            psutil.cpu_percent()  # counts from here, separately for each thread
            disk, then = psutil.disk_io_counters(), time.time()
        except Exception:
            psutil = None
        while not self.done.wait(5):
            sample = {}
            try:
                if psutil:
                    sample["processor"], sample["memory"] = psutil.cpu_percent(), psutil.virtual_memory().percent
                    new, now = psutil.disk_io_counters(), time.time()
                    if new and disk:
                        sample["disks"] = (new.read_bytes + new.write_bytes - disk.read_bytes - disk.write_bytes) / 1e6 / (now - then)
                    disk, then = new, now
            except Exception:
                pass
            try:
                out = subprocess.run(
                    ["nvidia-smi", "--query-gpu=utilization.gpu,utilization.encoder,utilization.decoder", "--format=csv,noheader,nounits"],
                    capture_output=True, text=True, timeout=5, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
                values = [float(v) for v in out.splitlines()[0].split(",")]
                sample.update(zip(("graphics card", "its encoder", "its decoder"), values))
            except Exception:
                pass  # no NVIDIA card, or it doesn't say
            if sample:
                self.usage.append(sample)

    def say(self, *lines):
        for line in lines:
            print(f"[speed] {line}", flush=True)
        self._write(lines)

    def _write(self, lines):
        if self.file:
            try:
                with open(self.file, "a", encoding="utf-8") as f:
                    f.writelines(line + "\n" for line in lines)
            except OSError:
                self.file = None

    def begin(self, text):
        if self.file and os.path.exists(self.file):
            self._write([""])
        self.say(f"{datetime.datetime.now():%Y-%m-%d %H:%M}  {text}")

    @staticmethod
    def _busy(usage):
        names = dict.fromkeys(name for sample in usage for name in sample)
        means = {n: [s[n] for s in usage if n in s] for n in names}
        return ", ".join(f"{n} {sum(v) / len(v):.0f}{' MB/s' if n == 'disks' else '%'}" for n, v in means.items())

    @staticmethod
    def _shares(spent):
        whole = sum(spent.get(k, 0.0) for k in TURNS)
        return {k: spent.get(k, 0.0) / whole for k in TURNS} if whole else None

    def part(self, frames, first):
        """After each finished part: one line. After the first one, also why."""
        now = time.time()
        spent, usage = self.spent, self.usage
        self.spent, self.usage = {}, []
        rate, self.since = frames / max(0.001, now - self.since), now
        for k, v in spent.items():
            self.total[k] = self.total.get(k, 0.0) + v
        self.all_usage += usage
        share = self._shares(spent)
        words = [f"{datetime.datetime.now():%H:%M:%S}  {rate:.0f} frames per second", self._busy(usage)]
        if share:
            words.append("time: " + ", ".join(f"{k.replace('_', ' for ')} {v:.0%}" for k, v in share.items()))
        self.say(" | ".join(w for w in words if w))
        if first and share:
            self.say("Why: " + explain(share, self.threads, self.cores))

    def end(self, frames, why=""):
        """The summary of the whole run."""
        self.done.set()
        seconds = max(0.001, time.time() - self.start)
        self.say(f"Finished: {frames} frames in {seconds / 60:.1f} min, {frames / seconds:.0f} per second. On average: "
                 + (self._busy(self.all_usage + self.usage) or "no measurements"))
        total = {k: self.total.get(k, 0.0) + self.spent.get(k, 0.0) for k in {*self.total, *self.spent}}
        share = self._shares(total)
        if share:
            self.say(*(f"  {share[k]:4.0%}  {text}" for k, text in TURNS.items()))
            whole = sum(total.get(k, 0.0) for k in TURNS)
            why = explain(share, self.threads, self.cores)
            self.say(f"  At the same time: reading {total.get('read', 0) / whole:.0%} busy, saving {total.get('save', 0) / whole:.0%} busy")
        if why:
            self.say("Why: " + why)
        self.say("How busy: the whole computer, other programs included. Only an NVIDIA card can be used, not a second graphics chip.")
