#!/usr/bin/env python3
"""Cross-platform system audio loopback capture, FFT analyzer & 25 FPS HID streamer.

Audio loopback backends (no microphone used):
  - Linux (PipeWire / PulseAudio):
      1. `parec --raw --device=@DEFAULT_MONITOR@` (zero Python audio deps!)
      2. `pw-record --raw -P '{ stream.capture.sink=true }'`
      3. `soundcard` (PulseAudio/PipeWire monitor fallback)
      4. `sounddevice` (monitor device fallback)
  - Windows (WASAPI loopback):
      1. `pyaudiowpatch` (WASAPI loopback on default speakers)
      2. `soundcard` (`include_loopback=True`)
      3. `sounddevice` (WASAPI loopback fallback)

DSP:
  - Uses `numpy.fft.rfft` when installed, or a fast zero-dependency 256-point
    pure-Python radix-2 Cooley-Tukey FFT so Arch/CachyOS works out of the box.
"""

from __future__ import annotations

import array
import cmath
import math
import shutil
import subprocess
import sys
import threading
import time
from typing import Callable

from vortex_driver import (
    MUSIC_MAX_LEVEL,
    MUSIC_STREAM_INTERVAL_SEC,
    MUSIC_SUBMODE_1,
    MUSIC_SUBMODES,
    PRIORITY_NORMAL,
    VortexController,
    VortexDeviceError,
    build_music_report,
)

SAMPLE_RATE = 44100
FFT_SIZE = 256
NUM_BANDS = 16

try:
    import numpy as _np  # type: ignore
except ImportError:
    _np = None


# ---------------------------------------------------------------------------
# Fast FFT + 16-band spectrum + global amplitude analyzer
# ---------------------------------------------------------------------------

_HANN_WINDOW: tuple[float, ...] = tuple(
    0.5 * (1.0 - math.cos(2.0 * math.pi * i / (FFT_SIZE - 1))) for i in range(FFT_SIZE)
)


def _bit_reverse_table(n: int) -> tuple[int, ...]:
    bits = n.bit_length() - 1
    out = []
    for i in range(n):
        r = 0
        x = i
        for _ in range(bits):
            r = (r << 1) | (x & 1)
            x >>= 1
        out.append(r)
    return tuple(out)


_BIT_REV = _bit_reverse_table(FFT_SIZE)


