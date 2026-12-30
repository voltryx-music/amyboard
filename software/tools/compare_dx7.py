#!/usr/bin/env python3
"""Record a DX7 voice on Dexed and on the AMYboard, side by side, in one WAV.

    python compare_dx7.py FILE.SYX                  list the voices
    python compare_dx7.py FILE.SYX "MOOG-21 1"      by name
    python compare_dx7.py FILE.SYX 26               or by number

For each test note the WAV holds Dexed, then the board. --layout split puts
them on top of each other instead: Dexed on the left, the board on the right.

Dexed is run as a VST3 plugin, so its window needn't be open. The board has to
be running presets.py, and is recorded through the Tascam Model 12 (inputs 3/4
over ASIO, 48 kHz). The voice goes on a spare MIDI channel with the board's
effects off; both are put back afterwards and nothing is saved to the board.

The voice is converted by syx_to_amy.py, exactly as in the preset banks.
--uncorrected leaves out its fixes to pitch, envelope timing and detune.

Needs: numpy pedalboard sounddevice mpremote, and a current AMY checkout
(--amy, or the AMY_PATH environment variable).
"""

import argparse
import contextlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
import wave

os.environ["SD_ENABLE_ASIO"] = "1"          # must be set before sounddevice loads

import numpy as np

import syx_to_amy

SR = 48000
DEXED = r"C:\Program Files\Common Files\VST3\Dexed.vst3\Contents\x86_64-win\Dexed.vst3"
AMY = os.environ.get("AMY_PATH", syx_to_amy.DEFAULT_AMY)
SYNTH = 16                                  # a channel presets.py keeps silent

# (label, MIDI notes, velocity, seconds held, seconds of tail)
NOTES = (
    ("low C3",       (48,),         100, 2.0, 0.8),
    ("middle C4",    (60,),         100, 1.2, 0.8),
    ("high C5",      (72,),         100, 1.2, 0.8),
    ("soft low C3",  (48,),          50, 1.5, 0.8),
    ("chord",        (48, 55, 60),  100, 2.0, 1.0),
)

# ----------------------------------------------------------------- Dexed

# The plugin ignores voice dumps from this host, so every parameter is set by
# name. Order matches the unpacked 155-byte voice; the number is its maximum.
OP_PARAMS = (
    ("eg_rate1", 99), ("eg_rate2", 99), ("eg_rate3", 99), ("eg_rate4", 99),
    ("eg_level1", 99), ("eg_level2", 99), ("eg_level3", 99), ("eg_level4", 99),
    ("breakpoint", 99), ("l_scale_depth", 99), ("r_scale_depth", 99),
    ("l_key_scale", 3), ("r_key_scale", 3), ("rate_scaling", 7),
    ("amp_mode_sens", 3), ("key_velocity", 7), ("output_level", 99),
    ("mode", 1), ("frequency_coarse", 31), ("frequency_fine", 99), ("detune", 14),
)
VOICE_PARAMS = (
    ("pitch_eg_rate1", 99), ("pitch_eg_rate2", 99), ("pitch_eg_rate3", 99),
    ("pitch_eg_rate4", 99), ("pitch_eg_level1", 99), ("pitch_eg_level2", 99),
    ("pitch_eg_level3", 99), ("pitch_eg_level4", 99), ("algorithm", 31),
    ("feedback", 7), ("osc_key_sync", 1), ("lfo_rate", 99), ("lfo_delay", 99),
    ("lfo_pm_depth", 99), ("lfo_amp_depth", 99), ("lfo_key_sync", 1),
    ("lfo_waveform", 5), ("pitch_mod_sens", 7), ("transpose", 48),
)


@contextlib.contextmanager
def quiet():
    """Dexed prints a line per parameter from C++, so mute the real stdout."""
    sys.stdout.flush()
    saved, null = os.dup(1), os.open(os.devnull, os.O_WRONLY)
    os.dup2(null, 1)
    try:
        yield
    finally:
        os.dup2(saved, 1)
        os.close(saved)
        os.close(null)


def record_dexed(voice, path):
    from pedalboard import load_plugin
    want = {}
    for op in range(6):                     # stored OP6 first
        for k, (name, top) in enumerate(OP_PARAMS):
            want["op%d_%s" % (6 - op, name)] = min(1.0, voice[op * 21 + k] / top)
    for k, (name, top) in enumerate(VOICE_PARAMS):
        want[name] = min(1.0, voice[126 + k] / top)
    out = []
    with quiet():
        plugin = load_plugin(path)
        for name, value in want.items():
            plugin.parameters[name].raw_value = value
        plugin.process([], 0.6, SR, 2, 512, reset=False)
        wrong = [n for n, v in want.items()
                 if abs(plugin.parameters[n].raw_value - v) > 0.006]
        for _label, notes, vel, hold, tail in NOTES:
            midi = [(bytes([0x90, n, vel]), 0.0) for n in notes]
            midi += [(bytes([0x80, n, 0]), hold) for n in notes]
            out.append(plugin.process(midi, hold + tail, SR, 2, 512, reset=False)[0])
            plugin.process([], 1.5, SR, 2, 512, reset=False)     # let it die away
    if wrong:
        sys.exit("Dexed didn't accept: " + ", ".join(wrong))
    return out

