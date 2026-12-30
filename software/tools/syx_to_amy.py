#!/usr/bin/env python3
"""Convert DX7 .syx files into AMY patch strings for AMYboard.

The board can't do this itself: AMY's sysex parser only recognises its own
manufacturer ID (00 03 45), so a Yamaha 43 dump is ignored, and amy/fm.py --
the DX7 -> AMY converter -- needs numpy, dataclasses and typing, none of which
exist under MicroPython. So convert here and ship wire strings instead, which
is exactly what amy/headers.py does to build AMY's own DX7 bank.

    python syx_to_amy.py banks/ -o dx7_bank.py --limit 32
    mpremote resume cp dx7_bank.py :dx7_bank.py

Then in presets.py:

    import dx7_bank
    PRESETS = PRESETS + dx7_bank.PRESETS

Needs numpy and a checkout of https://github.com/shorepine/amy on this machine
(numpy is genuinely used in the envelope and ratio maths, not just the plotting
helpers, so it can't be stubbed out).
"""

import argparse
import ast
import math
import os
import sys

# Default to the amy checkout already on this machine.
DEFAULT_AMY = os.path.join(
    os.path.expanduser("~"),
    "Documents", "Codex", "2026-07-11",
    "juno-6-60-software-features-chatgpt", "work", "amy-src",
)

YAMAHA = 0x43
FMT_VOICE = 0        # single voice dump, 155 unpacked bytes (VCED)
FMT_BANK = 9         # 32-voice bank dump, 32 x 128 packed bytes (VMEM)
VOICE_LEN = 155      # what fm.DX7Patch.from_bytestream() consumes
PACKED_LEN = 128


# ---------------------------------------------------------------- sysex

def sysex_payloads(data):
    """Yield the bytes between each F0 and F7, so a file holding several
    concatenated dumps works as well as one holding a single message."""
    i = 0
    while True:
        start = data.find(b"\xf0", i)
        if start < 0:
            return
        end = data.find(b"\xf7", start + 1)
        if end < 0:
            return
        yield data[start + 1:end]
        i = end + 1


def voices_from_payload(payload):
    """Yield unpacked 155-byte voices from one sysex payload.

    Layout is 43 <sub-status/channel> <format> <size MSB> <size LSB> data...
    checksum, with the F0/F7 already stripped."""
    if len(payload) < 6 or payload[0] != YAMAHA:
        return
    fmt = payload[2]
    body = payload[5:-1]                       # drop the header and the checksum
    if fmt == FMT_VOICE:
        if len(body) >= VOICE_LEN:
            yield bytes(body[:VOICE_LEN])
    elif fmt == FMT_BANK:
        for i in range(0, len(body) - PACKED_LEN + 1, PACKED_LEN):
            yield unpack_voice(body[i:i + PACKED_LEN])


def voices_from_raw(data):
    """Fall back for files saved without the F0/F7 wrapper: guess from length."""
    n = len(data)
    if n and n % PACKED_LEN == 0:
        for i in range(0, n, PACKED_LEN):
            yield unpack_voice(data[i:i + PACKED_LEN])
    elif n and n % 156 == 0:                   # learnfm's stride: 155 + a pad byte
        for i in range(0, n, 156):
            yield bytes(data[i:i + VOICE_LEN])
    elif n and n % VOICE_LEN == 0:
        for i in range(0, n, VOICE_LEN):
            yield bytes(data[i:i + VOICE_LEN])


