"""Generate starter royalty-free synthesized SFX and mood-based BGM WAV files."""
from pathlib import Path
import numpy as np
import wave

SAMPLE_RATE = 44100


def save_wav(path: Path, samples: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    clipped = np.clip(samples, -1.0, 1.0)
    pcm = (clipped * 32767).astype(np.int16)
    with wave.open(str(path), "w") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm.tobytes())


def make_system_chime(path: Path) -> None:
    t = np.linspace(0, 1.1, int(SAMPLE_RATE * 1.1), endpoint=False)
    env1 = np.exp(-5.0 * t)
    env2 = np.exp(-4.0 * np.maximum(t - 0.12, 0)) * (t >= 0.12)
    env3 = np.exp(-3.2 * np.maximum(t - 0.24, 0)) * (t >= 0.24)
    sig = (
        0.35 * np.sin(2 * np.pi * 880 * t) * env1
        + 0.35 * np.sin(2 * np.pi * 1318.5 * np.maximum(t - 0.12, 0)) * env2
        + 0.30 * np.sin(2 * np.pi * 1760 * np.maximum(t - 0.24, 0)) * env3
    )
    save_wav(path, sig)


def make_bass_drop(path: Path) -> None:
    t = np.linspace(0, 1.2, int(SAMPLE_RATE * 1.2), endpoint=False)
    freq = 120 * np.exp(-2.8 * t) + 36
    phase = 2 * np.pi * np.cumsum(freq) / SAMPLE_RATE
    env = np.exp(-2.2 * t)
    save_wav(path, 0.85 * np.sin(phase) * env)


def make_whoosh(path: Path) -> None:
    rng = np.random.default_rng(42)
    n = int(SAMPLE_RATE * 0.55)
    t = np.linspace(0, 0.55, n, endpoint=False)
    noise = rng.standard_normal(n)
    smooth = np.convolve(noise, np.ones(18) / 18.0, mode="same")
    env = np.sin(np.pi * t / 0.55) ** 2
    save_wav(path, smooth * env * 1.4)


def make_thunder(path: Path) -> None:
    rng = np.random.default_rng(7)
    n = int(SAMPLE_RATE * 2.2)
    t = np.linspace(0, 2.2, n, endpoint=False)
    noise = rng.standard_normal(n)
    rumble = np.convolve(noise, np.ones(90) / 90.0, mode="same")
    env = np.exp(-1.35 * t) * (1 - np.exp(-25 * t))
    sub = 0.25 * np.sin(2 * np.pi * 45 * t) * env
    save_wav(path, rumble * env * 2.4 + sub)


def _fade_loop(sig: np.ndarray, seconds: float = 0.9) -> np.ndarray:
    n = len(sig)
    fade_n = min(int(SAMPLE_RATE * seconds), n // 6)
    w = np.ones(n)
    w[:fade_n] = np.linspace(0, 1, fade_n)
    w[-fade_n:] = np.linspace(1, 0, fade_n)
    return sig * w


def make_mood_bgm(path: Path, freqs: tuple[float, float, float], pulse_hz: float, seconds: float = 36.0, gain: float = 0.50) -> None:
    n = int(SAMPLE_RATE * seconds)
    t = np.linspace(0, seconds, n, endpoint=False)
    f1, f2, f3 = freqs
    slow_hz = min(0.18, max(0.06, pulse_hz * 0.25))
    lfo1 = 0.78 + 0.22 * np.sin(2 * np.pi * slow_hz * t)
    lfo2 = 0.80 + 0.20 * np.sin(2 * np.pi * (slow_hz * 0.73) * t + 1.2)
    drone = (
        0.42 * np.sin(2 * np.pi * f1 * t) * lfo1
        + 0.26 * np.sin(2 * np.pi * f2 * t) * lfo2
        + 0.14 * np.sin(2 * np.pi * f3 * t) * lfo1
        + 0.10 * np.sin(2 * np.pi * (f1 * 0.5) * t) * lfo2
    )
    # Soft low-pass smoothing for warm cinematic bed with zero harsh edges
    kernel = np.ones(14) / 14.0
    warm = np.convolve(drone, kernel, mode="same")
    save_wav(path, _fade_loop(warm, seconds=0.9) * gain)


def main() -> None:
    root = Path(__file__).resolve().parent.parent
    sfx_dir = root / "assets" / "sfx"
    bgm_dir = root / "assets" / "bgm"
    make_system_chime(sfx_dir / "system_chime.wav")
    make_bass_drop(sfx_dir / "bass_drop.wav")
    make_whoosh(sfx_dir / "whoosh.wav")
    make_thunder(sfx_dir / "thunder.wav")
    make_mood_bgm(bgm_dir / "mood_tension.wav", (55.0, 82.41, 116.54), 0.40, gain=0.50)
    make_mood_bgm(bgm_dir / "mood_action.wav", (73.42, 110.0, 146.83), 0.65, gain=0.52)
    make_mood_bgm(bgm_dir / "mood_reveal.wav", (110.0, 164.81, 220.0), 0.35, gain=0.42)
    make_mood_bgm(bgm_dir / "mood_emotional.wav", (65.41, 98.0, 130.81), 0.25, gain=0.46)
    make_mood_bgm(bgm_dir / "dark_tension_loop.wav", (55.0, 82.41, 130.81), 0.38, gain=0.50)
    print("Generated starter SFX and mood-based BGM WAVs.")


if __name__ == "__main__":
    main()