# ----------------------------------------------------------------- board

BOARD = '''
import sys, time, amy
p = sys.modules['presets']
S, WIRE, NOTES = %(synth)d, %(wire)r, %(notes)r
try:
    amy.send(reverb='0,,,'); p._fx_chorus(0); amy.send(echo='0,,,,')
    amy.send(synth=S, num_voices=0)
    amy.send(synth=S, num_voices=1, oscs_per_voice=1)
    amy.send(synth=S, osc=0, wave=amy.SINE)
    time.sleep_ms(800)
    t0 = time.ticks_ms()                    # sync beep: finds us in the recording
    amy.send(synth=S, note=84, vel=1); time.sleep_ms(100)
    amy.send(synth=S, note=84, vel=0); time.sleep_ms(400)
    amy.send(synth=S, num_voices=0)
    amy.send(synth=S, num_voices=4, patch_string=WIRE); time.sleep_ms(500)
    starts = []
    for notes, vel, hold, tail in NOTES:
        t = time.ticks_ms(); starts.append(time.ticks_diff(t, t0))
        for n in notes: amy.send(synth=S, note=n, vel=vel / 127)
        time.sleep_ms(hold)
        for n in notes: amy.send(synth=S, note=n, vel=0)
        time.sleep_ms(tail + 1500)
finally:
    p._silence_channel(S); p._apply_fx()
print('STARTS', starts)
'''


def find_port():
    from serial.tools import list_ports
    ports = [p.device for p in list_ports.comports() if p.vid == 0xCAF0]
    if len(ports) != 1:
        sys.exit("found %d AMYboards %s -- pick one with --port" % (len(ports), ports))
    return ports[0]