def unpack_voice(p):
    """Expand a 128-byte packed voice (VMEM) into the 155-byte form (VCED).

    The packed format shares bytes between parameters; everything else is a
    straight copy. Operators are stored OP6 first, which is the order
    fm.DX7Patch.from_bytestream() expects."""
    v = bytearray(VOICE_LEN)
    for op in range(6):
        s = op * 17                            # packed operator
        d = op * 21                            # unpacked operator
        v[d:d + 11] = p[s:s + 11]              # EG rates/levels, break point, L/R depth
        v[d + 11] = p[s + 11] & 0x03           # left curve
        v[d + 12] = (p[s + 11] >> 2) & 0x03    # right curve
        v[d + 13] = p[s + 12] & 0x07           # keyboard rate scaling
        v[d + 20] = (p[s + 12] >> 3) & 0x0f    # detune (7 = centre)
        v[d + 14] = p[s + 13] & 0x03           # amp mod sensitivity
        v[d + 15] = (p[s + 13] >> 2) & 0x07    # key velocity sensitivity
        v[d + 16] = p[s + 14]                  # output level
        v[d + 17] = p[s + 15] & 0x01           # osc mode: 0 ratio, 1 fixed
        v[d + 18] = (p[s + 15] >> 1) & 0x1f    # coarse frequency
        v[d + 19] = p[s + 16]                  # fine frequency
    v[126:135] = p[102:111]                    # pitch EG rates + levels, algorithm
    v[135] = p[111] & 0x07                     # feedback
    v[136] = (p[111] >> 3) & 0x01              # oscillator key sync
    v[137:141] = p[112:116]                    # LFO speed, delay, pitch depth, amp depth
    v[141] = p[116] & 0x01                     # LFO sync
    v[142] = (p[116] >> 1) & 0x07              # LFO waveform
    v[143] = (p[116] >> 4) & 0x07              # pitch mod sensitivity
    v[144] = p[117]                            # transpose
    v[145:155] = p[118:128]                    # name
    return bytes(v)


def voices_in_file(path):
    with open(path, "rb") as f:
        data = f.read()
    found = False
    for payload in sysex_payloads(data):
        for voice in voices_from_payload(payload):
            found = True
            yield voice
    if not found:
        for voice in voices_from_raw(data):
            yield voice


# ---------------------------------------------------------------- conversion

def load_amy(amy_path):
    if amy_path:
        sys.path.insert(0, amy_path)
    try:
        import amy
        from amy import fm
    except ImportError as e:
        sys.exit(
            "could not import amy.fm (%s).\n"
            "Point --amy at a checkout of https://github.com/shorepine/amy "
            "(the directory containing the 'amy' package), and make sure numpy "
            "is installed." % e
        )
    return amy, fm


# fm.py gets several things audibly wrong against Dexed (measured with
# compare_dx7.py). Its engine, MSFA, is the reference for the maths here.

_LOW_LEVELS = (0, 5, 9, 13, 17, 20, 23, 25, 27, 29, 31, 33, 35, 37, 39, 41, 42,
               43, 45, 46)


def _scale_level(level):
    level = min(99, level)
    return level + 28 if level >= 20 else _LOW_LEVELS[level]


def _env_level(level, output_level):
    """EG level as MSFA tracks it, in units of 6 dB."""
    raw = ((_scale_level(level) >> 1) << 6) + (_scale_level(output_level) << 5) - 4256
    return max(16, raw) / 256


def _stage_ms(rate, start, end, output_level):
    """How long one operator envelope stage takes. fm.py's run ~1.7x fast."""
    q = min(63, (min(99, rate) * 41) >> 6)
    speed = (4 + (q & 3)) * 2 ** (8 + (q >> 2)) / 64 * 44100 / 2 ** 24
    a, b = _env_level(start, output_level), _env_level(end, output_level)
    if b <= a:                                  # falling: a straight line in dB
        return (a - b) / speed * 1000
    a = max(a, 1716 / 256)                      # rising: slows as it gets louder
    ms = 0
    while a < b:
        a += (17 - math.floor(a)) * speed / 1000
        ms += 1
    return ms


def _operator_freq(op, note):
    """Ratio, or Hz for a fixed operator, with the DX7's detune. fm.py uses the
    same detune in cents everywhere; on a DX7 it narrows up the keyboard. AMY
    can only hold one ratio, so take the value for middle C."""
    coarse, fine, detune, fixed = op[18], op[19], op[20] - 7, op[17]
    if fixed:
        return 10 ** ((coarse & 3) + fine / 100) * 2 ** (13457 * max(0, detune) / 2 ** 24)
    ratio = ((coarse & 31) or 0.5) * (1 + fine / 100)
    octaves = math.log2(440 * 2 ** ((note - 69) / 12) * ratio)
    return ratio * 2 ** (0.0209 * math.exp(-0.396 * octaves) / 7 * octaves * detune)


