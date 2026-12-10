"""Deterministic three-second Taoke Do–Mi–Sol–Do bell, synced to the intro."""

from array import array
from math import cos, exp, pi, sin
from pathlib import Path
import wave

RATE = 48000
DURATION = 3.0
# Four nearly even beats, gently opening toward the Logo/title resolution.
# The last C6 is brighter and stronger; the first three keep short, soft tails.
CUES = ((0.28, 523.251, 0.38, 0.45), (1.00, 659.255, 0.45, 0.52),
        (1.76, 783.991, 0.52, 0.60), (2.54, 1046.502, 0.86, 1.0))


def _bell(t, frequency, brightness):
    # Separate decay rates and slight inharmonicity give a struck-bell sound.
    attack = 1 - exp(-t / (0.0035 if brightness > 0.9 else 0.007))
    body = sin(2 * pi * frequency * t) * exp(-t / 0.34)
    air = (0.12 + 0.20 * brightness) * sin(2 * pi * frequency * 2.004 * t + 0.17) * exp(-t / 0.19)
    shine = (0.025 + 0.105 * brightness) * sin(2 * pi * frequency * 3.012 * t + 0.43) * exp(-t / 0.105)
    tick = (0.015 + 0.065 * brightness) * sin(2 * pi * frequency * 4.08 * t + 0.9) * exp(-t / 0.025)
    return attack * (body + air + shine + tick)


def make_bell(path):
    count = int(RATE * DURATION)
    sound = [0.0] * count
    for start, frequency, velocity, brightness in CUES:
        begin = round(start * RATE)
        for i in range(begin, min(count, begin + RATE)):
            sound[i] += velocity * _bell((i - begin) / RATE, frequency, brightness)
    peak = max(abs(sample) for sample in sound)
    scale = 10 ** (-3 / 20) / peak
    samples = array('h')
    for i, sample in enumerate(sound):
        t = i / RATE
        fade = 1.0 if t < 2.89 else max(0.0, cos((t - 2.89) / 0.11 * pi / 2) ** 2)
        samples.append(round(max(-1, min(1, sample * scale * fade)) * 32767))
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), 'wb') as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(RATE)
        output.writeframes(samples.tobytes())
    return path


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--out', required=True)
    print(make_bell(parser.parse_args().out))
