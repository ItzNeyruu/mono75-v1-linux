#!/usr/bin/env python3
"""Linux system audio loopback capture, FFT analyzer & 25 FPS HID streamer.

Audio loopback backends (no microphone used):
  - PipeWire / PulseAudio:
      1. `parec --raw --device=@DEFAULT_MONITOR@` (zero Python audio deps)
      2. `pw-record --raw -P '{ stream.capture.sink=true }'`
      3. `soundcard` (PulseAudio/PipeWire monitor fallback)

DSP:
  - Uses `numpy.fft.rfft` when installed, or a fast zero-dependency 256-point
    pure-Python radix-2 Cooley-Tukey FFT so Linux distros work out of the box.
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
    MUSIC_AUDIO_DEFAULT_INTERVAL_MS,
    MUSIC_AUDIO_MAX_INTERVAL_MS,
    MUSIC_AUDIO_MIN_INTERVAL_MS,
    MUSIC_MAX_LEVEL,
    MUSIC_MODE2_ACTIVE_MIN,
    MUSIC_SUBMODE_1,
    MUSIC_SUBMODE_2,
    MUSIC_SUBMODES,
    PRIORITY_NORMAL,
    VortexController,
    VortexDeviceError,
    build_music_report,
)

SAMPLE_RATE = 44100
FFT_SIZE = 512
NUM_BANDS = 16

# Hardware-calibrated Music Mode constants for Mono 75 v1 (adjust MAX_HID_VAL to fine-tune):
#   - 0x00..0x10 is the hardware deadzone (0 rows lit)
#   - MIN_HID_VAL (0x18 / 24) lights Row 1
#   - MAX_HID_VAL (0x60 / 96) lights rows 5-6
MIN_HID_VAL = MUSIC_MODE2_ACTIVE_MIN  # 0x18 (24)
MAX_HID_VAL = 0x60                    # 96 (fine-tune top-row ceiling here)
RAW_SILENCE_FLOOR = 0.01              # Raw audio < 0.01 -> strictly 0x00 (off)
AUDIO_NOISE_FLOOR = 0.05              # Decayed normalized level < 0.05 -> strictly 0x00 (off)
BASE_GAIN = 8.0                       # Multiplied by dynamic delta & (amplitude / 100.0)
FLOOR_EMA_TAU_SEC = 1.5               # ~1.5s slow baseline floor EMA for dense tracks
FLOOR_SUBTRACT_RATIO = 0.75           # dynamic = max(0.0, raw - floor * 0.75)
AUDIO_FAST_DECAY = 0.55               # Fast drop per 66ms tick on normalized 0.0..1.0 level


def map_audio_level_to_hid(
    norm_level: float,
    submode: int = MUSIC_SUBMODE_2,
) -> int:
    """Map normalized decayed level [0.0..1.0] to a calibrated HID byte [0x00, 0x18..MAX_HID_VAL].

    Below `AUDIO_NOISE_FLOOR` (0.05), strictly returns 0x00 (never floors silence to 0x18).
    Above the floor, maps linearly across:
      - Music Mode 2 (0x02): [MIN_HID_VAL (0x18 / 24) .. MAX_HID_VAL (0x60 / 96)]
      - Music Mode 1 (0x01): [0x02 (2)                .. MAX_HID_VAL (0x60 / 96)]
    """
    level = max(0.0, min(1.0, float(norm_level)))
    if level < AUDIO_NOISE_FLOOR:
        return 0

    active_norm = (level - AUDIO_NOISE_FLOOR) / (1.0 - AUDIO_NOISE_FLOOR)
    active_min = MIN_HID_VAL if submode == MUSIC_SUBMODE_2 else 0x02
    raw_byte = int(round(active_min + active_norm * (MAX_HID_VAL - active_min)))
    return max(active_min, min(MAX_HID_VAL, raw_byte))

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
    """Converts raw PCM mono slices into 16 spectrum bars and a snappy beat-reactive HID byte."""

    def __init__(self, sample_rate: int = SAMPLE_RATE) -> None:
        self.sample_rate = sample_rate
        self._band_bins = _build_band_bins(sample_rate, FFT_SIZE, NUM_BANDS)
        self._smooth_level = 0.0
        self._baseline_floor = 0.0
        self._last_raw = 0.0
        self._last_scaled = 0.0
        self._smooth_bands = [0.0] * NUM_BANDS
        self._np_window = _np.hanning(FFT_SIZE) if _np is not None else None

    @property
    def last_level(self) -> float:
        return self._smooth_level

    @property
    def last_raw(self) -> float:
        return self._last_raw

    @property
    def last_scaled(self) -> float:
        return self._last_scaled

    def reset(self) -> None:
        self._smooth_level = 0.0
        self._baseline_floor = 0.0
        self._last_raw = 0.0
        self._last_scaled = 0.0
        self._smooth_bands = [0.0] * NUM_BANDS

    @staticmethod
    def _select_peak_window(samples: list[float]) -> list[float]:
        """Select the highest-energy FFT_SIZE sub-window within the 66ms capture slice."""
        n = len(samples)
        if n <= FFT_SIZE:
            return [0.0] * (FFT_SIZE - n) + list(samples)
        hop = FFT_SIZE // 2
        best_start = n - FFT_SIZE
        best_peak = -1.0
        for start in range(0, n - FFT_SIZE + 1, hop):
            seg = samples[start : start + FFT_SIZE]
            seg_peak = max(abs(x) for x in seg)
            if seg_peak >= best_peak:
                best_peak = seg_peak
                best_start = start
        # Always check the latest trailing window too
        tail_start = n - FFT_SIZE
        tail_peak = max(abs(x) for x in samples[tail_start:])
        if tail_peak >= best_peak:
            best_start = tail_start
        return samples[best_start : best_start + FFT_SIZE]

    def process(
        self,
        samples: list[float],
        amplitude: int,
        frequency_rate: int = MUSIC_AUDIO_DEFAULT_INTERVAL_MS,
        submode: int = MUSIC_SUBMODE_2,
    ) -> tuple[int, list[float]]:
        """Process raw normalized [-1.0, 1.0] mono audio samples (no system volume scaling).

        Args:
            samples: Recent raw mono PCM samples captured since the previous tick.
            amplitude: Fixed user sensitivity / gain slider value (10..100).
            frequency_rate: HID update interval in ms (25..150, default 66ms).
            submode: Active Music Rhythm firmware submode (1=uniform, 2=VU row bar).

        Returns:
            (hid_even_level [0x00 or active_min..0x7E even], bands_16 [0.0..1.0])
        """
        if not samples:
            self._last_raw = 0.0
            self._last_scaled = 0.0
            return self._decay(frequency_rate, submode=submode, force_off=True)

        # Pick the hottest 11.6ms window inside the 66ms frame so kick transients are never missed
        window_samples = self._select_peak_window(samples)
        win_peak = max(abs(s) for s in window_samples)
        win_sq = 0.0
        for s in window_samples:
            win_sq += s * s
        win_rms = math.sqrt(win_sq / len(window_samples))

        # Raw RMS/peak blend directly from audio capture (no OS volume scaling)
        raw_level = 0.55 * win_rms + 0.45 * win_peak
        self._last_raw = raw_level

        # Strict silence gate: if raw < 0.01, immediately output 0x00 (never floor to 0x18)
        if raw_level < RAW_SILENCE_FLOOR:
            self._last_scaled = 0.0
            return self._decay(frequency_rate, submode=submode, force_off=True)

        # Slow ~1.5s EMA baseline floor so loud compressed tracks (e.g. raw=0.20..0.29)
        # drop cleanly between beats while actual beats punch up sharply.
        dt_sec = max(
            MUSIC_AUDIO_MIN_INTERVAL_MS,
            min(MUSIC_AUDIO_MAX_INTERVAL_MS, int(frequency_rate)),
        ) / 1000.0
        floor_alpha = 1.0 - math.exp(-dt_sec / FLOOR_EMA_TAU_SEC)
        if self._baseline_floor <= 0.0:
            self._baseline_floor = raw_level * 0.80
        else:
            self._baseline_floor += floor_alpha * (raw_level - self._baseline_floor)

        dynamic = max(0.0, raw_level - self._baseline_floor * FLOOR_SUBTRACT_RATIO)
        amp_scale = max(0.0, min(1.0, float(amplitude) / 100.0))
        scaled = min(1.0, dynamic * BASE_GAIN * amp_scale)
        self._last_scaled = scaled

        # Compute 512-pt FFT magnitudes for UI spectrum bands
        if _np is not None and self._np_window is not None:
            arr = _np.asarray(window_samples, dtype=_np.float32) * self._np_window
            mags = (_np.abs(_np.fft.rfft(arr)) * (2.0 / FFT_SIZE)).tolist()
        else:
            mags = _fft_magnitudes_pure(window_samples)

        raw_bands: list[float] = []
        for idx, (b0, b1) in enumerate(self._band_bins):
            seg = mags[b0:b1]
            mag = max(seg) if seg else 0.0
            tilt = 1.0 + (idx / (NUM_BANDS - 1)) * 1.25
            val = min(1.0, mag * amp_scale * BASE_GAIN * tilt)
            raw_bands.append(max(0.0, val))

        # Apply instant attack / fast decay to normalized 0.0..1.0 level BEFORE HID mapping
        interval_ratio = max(
            0.4, min(2.0, float(frequency_rate) / float(MUSIC_AUDIO_DEFAULT_INTERVAL_MS))
        )
        decay_factor = AUDIO_FAST_DECAY ** interval_ratio

        if scaled >= self._smooth_level:
            self._smooth_level = scaled  # Instant attack
        else:
            self._smooth_level = max(scaled, self._smooth_level * decay_factor)

        if self._smooth_level < AUDIO_NOISE_FLOOR:
            self._smooth_level = 0.0

        for i in range(NUM_BANDS):
            if raw_bands[i] >= self._smooth_bands[i]:
                self._smooth_bands[i] = raw_bands[i]
            else:
                self._smooth_bands[i] = max(raw_bands[i], self._smooth_bands[i] * decay_factor)

        hid_level = map_audio_level_to_hid(self._smooth_level, submode=submode)
        return hid_level, list(self._smooth_bands)

    def _decay(
        self,
        frequency_rate: int = MUSIC_AUDIO_DEFAULT_INTERVAL_MS,
        submode: int = MUSIC_SUBMODE_2,
        force_off: bool = False,
    ) -> tuple[int, list[float]]:
        interval_ratio = max(
            0.4, min(2.0, float(frequency_rate) / float(MUSIC_AUDIO_DEFAULT_INTERVAL_MS))
        )
        decay_factor = AUDIO_FAST_DECAY ** interval_ratio
        self._smooth_level = 0.0 if force_off else (self._smooth_level * decay_factor)
        self._baseline_floor *= 0.80 ** interval_ratio
        if self._smooth_level < AUDIO_NOISE_FLOOR:
            self._smooth_level = 0.0
        if self._baseline_floor < 0.005:
            self._baseline_floor = 0.0
        for i in range(NUM_BANDS):
            self._smooth_bands[i] *= decay_factor
            if self._smooth_bands[i] < 0.02:
                self._smooth_bands[i] = 0.0
        hid_level = 0 if force_off else map_audio_level_to_hid(self._smooth_level, submode=submode)
        return hid_level, list(self._smooth_bands)


# ---------------------------------------------------------------------------
# Linux audio loopback stream abstractions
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


class _SoundcardLoopback(_BaseLoopbackReader):
    """Optional PipeWire/PulseAudio loopback fallback via `soundcard`."""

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
    """Open the best available Linux system audio loopback reader (PipeWire / PulseAudio)."""
    errors: list[str] = []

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


# ---------------------------------------------------------------------------
# Background Music Rhythm Streaming Worker (25 FPS HID + live UI telemetry)
# ---------------------------------------------------------------------------

class MusicRhythmWorker:
    """Non-blocking background worker: audio loopback -> FFT -> 66ms (configurable) HID stream."""

    def __init__(
        self,
        controller: VortexController,
        submode: int = MUSIC_SUBMODE_1,
        amplitude: int = 100,
        frequency_rate: int = MUSIC_AUDIO_DEFAULT_INTERVAL_MS,
        on_frame: Callable[[int, list[float], str, str], None] | None = None,
        on_error: Callable[[str], None] | None = None,
        on_stopped: Callable[[], None] | None = None,
    ) -> None:
        self._controller = controller
        self._submode = submode if submode in MUSIC_SUBMODES else MUSIC_SUBMODE_1
        self._amplitude = max(0, min(100, int(amplitude)))
        self._frequency_rate = max(
            MUSIC_AUDIO_MIN_INTERVAL_MS,
            min(MUSIC_AUDIO_MAX_INTERVAL_MS, int(frequency_rate)),
        )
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
            self._amplitude = max(0, min(100, int(value)))

    def set_frequency_rate(self, value: int) -> None:
        with self._lock:
            self._frequency_rate = max(
                MUSIC_AUDIO_MIN_INTERVAL_MS,
                min(MUSIC_AUDIO_MAX_INTERVAL_MS, int(value)),
            )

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
        chunk_frames = max(256, int(reader.sample_rate * 0.015))  # ~15ms low-latency reads
        # Retain up to ~160ms of PCM so even 100-150ms HID intervals never drop beat transients
        ring_limit = max(FFT_SIZE * 2, int(reader.sample_rate * 0.160))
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
                    freq_ms = self._frequency_rate

                level, bands = analyzer.process(
                    samples,
                    amplitude=amp,
                    frequency_rate=freq_ms,
                    submode=submode,
                )
                payload = build_music_report(level, submode=submode)
                sent = session.send(payload, priority=PRIORITY_NORMAL)

                if sent and self._on_frame is not None:
                    hex_str = " ".join(f"{b:02x}" for b in payload[:7])
                    self._on_frame(level, bands, hex_str, reader.backend_name)

                interval_sec = max(
                    MUSIC_AUDIO_MIN_INTERVAL_MS,
                    min(MUSIC_AUDIO_MAX_INTERVAL_MS, freq_ms),
                ) / 1000.0
                next_tick += interval_sec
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