def correct_patch(patch, voice):
    """Fix envelope timing, detune and pitch envelope in an fm.AMYPatch.
    Returns the base frequency its ALGO oscillator needs."""
    transpose = voice[144] - 24
    for i, osc in enumerate(patch.oscs):        # OP6 first, in both
        op = voice[i * 21:i * 21 + 21]
        rates, levels = op[:4], op[4:8]
        start = levels[3]
        for k in range(4):
            if k == 3 and levels[2] <= levels[3]:
                # A voice that decays to nothing is usually let go on the way
                # down. AMY's release takes a fixed time from wherever it has
                # got to, so time it from the last level above the final one.
                start = next((x for x in (levels[1], levels[0]) if x > levels[3]), start)
            osc.amp_times[k + 1] = int(_stage_ms(rates[k], start, levels[k], op[16]))
            start = levels[k]
        osc.frequency = float(_operator_freq(op, 60 + transpose))
    # AMY adds the pitch envelope to a log2 frequency but fm.py writes ratios, so
    # "no change" (1.0) plays an octave up. Write octaves, lifted by a constant
    # to stay positive, and take the constant back off the base frequency.
    octaves = [math.log2(x) for x in patch.pitch_levels]
    lift = max(1, math.ceil(1 - min(octaves)))
    patch.pitch_levels = [float(lift + x) for x in octaves]
    return 440 * 2 ** (transpose / 12 - lift)   # and fm.py ignores transpose


def convert(voice, amy, fm, correct=True):
    """One 155-byte voice -> (name, wire string). correct=False gives fm.py's
    own conversion, wrong octave and all, for comparison.

    amy.send() would normally reach for the c_amy module, which isn't built on
    a plain desktop install, so route it into the patch log instead -- the same
    trick amy.start_store_patch() uses."""
    patch = fm.AMYPatch.from_dx7(fm.DX7Patch.from_bytestream(bytearray(voice)))
    base = correct_patch(patch, voice) if correct else None
    saved = amy.override_send
    amy.override_send = lambda m: None
    try:
        amy.log_patch()
        patch.send_to_AMY(reset=False)
        wire = amy.retrieve_patch()
    finally:
        amy.override_send = saved
    if base is not None:
        head, algo, osc0 = wire.partition("v0w")
        if osc0.count("f440,") != 1:
            raise ValueError("unexpected patch format from fm.py")
        # fm.py starts the operators a quarter cycle in. Dexed starts them at
        # zero, which changes the tone whenever a modulator runs at an even
        # multiple of its carrier. Oscillator 1 is the LFO: leave that alone.
        ops, lfo, rest = head.partition("v1w")
        wire = (ops.replace("P0.25", "P0") + lfo + rest + algo
                + osc0.replace("f440,", "f%.6g," % base))
    return clean_name(patch.name), wire


def fix_lfo_wave(voice):
    """Some files hold LFO waveforms 6 or 7, which the DX7 doesn't have and
    fm.py rejects. If the LFO has no pitch or amp depth its waveform can't be
    heard, so swap in a triangle; otherwise leave the voice to be skipped."""
    if voice[142] > 5 and voice[139] == 0 and voice[140] == 0:
        voice = bytearray(voice)
        voice[142] = 0
    return bytes(voice)


def reserved_names(paths):
    """Names already used by other bank modules, so ours can avoid them:
    presets.py saves selections by name, so a clash is ambiguous."""
    names = set()
    for p in paths:
        with open(p, encoding="utf-8") as f:
            tree = ast.parse(f.read())
        for node in ast.walk(tree):
            if isinstance(node, ast.Tuple) and len(node.elts) == 2:
                for e in node.elts:
                    if isinstance(e, ast.Constant) and isinstance(e.value, str):
                        names.add(e.value)
                        break
    return names


def clean_name(name, fallback="Voice"):
    """DX7 names are 10 bytes, space padded, occasionally with junk in them.
    Collapse them to something that fits the 14-char list on the OLED."""
    text = "".join(c if 32 <= ord(c) < 127 else " " for c in name)
    text = " ".join(text.split())
    return text if text else fallback


def unique(name, seen):
    if name not in seen:
        seen.add(name)
        return name
    for n in range(2, 1000):
        candidate = "%s %d" % (name, n)
        if candidate not in seen:
            seen.add(candidate)
            return candidate
    return name


# ---------------------------------------------------------------- output