def _fft_magnitudes_pure(samples: list[float]) -> list[float]:
    """256-point radix-2 Cooley-Tukey FFT returning positive-frequency magnitudes."""
    a = [complex(samples[_BIT_REV[i]] * _HANN_WINDOW[_BIT_REV[i]], 0.0) for i in range(FFT_SIZE)]
    size = 2
    while size <= FFT_SIZE:
        half = size // 2
        w_step = cmath.exp(-2j * math.pi / size)
        for start in range(0, FFT_SIZE, size):
            w = 1.0 + 0.0j
            for j in range(half):
                u = a[start + j]
                v = a[start + j + half] * w
                a[start + j] = u + v
                a[start + j + half] = u - v
                w *= w_step
        size *= 2
    scale = 2.0 / FFT_SIZE
    return [abs(a[k]) * scale for k in range(FFT_SIZE // 2)]


def _build_band_bins(sample_rate: int, fft_size: int, num_bands: int) -> list[tuple[int, int]]:
    """Logarithmically spaced FFT bin ranges covering ~60 Hz .. 12 kHz."""
    max_bin = (fft_size // 2) - 1
    f_min = 60.0
    f_max = min(12000.0, sample_rate * 0.45)
    hz_per_bin = sample_rate / fft_size
    edges = [
        f_min * ((f_max / f_min) ** (i / num_bands)) for i in range(num_bands + 1)
    ]
    ranges: list[tuple[int, int]] = []
    prev_end = 1
    for i in range(num_bands):
        b0 = max(1, int(round(edges[i] / hz_per_bin)))
        b1 = max(b0 + 1, int(round(edges[i + 1] / hz_per_bin)))
        b0 = min(b0, max_bin)
        b1 = min(max(b0 + 1, b1), max_bin + 1)
        if b0 < prev_end and prev_end <= max_bin:
            b0 = prev_end
            b1 = max(b0 + 1, min(b1, max_bin + 1))
        prev_end = b1
        ranges.append((b0, b1))
    return ranges


class SpectrumAnalyzer:
    """Converts PCM mono samples into 16 spectrum bars and a single HID amplitude byte."""

    def __init__(self, sample_rate: int = SAMPLE_RATE) -> None:
        self.sample_rate = sample_rate
        self._band_bins = _build_band_bins(sample_rate, FFT_SIZE, NUM_BANDS)
        self._smooth_level = 0.0
        self._smooth_bands = [0.0] * NUM_BANDS
        self._np_window = _np.hanning(FFT_SIZE) if _np is not None else None

    def reset(self) -> None:
        self._smooth_level = 0.0
        self._smooth_bands = [0.0] * NUM_BANDS

    def process(
        self,
        samples: list[float],
        amplitude: int,
        frequency_rate: int,
    ) -> tuple[int, list[float]]:
        """Process normalized [-1.0, 1.0] mono audio samples.

        Args:
            samples: Recent mono samples (at least FFT_SIZE preferred).
            amplitude: Sensitivity / gain slider value (10..100).
            frequency_rate: Responsiveness / smoothing slider value (10..100).

        Returns:
            (hid_even_level [0..100 even], bands_16 [0.0..1.0])
        """
        if not samples:
            return self._decay(frequency_rate)

        # Take latest FFT_SIZE window (zero-pad if shorter)
        if len(samples) >= FFT_SIZE:
            window_samples = samples[-FFT_SIZE:]
        else:
            window_samples = [0.0] * (FFT_SIZE - len(samples)) + list(samples)

        # RMS amplitude
        sq_sum = 0.0
        for s in window_samples:
            sq_sum += s * s
        rms = math.sqrt(sq_sum / FFT_SIZE)

        # Silence noise gate so true silence reliably sends 0x00
        if rms < 0.0018:
            return self._decay(frequency_rate)

        # Compute FFT magnitudes
        if _np is not None and self._np_window is not None:
            arr = _np.asarray(window_samples, dtype=_np.float32) * self._np_window
            mags = (_np.abs(_np.fft.rfft(arr)) * (2.0 / FFT_SIZE)).tolist()
        else:
            mags = _fft_magnitudes_pure(window_samples)

        # Gain curve: amplitude=55 -> ~1.4x, amplitude=100 -> ~3.8x, amplitude=10 -> ~0.25x
        gain = 0.20 + ((amplitude / 100.0) ** 1.45) * 3.6

        raw_bands: list[float] = []
        for idx, (b0, b1) in enumerate(self._band_bins):
            seg = mags[b0:b1]
            mag = max(seg) if seg else 0.0
            # Gentle high-frequency tilt compensation so treble bars stay lively
            tilt = 1.0 + (idx / (NUM_BANDS - 1)) * 1.45
            val = math.log1p(mag * gain * tilt * 14.0) / math.log1p(14.0)
            raw_bands.append(max(0.0, min(1.0, val)))

        # Emphasize bass + lower-mid punch for the global keyboard amplitude byte
        bass_energy = sum(raw_bands[:5]) / 5.0
        mid_energy = sum(raw_bands[5:11]) / 6.0
        rms_scaled = min(1.0, (rms * gain * 3.4) ** 0.85)
        raw_energy = min(1.0, 0.50 * rms_scaled + 0.35 * bass_energy + 0.15 * mid_energy)

        # Frequency Rate controls attack/release responsiveness:
        #   10 -> very smooth/slow, 65 -> snappy, 100 -> near-instant
        resp = max(0.1, min(1.0, frequency_rate / 100.0))
        attack = 0.25 + 0.72 * resp
        release = 0.10 + 0.58 * resp

        alpha_lvl = attack if raw_energy > self._smooth_level else release
        self._smooth_level += alpha_lvl * (raw_energy - self._smooth_level)

        for i in range(NUM_BANDS):
            alpha_b = attack if raw_bands[i] > self._smooth_bands[i] else release
            self._smooth_bands[i] += alpha_b * (raw_bands[i] - self._smooth_bands[i])

        # Map smoothed energy [0..1] -> strictly even HID level [0x00..0x64]
        # Default sensitivity targets peaks near ~0x44..0x56 (matching capture 0x4E peak)
        raw_byte = int(round(self._smooth_level * MUSIC_MAX_LEVEL))
        even_level = max(0, min(MUSIC_MAX_LEVEL, raw_byte)) & ~1
        if self._smooth_level < 0.025:
            even_level = 0
        return even_level, list(self._smooth_bands)

    def _decay(self, frequency_rate: int) -> tuple[int, list[float]]:
        resp = max(0.1, min(1.0, frequency_rate / 100.0))
        decay = 0.55 - 0.38 * resp  # higher frequency_rate -> faster fall to 0
        self._smooth_level *= decay
        if self._smooth_level < 0.02:
            self._smooth_level = 0.0
        for i in range(NUM_BANDS):
            self._smooth_bands[i] *= decay
            if self._smooth_bands[i] < 0.015:
                self._smooth_bands[i] = 0.0
        even_level = (int(round(self._smooth_level * MUSIC_MAX_LEVEL)) & ~1)
        if self._smooth_level < 0.025:
            even_level = 0
        return even_level, list(self._smooth_bands)


# ---------------------------------------------------------------------------
# Cross-platform audio loopback stream abstractions
# ---------------------------------------------------------------------------

class AudioLoopbackError(RuntimeError):
    """Raised when no system audio loopback source can be opened."""


class _BaseLoopbackReader:
    backend_name: str = "unknown"
    sample_rate: int = SAMPLE_RATE

    def read_chunk(self, num_frames: int) -> list[float]:
        raise NotImplementedError

    def close(self) -> None:
        pass


class _SubprocessPcmLoopback(_BaseLoopbackReader):
    """Linux PipeWire / PulseAudio loopback via `parec` or `pw-record`."""

    def __init__(self, cmd: list[str], backend_name: str, sample_rate: int = SAMPLE_RATE) -> None:
        self.backend_name = backend_name
        self.sample_rate = sample_rate
        self._proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
        )
        # Brief sanity check to detect immediate connection failure
        time.sleep(0.06)
        if self._proc.poll() is not None:
            err = ""
            if self._proc.stderr is not None:
                err = self._proc.stderr.read().decode("utf-8", errors="replace").strip()
            self.close()
            raise AudioLoopbackError(f"{backend_name} failed to start: {err or 'exited early'}")

    def read_chunk(self, num_frames: int) -> list[float]:
        if self._proc.stdout is None:
            return []
        byte_count = num_frames * 2  # s16le mono
        raw = self._proc.stdout.read(byte_count)
        if not raw:
            if self._proc.poll() is not None:
                raise AudioLoopbackError(f"{self.backend_name} stream ended unexpectedly.")
            return []
        usable = len(raw) - (len(raw) % 2)
        if usable <= 0:
            return []
        pcm = array.array("h")
        pcm.frombytes(raw[:usable])
        if sys.byteorder != "little":
            pcm.byteswap()
        inv = 1.0 / 32768.0
        return [s * inv for s in pcm]

    def close(self) -> None:
        if self._proc.poll() is None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=0.5)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
        for pipe in (self._proc.stdout, self._proc.stderr):
            if pipe is not None:
                try:
                    pipe.close()
                except Exception:
                    pass


class _PyAudioWpatchLoopback(_BaseLoopbackReader):
    """Windows WASAPI loopback via `pyaudiowpatch`."""

    def __init__(self) -> None:
        import pyaudiowpatch as pyaudio  # type: ignore

        self._pa = pyaudio.PyAudio()
        try:
            wasapi_info = self._pa.get_host_api_info_by_type(pyaudio.paWASAPI)
            default_speakers = self._pa.get_device_info_by_index(
                wasapi_info["defaultOutputDevice"]
            )
            if not default_speakers.get("isLoopbackDevice", False):
                loopback = None
                for dev in self._pa.get_loopback_device_info_generator():
                    if default_speakers["name"] in dev["name"]:
                        loopback = dev
                        break
                if loopback is None:
                    raise AudioLoopbackError("No matching WASAPI loopback device found.")
                default_speakers = loopback

            self.sample_rate = int(default_speakers["defaultSampleRate"])
            self._channels = max(1, int(default_speakers["maxInputChannels"]))
            self.backend_name = f"WASAPI ({default_speakers['name']})"
            self._stream = self._pa.open(
                format=pyaudio.paInt16,
                channels=self._channels,
                rate=self.sample_rate,
                frames_per_buffer=512,
                input=True,
                input_device_index=default_speakers["index"],
            )
        except Exception as exc:
            self._pa.terminate()
            raise AudioLoopbackError(f"WASAPI loopback init failed: {exc}") from exc

    def read_chunk(self, num_frames: int) -> list[float]:
        raw = self._stream.read(num_frames, exception_on_overflow=False)
        pcm = array.array("h")
        pcm.frombytes(raw)
        inv = 1.0 / 32768.0
        ch = self._channels
        if ch == 1:
            return [s * inv for s in pcm]
        out: list[float] = []
        for i in range(0, len(pcm) - ch + 1, ch):
            out.append((pcm[i] + pcm[i + 1]) * 0.5 * inv)
        return out

    def close(self) -> None:
        try:
            self._stream.stop_stream()
            self._stream.close()
        except Exception:
            pass
        try:
            self._pa.terminate()
        except Exception:
            pass


class _SoundcardLoopback(_BaseLoopbackReader):
    """Cross-platform loopback via `soundcard` (WASAPI on Windows, Pulse/PipeWire on Linux)."""

    def __init__(self) -> None:
        import soundcard as sc  # type: ignore

        speaker = sc.default_speaker()
        if speaker is None:
            raise AudioLoopbackError("No default speaker found via `soundcard`.")
        mic = sc.get_microphone(id=str(speaker.name), include_loopback=True)
        if mic is None:
            raise AudioLoopbackError("Loopback microphone not available via `soundcard`.")
        self.sample_rate = SAMPLE_RATE
        self.backend_name = f"soundcard ({speaker.name})"
        self._ctx = mic.recorder(samplerate=self.sample_rate, channels=1, blocksize=512)
        self._recorder = self._ctx.__enter__()

    def read_chunk(self, num_frames: int) -> list[float]:
        data = self._recorder.record(numframes=num_frames)
        if hasattr(data, "reshape"):
            return data.reshape(-1).tolist()
        return [float(x[0]) if isinstance(x, (list, tuple)) else float(x) for x in data]

    def close(self) -> None:
        try:
            self._ctx.__exit__(None, None, None)
        except Exception:
            pass


def _resolve_linux_monitor_device() -> str:
    """Resolve the active PipeWire/PulseAudio default sink monitor source."""
    pactl = shutil.which("pactl")
    if pactl:
        try:
            out = subprocess.check_output(
                [pactl, "get-default-sink"],
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=1.0,
            ).strip()
            if out and not out.startswith("@"):
                return f"{out}.monitor"
        except Exception:
            pass
    return "@DEFAULT_MONITOR@"


def open_system_loopback() -> _BaseLoopbackReader:
    """Open the best available system audio loopback reader for the current OS."""
    errors: list[str] = []

    if sys.platform.startswith("linux"):
        parec = shutil.which("parec")
        if parec:
            monitor = _resolve_linux_monitor_device()
            cmd = [
                parec,
                "--raw",
                f"--device={monitor}",
                "--format=s16le",
                f"--rate={SAMPLE_RATE}",
                "--channels=1",
                "--latency-msec=20",
                "--process-time-msec=10",
                "--client-name=VortexMono75",
            ]
            try:
                return _SubprocessPcmLoopback(cmd, f"PipeWire/Pulse ({monitor})", SAMPLE_RATE)
            except AudioLoopbackError as exc:
                errors.append(str(exc))

        pw_record = shutil.which("pw-record")
        if pw_record:
            cmd = [
                pw_record,
                "--raw",
                "--rate",
                str(SAMPLE_RATE),
                "--channels",
                "1",
                "--format",
                "s16",
                "--latency",
                "20ms",
                "-P",
                "{ stream.capture.sink=true }",
                "-",
            ]
            try:
                return _SubprocessPcmLoopback(cmd, "PipeWire (pw-record)", SAMPLE_RATE)
            except AudioLoopbackError as exc:
                errors.append(str(exc))

        try:
            return _SoundcardLoopback()
        except Exception as exc:
            errors.append(f"soundcard: {exc}")

        raise AudioLoopbackError(
            "Unable to capture Linux system audio loopback. "
            "Ensure PipeWire (`pipewire-pulse` / `parec`) is running. Details: "
            + "; ".join(errors)
        )

    # Windows / macOS
    if sys.platform.startswith("win"):
        try:
            return _PyAudioWpatchLoopback()
        except Exception as exc:
            errors.append(f"pyaudiowpatch: {exc}")

    try:
        return _SoundcardLoopback()
    except Exception as exc:
        errors.append(f"soundcard: {exc}")

    raise AudioLoopbackError(
        "No system audio loopback backend available. "
        "On Windows, install `pip install PyAudioWPatch` or `pip install soundcard`. "
        "Details: " + "; ".join(errors)
    )


# ---------------------------------------------------------------------------
# Background Music Rhythm Streaming Worker (25 FPS HID + live UI telemetry)
# ---------------------------------------------------------------------------

class MusicRhythmWorker:
    """Non-blocking background worker: audio loopback -> FFT -> 25 FPS HID stream."""

    def __init__(
        self,
        controller: VortexController,
        submode: int = MUSIC_SUBMODE_1,
        amplitude: int = 55,
        frequency_rate: int = 65,
        on_frame: Callable[[int, list[float], str, str], None] | None = None,
        on_error: Callable[[str], None] | None = None,
        on_stopped: Callable[[], None] | None = None,
    ) -> None:
        self._controller = controller
        self._submode = submode if submode in MUSIC_SUBMODES else MUSIC_SUBMODE_1
        self._amplitude = amplitude
        self._frequency_rate = frequency_rate
        self._on_frame = on_frame
        self._on_error = on_error
        self._on_stopped = on_stopped

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._latest_samples: list[float] = []
        self._audio_error: str | None = None

        self._audio_thread: threading.Thread | None = None
        self._stream_thread: threading.Thread | None = None
        self._reader: _BaseLoopbackReader | None = None

    @property
    def is_running(self) -> bool:
        return (
            self._stream_thread is not None
            and self._stream_thread.is_alive()
            and not self._stop_event.is_set()
        )

    def set_submode(self, submode: int) -> None:
        if submode in MUSIC_SUBMODES:
            with self._lock:
                self._submode = submode

    def set_amplitude(self, value: int) -> None:
        with self._lock:
            self._amplitude = max(10, min(100, int(value)))

    def set_frequency_rate(self, value: int) -> None:
        with self._lock:
            self._frequency_rate = max(10, min(100, int(value)))

    def start(self) -> None:
        if self.is_running:
            return
        self._stop_event.clear()
        self._audio_error = None
        with self._lock:
            self._latest_samples = []

        self._stream_thread = threading.Thread(
            target=self._run,
            name="VortexMusicStream",
            daemon=True,
        )
        self._stream_thread.start()

    def stop(self, timeout: float = 1.5) -> None:
        self._stop_event.set()
        reader = self._reader
        if reader is not None:
            reader.close()

        for t in (self._stream_thread, self._audio_thread):
            if t is not None and t.is_alive() and t is not threading.current_thread():
                t.join(timeout=timeout)
        self._stream_thread = None
        self._audio_thread = None
        self._reader = None

    def _audio_loop(self, reader: _BaseLoopbackReader) -> None:
        chunk_frames = max(256, int(reader.sample_rate * 0.020))  # ~20ms reads
        ring_limit = FFT_SIZE * 2
        try:
            while not self._stop_event.is_set():
                chunk = reader.read_chunk(chunk_frames)
                if not chunk:
                    time.sleep(0.005)
                    continue
                with self._lock:
                    buf = self._latest_samples + chunk
                    self._latest_samples = buf[-ring_limit:]
        except Exception as exc:
            if not self._stop_event.is_set():
                self._audio_error = str(exc)

    def _run(self) -> None:
        reader: _BaseLoopbackReader | None = None
        session = None
        try:
            reader = open_system_loopback()
            self._reader = reader
            analyzer = SpectrumAnalyzer(sample_rate=reader.sample_rate)

            self._audio_thread = threading.Thread(
                target=self._audio_loop,
                args=(reader,),
                name="VortexAudioLoopback",
                daemon=True,
            )
            self._audio_thread.start()

            session = self._controller.open_stream()
            session.open()

            next_tick = time.perf_counter()
            while not self._stop_event.is_set():
                if self._audio_error:
                    raise AudioLoopbackError(self._audio_error)

                with self._lock:
                    samples = list(self._latest_samples)
                    # Clear consumed samples so pause/silence decays immediately
                    self._latest_samples = []
                    submode = self._submode
                    amp = self._amplitude
                    freq = self._frequency_rate

                level, bands = analyzer.process(samples, amplitude=amp, frequency_rate=freq)
                payload = build_music_report(level, submode=submode)
                sent = session.send(payload, priority=PRIORITY_NORMAL)

                if sent and self._on_frame is not None:
                    hex_str = " ".join(f"{b:02x}" for b in payload[:7])
                    self._on_frame(level, bands, hex_str, reader.backend_name)

                next_tick += MUSIC_STREAM_INTERVAL_SEC
                sleep_s = next_tick - time.perf_counter()
                if sleep_s > 0:
                    self._stop_event.wait(sleep_s)
                else:
                    next_tick = time.perf_counter()

        except (AudioLoopbackError, VortexDeviceError, OSError) as exc:
            if not self._stop_event.is_set() and self._on_error is not None:
                self._on_error(str(exc))
        finally:
            self._stop_event.set()
            if reader is not None:
                reader.close()
            if session is not None:
                session.close()
            if self._on_stopped is not None:
                self._on_stopped()
