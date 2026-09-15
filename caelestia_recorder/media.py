"""Audio level metering and the live screen preview pipeline."""

import array
import signal
import subprocess
import threading

from gi.repository import GLib

from .config import GSR, PREVIEW_FPS, PREVIEW_KEYINT, PREVIEW_LOG, PREVIEW_WIDTH
from .system import pactl_source


class LevelMeter:
    """Streams a capture device through parec and reports peak level."""

    def __init__(self, callback):
        self.callback = callback
        self.proc = None
        self.stop_flag = threading.Event()

    def start(self, device):
        self.stop()
        self.stop_flag.clear()
        cmd = [
            "parec",
            f"--device={pactl_source(device)}",
            "--format=s16le",
            "--rate=16000",
            "--channels=1",
            "--latency-msec=50",
        ]
        try:
            self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except FileNotFoundError:
            return
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        while not self.stop_flag.is_set() and self.proc and self.proc.stdout:
            data = self.proc.stdout.read(1600)
            if not data or len(data) < 1600:
                break
            samples = array.array("h", data)
            peak = max(abs(s) for s in samples) / 32768.0
            GLib.idle_add(self.callback, peak)

    def stop(self):
        self.stop_flag.set()
        if self.proc:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=1)
            except Exception:
                self.proc.kill()
                try:
                    self.proc.wait(timeout=2)
                except Exception:
                    pass
            self.proc = None


class LivePreview:
    """Live screen feed: gpu-screen-recorder piped through ffmpeg into raw frames.

    FLV, not MKV: the Matroska muxer batches frames into clusters and flushes
    them in bursts, which stalled the pipe 400-800ms at a time. FLV emits each
    frame's tag immediately. A short keyframe interval keeps the decoder from
    waiting on a distant keyframe, and ffmpeg's low-delay flags skip the
    multi-second probe. Measured: first frame 4.3s -> 0.8s, jitter 800ms -> <50ms.
    """

    def __init__(self, on_frame):
        self.on_frame = on_frame
        self.gsr = None
        self.ff = None
        self.stop_flag = threading.Event()
        self.log = None
        self.width = 0
        self.height = 0
        self.pending = False

    def start(self, monitor, mon_w, mon_h):
        self.stop()
        self.stop_flag.clear()
        self.width = PREVIEW_WIDTH
        self.height = max(2, int(round(PREVIEW_WIDTH * mon_h / mon_w / 2)) * 2)

        gsr_cmd = [
            GSR, "-w", monitor,
            "-f", str(PREVIEW_FPS),
            "-q", "medium",
            "-k", "h264",
            "-c", "flv",
            "-keyint", str(PREVIEW_KEYINT),
            "-cursor", "yes",
            "-o", "/dev/stdout",
        ]
        ff_cmd = [
            "ffmpeg", "-v", "quiet",
            "-fflags", "nobuffer", "-flags", "low_delay",
            "-probesize", "32", "-analyzeduration", "0",
            "-i", "pipe:0",
            "-vf", f"scale={self.width}:{self.height}",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
        ]
        try:
            self.log = open(PREVIEW_LOG, "wb")
            self.gsr = subprocess.Popen(
                gsr_cmd, stdout=subprocess.PIPE, stderr=self.log, start_new_session=True
            )
            self.ff = subprocess.Popen(
                ff_cmd, stdin=self.gsr.stdout, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
            )
            self.gsr.stdout.close()
        except Exception:
            self.stop()
            return
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        size = self.width * self.height * 3
        while not self.stop_flag.is_set() and self.ff and self.ff.stdout:
            buf = bytearray()
            while len(buf) < size and not self.stop_flag.is_set():
                chunk = self.ff.stdout.read(size - len(buf))
                if not chunk:
                    return
                buf += chunk
            if len(buf) < size or self.pending:
                continue
            self.pending = True
            GLib.idle_add(self._deliver, bytes(buf))

    def _deliver(self, data):
        self.pending = False
        if not self.stop_flag.is_set():
            self.on_frame(data, self.width, self.height)
        return False

    def stop(self):
        self.stop_flag.set()
        for proc, sig in ((self.gsr, signal.SIGINT), (self.ff, signal.SIGTERM)):
            if proc:
                try:
                    proc.send_signal(sig)
                    proc.wait(timeout=3)
                except Exception:
                    try:
                        proc.kill()
                        proc.wait(timeout=2)
                    except Exception:
                        pass
        self.gsr = None
        self.ff = None
        if self.log:
            self.log.close()
            self.log = None