HEADER = '''\
# %s.py -- generated by syx_to_amy.py, do not edit by hand.
#
# Sources:
%s#
# Each entry is a DX7 voice as an AMY wire string: 8 oscs per voice, where
# osc 0 is the ALGO oscillator, osc 1 the LFO and oscs 2-7 the six operators.
# Import it into a preset list:
#
#     import %s
#     PRESETS = PRESETS + %s.PRESETS

import amy

NUM_VOICES = %d        # 8 oscs per voice, so this is %d of AMY's 180 oscillators


def dx7(wire):
    def load(synth):
        amy.send(synth=synth, num_voices=NUM_VOICES, patch_string=wire)
    return load


BANK = [
'''

FOOTER = ''']

PRESETS = [(name, dx7(wire)) for name, wire in BANK]
'''


def write_bank(out_path, entries, sources, num_voices):
    src_lines = "".join("#   %s\n" % s for s in sources)
    with open(out_path, "w", encoding="ascii", newline="\n") as f:
        module = os.path.splitext(os.path.basename(out_path))[0]
        f.write(HEADER % (module, src_lines, module, module, num_voices, num_voices * 8))
        for name, wire in entries:
            f.write("    (%r,\n     %r),\n" % (name, wire))
        f.write(FOOTER)


# ---------------------------------------------------------------- main

def collect_paths(paths):
    files = []
    for p in paths:
        if os.path.isdir(p):
            for root, _dirs, names in os.walk(p):
                for n in sorted(names):
                    if n.lower().endswith(".syx"):
                        files.append(os.path.join(root, n))
        else:
            files.append(p)
    return files


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="+", help=".syx files, or directories to scan")
    ap.add_argument("-o", "--out", default="dx7_bank.py", help="output module (default: %(default)s)")
    ap.add_argument("--amy", default=DEFAULT_AMY, help="path to the amy checkout")
    ap.add_argument("--voices", type=int, default=4, help="polyphony in the generated loader (default: %(default)s)")
    ap.add_argument("--limit", type=int, default=0, help="stop after N voices (0 = no limit)")
    ap.add_argument("--list", action="store_true", help="just print what was found, write nothing")
    ap.add_argument("--fix-lfo", action="store_true", help="repair invalid LFO waveforms where they are inaudible")
    ap.add_argument("--reserve", nargs="*", default=[], metavar="BANK.py", help="other bank modules whose names to avoid")
    args = ap.parse_args(argv)

    files = collect_paths(args.paths)
    if not files:
        sys.exit("no .syx files found")

    amy, fm = load_amy(args.amy)

    entries = []
    sources = []
    seen = reserved_names(args.reserve)
    for path in files:
        count = 0
        try:
            for voice in voices_in_file(path):
                if args.limit and len(entries) >= args.limit:
                    break
                if args.fix_lfo:
                    voice = fix_lfo_wave(voice)
                try:
                    name, wire = convert(voice, amy, fm)
                except Exception as e:                       # one bad voice shouldn't stop the run
                    print("  skipped a voice in %s: %s: %s" % (path, type(e).__name__, e))
                    continue
                entries.append((unique(name, seen), wire))
                count += 1
        except Exception as e:
            print("  could not read %s: %s: %s" % (path, type(e).__name__, e))
            continue
        print("%-50s %3d voices" % (os.path.basename(path), count))
        if count:
            sources.append(os.path.basename(path))
        if args.limit and len(entries) >= args.limit:
            print("  stopping at --limit %d" % args.limit)
            break

    if not entries:
        sys.exit("no voices converted")

    if args.list:
        for i, (name, wire) in enumerate(entries):
            print("%3d  %-16s %4d chars" % (i, name, len(wire)))
        return

    write_bank(args.out, entries, sources, args.voices)
    size = os.path.getsize(args.out)
    longest = max(len(w) for _n, w in entries)
    print("\nwrote %s: %d voices, %d bytes, longest patch string %d chars"
          % (args.out, len(entries), size, longest))
    if longest >= 1000:
        print("WARNING: AMY's MAX_MESSAGE_LEN is 1024 -- patches near that will be truncated")
    if size > 32768:
        print("NOTE: that's big for MicroPython to import as source. Either cut it down "
              "with --limit, or precompile it:  mpy-cross %s" % args.out)


if __name__ == "__main__":
    main()