def record_board(wire, port):
    import sounddevice as sd
    device = next((i for i, d in enumerate(sd.query_devices())
                   if d["name"].startswith("Model Mixer ASIO")), None)
    if device is None:
        sys.exit("can't see the Tascam's ASIO driver -- is the Model 12 on?")
    notes = [(n, v, int(h * 1000), int(t * 1000)) for _l, n, v, h, t in NOTES]
    code = BOARD % {"synth": SYNTH, "wire": wire, "notes": notes}
    blocks, problems = [], []

    def callback(data, frames, when, status):
        blocks.append(data[:, 2:4].astype(np.float32) / 2 ** 31)
        if status:
            problems.append(str(status))

    with tempfile.TemporaryDirectory() as tmp:
        script = os.path.join(tmp, "board.py")
        with open(script, "w") as f:
            f.write(code)
        with sd.InputStream(device=device, channels=12, samplerate=SR,
                            dtype="int32", callback=callback):
            time.sleep(0.5)
            run = subprocess.run(
                [sys.executable, "-m", "mpremote", "connect", port, "resume", "run", script],
                capture_output=True, text=True, timeout=90)
            time.sleep(0.3)
    found = re.search(r"STARTS (\[.*?\])", run.stdout)
    if not found:
        sys.exit("the board script failed:\n" + run.stdout + run.stderr)
    if problems:
        print("warning: the recording dropped audio (%s)" % problems[0])
    audio = np.concatenate(blocks).mean(1)

    # The beep is C6, 1046.5 Hz, and is the first time that pitch appears.
    hop = 240
    n = len(audio) // hop - 4
    osc = np.exp(-2j * np.pi * 1046.5 * np.arange(hop * 4) / SR) * np.hanning(hop * 4)
    tone = np.array([abs((audio[i * hop:i * hop + hop * 4] * osc).sum()) for i in range(n)])
    first = tone[:n // 2] if n > 1 else tone
    floor = np.median(tone[:60]) + 1e-9
    limit = max(floor * 20, 0.05)
    if not (first > limit).any():
        sys.exit("didn't hear the board -- check it's on Model 12 inputs 3/4 and turned up")
    k = int(np.argmax(first > limit))
    peak = tone[k:k + 20].max()
    beep = (k + int(np.argmax(tone[k:k + 20] > peak / 2))) * hop + hop * 2
    out = []
    for ms, (_l, _n, _v, hold, tail) in zip(json.loads(found[1]), NOTES):
        s = beep + int(ms * SR / 1000)
        out.append(audio[s:s + int((hold + tail) * SR)])
    return out

# ----------------------------------------------------------------- output

def rms(x):
    return float(np.sqrt(np.mean(np.square(x)))) + 1e-9


def fade(x):
    """Short fades so cutting between the two doesn't click."""
    x = x.copy()
    n = SR // 200
    x[:n] *= np.linspace(0, 1, n)
    x[-n * 4:] *= np.linspace(1, 0, n * 4)
    return x


def write_wav(path, stereo):
    stereo = stereo * (0.89 / max(np.abs(stereo).max(), 1e-9))
    with wave.open(path, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((stereo * 32767).astype("<i2").tobytes())


def build(dexed, board, layout):
    parts, cues, t = [], [], 0.0

    def add(cue, left, right):
        nonlocal t
        cues.append((t, cue))
        both = np.stack([left, right], 1)
        parts.extend([both, np.zeros((int(0.35 * SR), 2))])
        t += len(both) / SR + 0.35

    for (label, *_), d, b in zip(NOTES, dexed, board):
        n = min(len(d), len(b))
        d, b = fade(d[:n]), fade(b[:n])
        if layout == "split":
            add(label + ": Dexed left, board right", d, b)
        else:
            add(label + ": Dexed", d, d)
            add(label + ": board", b, b)
    return np.concatenate(parts), cues


def pick(voices, wanted):
    names = [syx_to_amy.clean_name(v[145:].decode("latin1")) for v in voices]
    if wanted and wanted.isdigit() and 1 <= int(wanted) <= len(voices):
        return int(wanted) - 1, names
    key = " ".join((wanted or "").lower().split())
    hits = [i for i, n in enumerate(names) if n.lower() == key]
    hits = hits or [i for i, n in enumerate(names) if key and key in n.lower()]
    if len(hits) == 1:
        return hits[0], names
    if wanted:
        print("%r matches %d voices.\n" % (wanted, len(hits)))
    for i, n in enumerate(names):
        print("%3d  %s" % (i + 1, n))
    sys.exit(1 if wanted else 0)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("syx", help="DX7 .syx file")
    ap.add_argument("voice", nargs="?", help="voice name or number (leave out to list them)")
    ap.add_argument("-o", "--out", help="output .wav (default: comparisons/<file>_<voice>.wav)")
    ap.add_argument("--layout", choices=("alternate", "split"), default="alternate")
    ap.add_argument("--uncorrected", action="store_true",
                    help="use AMY's own conversion, without our fixes")
    ap.add_argument("--port", help="the board's COM port (default: find it)")
    ap.add_argument("--amy", default=AMY, help="AMY checkout (default: %(default)s)")
    ap.add_argument("--dexed", default=DEXED, help="Dexed.vst3 (default: %(default)s)")
    args = ap.parse_args()

    voices = [syx_to_amy.fix_lfo_wave(v) for v in syx_to_amy.voices_in_file(args.syx)]
    if not voices:
        sys.exit("no DX7 voices in " + args.syx)
    index, names = pick(voices, args.voice)
    voice, name = voices[index], names[index]

    amy, fm = syx_to_amy.load_amy(args.amy)
    _name, wire = syx_to_amy.convert(voice, amy, fm, correct=not args.uncorrected)

    print("%s (voice %d)" % (name, index + 1))
    port = args.port or find_port()
    dexed = record_dexed(voice, args.dexed)
    print("recording the board on %s, about 25 seconds..." % port)
    board = record_board(wire, port)

    # One gain for the whole voice, so differences between notes survive.
    gain = rms(np.concatenate(dexed)) / rms(np.concatenate(board))
    board = [b * gain for b in board]
    print("board level against Dexed, after matching the overall volume:")
    for (label, *_), d, b in zip(NOTES, dexed, board):
        print("  %-12s %+5.1f dB" % (label, 20 * math.log10(rms(b) / rms(d))))

    out = args.out
    if not out:
        safe = re.sub(r"[^\w-]+", "_", name).strip("_") or "voice"
        stem = os.path.splitext(os.path.basename(args.syx))[0]
        out = os.path.join("comparisons", "%s_%02d_%s%s%s.wav" % (
            stem, index + 1, safe, "_split" if args.layout == "split" else "",
            "_uncorrected" if args.uncorrected else ""))
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    stereo, cues = build(dexed, board, args.layout)
    write_wav(out, stereo)
    print("\nwrote %s (%.0f s)" % (os.path.abspath(out), len(stereo) / SR))
    for t, cue in cues:
        print("  %5.1f s  %s" % (t, cue))


if __name__ == "__main__":
    main()
