# presets.py -- multi-channel preset browser and tweaker for AMYboard
#
# One encoder drives everything. Turn to scroll, press to choose, hold (~0.5s)
# to step back out to the menu:
#
#     Presets   the bank, loaded onto the channel you are editing
#     Channel   which MIDI channel the other three panes act on
#     Sound     level, filter, amp envelope, pan, glide -- per channel
#     FX        volume, reverb, chorus, echo -- global, AMY mixes these per bus
#
# In Sound and FX, press a row to open it, turn to change the value and press
# again to come back. Holding inside the editor resets that one parameter --
# an effect to its default, a sound parameter to whatever the preset itself
# had, which means reloading the preset.
#
# Everything you change is written to flash a couple of seconds later and comes
# back on the next boot: preset per channel, parameters per channel, effects.
#
# A rising edge on a CV input steps the preset on the current channel, so a gate
# from a modular can walk the bank. Each channel in CHANNELS gets the CC map, so
# cutoff, resonance, the amp envelope and the effects are live per channel.
#
# Install as the autostart sketch:
#     mpremote resume cp presets.py :/user/current/sketch.py
# or try it without installing (it starts its own UI loop when imported):
#     mpremote resume cp presets.py :presets.py
#     mpremote resume exec "import presets"

import amyboard, amy, sequencer, tulip
import gc, sys, math
import dx7_bank, analgset_bank

# ------------------------------------------------------------------ settings

# AMY synth number == MIDI channel, and a new synth has grab_midi_notes set, so
# note-ons on these channels play straight from AMY's C layer with no Python.
CHANNELS     = [6, 7, 8, 9]

# Polyphony is bank.NUM_VOICES now that the loaders live in the bank modules;
# it is there so a bank can read it without importing this file back.

ENC_DIV      = 1        # encoder counts per list step (raise to 2 or 4 if it flies)
ENC_ACCEL    = 6        # spin-to-skim, for banks too long to click through.
ENC_ACCEL_MIN= 4        # Detents landing in one poll measure how fast the knob
                        # is going: the UI polls at a 32nd note, ~15Hz, so a
                        # careful turn lands 1-3 and a deliberate spin 4 or
                        # more. Past ENC_ACCEL_MIN they count ENC_ACCEL each,
                        # which crosses 300 presets in about a second while
                        # leaving ordinary turns exactly one row per click.
                        # ENC_ACCEL = 0 turns it off.
ENC_RETRY    = 32       # loop ticks between re-probes when no encoder is found
ENC_I2C_DELAY= 0.001    # seconds the seesaw gets to answer a read (0 = leave
                        # amyboard's own 0.008 alone). See _fast_seesaw below.
WRAP         = True     # scrolling past either end wraps around
LONG_PRESS   = 8        # loop ticks held to switch panes (~0.5s at 108bpm)

#AUDITION     = (60, 64, 67)   # notes played when a preset loads; () for silent
AUDITION     = ()   # notes played when a preset loads; () for silent
AUDITION_VEL = 0.7
AUDITION_LEN = 12             # 32nd notes to hold the audition chord

GATE_CV      = 1        # cv_in channel used as the "next preset" gate (None = off)
GATE_HI      = 1.0      # volts: fires crossing up through this...
GATE_LO      = 0.5      # ...and re-arms crossing back down through this
GATE_LOADS   = True     # gate advances *and* loads (False = just move the highlight)

REMEMBER     = True     # reload each channel's preset at startup
SAVE_DELAY   = 64       # 32nd notes to settle before writing it to flash

DIAG         = True     # rotate load / I2C errors / faults through the status line
STATUS_HOLD  = 32       # loop ticks each status view is shown (~2s at 108bpm)
GC_EVERY     = 512      # loop ticks between gc.collect() (0 = never)

ROTATE       = 90       # screen rotation: 0/90/180/270, or None to leave the
                        # board's saved setting alone. Only the sh1107 (0x3c)
                        # rotates; the ssd1327 (0x3d) ignores it.

# screen layout (128x128, 8x8 font)
VISIBLE      = 8        # list rows on screen
LINE         = 12       # pixels per row
TOP          = 16       # y of the first list row

# ------------------------------------------------------------------ MIDI CCs
#
# AMY maps CCs natively -- no Python in the path. Each entry is
# 'code,is_log,min,max,offset,template', registered on the MIDI channel that
# matches the synth we send it with. In the template %v is the scaled value,
# %V the same as an int, %i the channel, %n the note number. Scaling is
# linear (min + (max-min)*v/127) or logarithmic, where offset lets a log range
# reach zero.
#
# Mappings live in a global list keyed by (channel, code) that patch loading
# never touches, so registering once at startup covers every preset. Sending a
# code with an empty template removes it; code 255 clears the whole channel.
# We register the same set on every channel in CHANNELS; because %i expands to
# the channel the CC arrived on, one list serves all of them.
#
# This is the set AMYboard's default patch (257) installs on channel 1. Note
# that osc 0 is the output oscillator in both built-in banks (the SILENT sum bus
# in the Juno patches, ALGO in the DX7 ones) and osc 1 is the LFO in both, so
# these are more portable across presets than they look. They land on osc 0 of
# "Rez Bass" too, but "Fat Saw" has two independently filtered oscs, so 74/71
# only sweep the first.

CC_MAP = [
    '74,1,20,8000,0,i%iv0F%v',                      # cutoff, 20Hz-8kHz log
    '71,1,0.5,16,0,i%iv0R%v',                       # resonance, Q 0.5-16
    '7,1,0.001,7,0.1,i%iv0a%v',                     # level
    '73,0,0,1000,0,i%iv0A%v,1,,,,0',                # attack ms
    '75,1,0,2000,50,i%iv0A,1,%v,,,0',               # decay ms
    '79,0,0,1,0,i%iv0A,1,,%v,,0',                   # sustain level
    '72,1,0,8000,50,i%iv0A,1,,,%v,0',               # release ms
    '76,1,0.1,20,0,i%iv1f%v',                       # LFO rate
    '77,1,0,4,0.001,i%iv2f,,,,,%vZi%iv3f,,,,,%v',   # LFO -> pitch depth
    '93,1,0,1,0.1,k%v',                             # chorus level (global)
    '91,1,0,1,0.1,h%v',                             # reverb level (global)
    '94,0,0,2,0,M%v',                               # echo level   (global)
]

# Chorus is per-bus, not per-synth: [level, max_delay, lfo_freq, depth], with
# empty fields left unchanged. These are the Juno modes from amy/juno.py, and
# they are the choices behind the Chorus row in the FX pane. CHORUS_DEFAULT is
# what a board with nothing saved comes up in.
CHORUS_MODES   = (('Off',  '0'),
                  ('I',    '1,,0.5,0.5'),
                  ('II',   '1,,0.83,0.5'),
                  ('I+II', '1,,1,0.08'))
CHORUS_DEFAULT = 2      # II

# AMYboard boots with 'i1K257iv6Z' -- the default patch on synth 1, 6 voices.
# Releasing it frees those voices (skipped if channel 1 is one of ours).
FREE_CHANNEL_1 = True

# Park a silent one-osc synth on every MIDI channel with no preset. AMY tries to
# play notes for channels that have no synth, and enough of them (a MIDI box
# sending everything to every output, say) stalls its MIDI input: measured, notes
# on a loaded channel arrived ~200 ms late or not at all, and were back to normal
# with a silent synth in place. Channels in SILENT_SKIP are left alone; 10 is
# AMY's own drum synth.
SILENT_FILL    = True
SILENT_SKIP    = (10,)

# ------------------------------------------------------------------ parameters
#
# What the encoder can edit once a preset is loaded. Channel parameters go to
# osc 0 of every voice on one synth -- the same target the CC map uses, and for
# the same reason: osc 0 is the output oscillator in both built-in banks.
# Effect parameters are global, because AMY's reverb, chorus and echo are
# per-bus rather than per-synth, so there is one of each to share out.
#
# Each entry is (key, label, kind, lo, hi, default, dp, apply), where kind is
#     'lin'   linear from lo to hi
#     'log'   geometric from lo to hi -- lo must be > 0
#     'enum'  lo is a tuple of (label, value); the stored value is an index
# `key` is what lands in the save file, so renaming one throws away the values
# saved under it. `dp` is decimal places on screen. Labels are at most 9 chars
# and values at most 7, which is the 16 columns the 8x8 font gives us.

PARAM_STEPS = 48        # encoder detents from one end of a range to the other


def _num(v):
    """Compact decimal for a wire string. '%g' is missing from some MicroPython
    builds, and '%f' would send '200.000000' where '200' will do."""
    if v == int(v):
        return '%d' % int(v)
    return '%.3f' % v


def _ch_level(synth, v):   amy.send(synth=synth, osc=0, amp=v)
def _ch_cutoff(synth, v):  amy.send(synth=synth, osc=0, filter_freq=v)
def _ch_reso(synth, v):    amy.send(synth=synth, osc=0, resonance=v)
def _ch_pan(synth, v):     amy.send(synth=synth, osc=0, pan=v)
def _ch_glide(synth, v):   amy.send(synth=synth, portamento=int(v))

# The amplitude envelope is one breakpoint set, laid out as
# '<attack>,1,<decay>,<sustain>,<release>,0'. Empty fields are left as the
# preset had them, so each of these moves one segment and nothing else -- the
# same trick CCs 73/75/79/72 use. A scalar coefficient likewise sets only the
# constant term, so the sends above leave note/velocity/envelope tracking be.
def _ch_attack(synth, v):  amy.send(synth=synth, osc=0, bp0='%s,1,,,,0' % _num(v))
def _ch_decay(synth, v):   amy.send(synth=synth, osc=0, bp0=',1,%s,,,0' % _num(v))
def _ch_sustain(synth, v): amy.send(synth=synth, osc=0, bp0=',1,,%s,,0' % _num(v))
def _ch_release(synth, v): amy.send(synth=synth, osc=0, bp0=',1,,,%s,0' % _num(v))

CH_PARAMS = (
    ('lvl', 'Level',    'log', 0.01,  4.0,    1.0,   2, _ch_level),
    ('cut', 'Cutoff',   'log', 20.0,  8000.0, 2000.0, 0, _ch_cutoff),
    ('res', 'Reso',     'lin', 0.5,   16.0,   1.0,   1, _ch_reso),
    ('atk', 'Attack',   'log', 1.0,   4000.0, 10.0,  0, _ch_attack),
    ('dec', 'Decay',    'log', 5.0,   8000.0, 200.0, 0, _ch_decay),
    ('sus', 'Sustain',  'lin', 0.0,   1.0,    0.7,   2, _ch_sustain),
    ('rel', 'Release',  'log', 5.0,   8000.0, 300.0, 0, _ch_release),
    ('pan', 'Pan',      'lin', 0.0,   1.0,    0.5,   2, _ch_pan),
    ('gld', 'Glide',    'lin', 0.0,   2000.0, 0.0,   0, _ch_glide),
)


def _fx_volume(v):    amy.send(volume=v)
def _fx_reverb(v):    amy.send(reverb='%s,,,' % _num(v))
def _fx_rev_time(v):  amy.send(reverb=',%s,,' % _num(v))
def _fx_chorus(i):    amy.send(chorus=CHORUS_MODES[int(i) % len(CHORUS_MODES)][1])
def _fx_echo(v):      amy.send(echo='%s,,,,' % _num(v))
def _fx_echo_time(v): amy.send(echo=',%s,,,' % _num(v))
def _fx_echo_fb(v):   amy.send(echo=',,,%s,' % _num(v))

# AMY's echo buffer is 743ms and allocated on the first echo message; we never
# touch max_delay_ms, so Echo Time stays inside what is already there.
FX_PARAMS = (
    ('vol', 'Volume',    'lin',  0.0,  2.0,   1.0,  2, _fx_volume),
    ('rvb', 'Reverb',    'lin',  0.0,  1.0,   0.0,  2, _fx_reverb),
    ('rvt', 'Rev Time',  'lin',  0.0,  1.0,   0.85, 2, _fx_rev_time),
    ('cho', 'Chorus',    'enum', CHORUS_MODES, None, CHORUS_DEFAULT, 0, _fx_chorus),
    ('ech', 'Echo',      'lin',  0.0,  1.0,   0.0,  2, _fx_echo),
    ('ecd', 'Echo Time', 'lin',  20.0, 740.0, 250.0, 0, _fx_echo_time),
    ('ecf', 'Echo Fb',   'lin',  0.0,  0.9,   0.4,  2, _fx_echo_fb),
)

P_KEY, P_LABEL, P_KIND, P_LO, P_HI, P_DEF, P_DP, P_APPLY = range(8)

# ------------------------------------------------------------------ presets
#
# Presets live in bank modules, one file each, so a bank can be edited or
# regenerated without touching the UI. A bank exports PRESETS, a list of
# (name, loader); the loader is handed a synth number. Drop a module from
# BANKS to leave it out -- with all of them in, the list is long enough that
# ENC_ACCEL earns its keep.
#
#     custom_bank    your picks, plus the hand-built voices    (edit freely)
#     juno_bank      AMY's 128 Juno-106 patches                (generated)
#     dx7rom_bank    AMY's 128 ROM DX7 patches                 (generated)
#     extras_bank    pianos and drum kits                      (generated)
#     dx7_bank       your .syx voices, as wire strings         (generated)
#     analgset_bank  ANALGSET.SYX, for comparing with Dexed    (generated)
#
# The generated three come from make_banks.py, which reads the names out of
# AMY's patches.h; dx7_bank.py comes from syx_to_amy.py. custom_bank is first
# so its short names stay at the top of the list -- and because the save file
# keys on names, which is what makes an existing selection survive all this.

import bank
import custom_bank, juno_bank, dx7rom_bank, extras_bank

BANKS = (custom_bank, juno_bank, dx7rom_bank, extras_bank, dx7_bank,
         analgset_bank)

PRESETS = []
for _b in BANKS:
    PRESETS = PRESETS + _b.PRESETS

# The save file stores the selection by name, so two presets sharing one would
# be ambiguous on restore. make_banks.py checks its own output for this; this
# catches a clash introduced by hand in custom_bank.py.
_seen = {}
for _i in range(len(PRESETS)):
    _n = PRESETS[_i][0]
    if _n in _seen:
        print("presets: duplicate name %r at %d and %d -- saves will be "
              "ambiguous" % (_n, _seen[_n], _i))
    _seen[_n] = _i
del _seen

# encoder LED colour per channel, cycled
_LED = ((40, 0, 0), (0, 40, 0), (0, 0, 40), (30, 30, 0), (30, 0, 30), (0, 30, 30))

# ------------------------------------------------------------------ hardware

def _apply_rotation():
    """Rotate the panel before we resolve it, since this rebuilds
    amyboard.display. set_display_rotation() also saves the value under user/,
    so init_display() re-applies it at every boot -- hence the no-op when it
    already matches, rather than rewriting flash on each start."""
    if ROTATE is None:
        return
    try:
        if hasattr(amyboard, 'display_rotation') and amyboard.display_rotation() == ROTATE:
            return
        if hasattr(amyboard, 'set_display_rotation'):
            amyboard.set_display_rotation(ROTATE)
        else:
            amyboard.init_display(ROTATE)      # older firmware: applies, doesn't persist
    except Exception as e:
        print("presets: could not rotate display (%s: %s)" % (type(e).__name__, e))


_apply_rotation()

# amyboard.display is a Display wrapper on current firmware, but older builds
# assign the raw sh1107/ssd1327 driver instead, so resolve both: PANEL is what
# we call show() on, DRAW is what we draw into.
PANEL = getattr(amyboard, 'display', None)
if PANEL is not None and hasattr(PANEL, 'available') and not PANEL.available:
    PANEL = None                          # wrapper present but no panel attached
DRAW = getattr(PANEL, 'framebuf', None)   # raw ssd1327 keeps its framebuf here
if DRAW is None:
    DRAW = PANEL                          # Display wrapper and sh1107 draw directly
if PANEL is None:
    print("presets: no display found; encoder and CV still work")

def _fast_seesaw():
    """Shrink the turnaround delay amyboard waits after a seesaw register write.

    read_encoder() and read_buttons() each sleep 8 ms between the write and the
    read, so polling position + button costs about 20 ms. That is a third of
    our 67 ms tick spent parked in vTaskDelay, with the redraw, the gate tick
    and the knob itself all queued behind it -- and it is fifteen bursts a
    second of extra traffic on the bus the display shares, which is the sort
    of contention that produces the one-off NACK _SEESAW_MISSING turns into a
    dead knob.

    Measured on this hardware: position reads are exact and error-free at 1 ms
    over hundreds of tries and the button bit does not budge, while 0.5 ms
    starts throwing OSError. 1 ms keeps a 2x margin and takes the poll to
    about 4 ms.

    amyboard outlives a sketch restart, so this has to be idempotent -- without
    the flag the wrappers would stack another layer on every reload.
    """
    if not ENC_I2C_DELAY or getattr(amyboard, '_presets_fast_seesaw', False):
        return
    if not (hasattr(amyboard, 'read_encoder') and hasattr(amyboard, 'read_buttons')):
        return                        # a port without the seesaw helpers
    state = {'ok': True}

    def wrap(fn):
        def call(*a, **kw):
            # Older firmware may not take the kwarg; find out once, by asking.
            if state['ok'] and 'delay' not in kw:
                try:
                    return fn(*a, delay=ENC_I2C_DELAY, **kw)
                except TypeError:
                    state['ok'] = False
            return fn(*a, **kw)
        return call

    amyboard.read_encoder = wrap(amyboard.read_encoder)
    amyboard.read_buttons = wrap(amyboard.read_buttons)
    amyboard._presets_fast_seesaw = True


_fast_seesaw()          # before the probe below: Encoder.__init__ reads too.

# The seesaw probe can lose a race with a sketch restart and hand back an
# encoder object reporting nothing attached -- E.encoders == 0, so every read
# is silently ignored and the knob looks dead until the next hard reset.
# _poll_encoder() re-asks every ENC_RETRY ticks until one turns up.
try:
    E = amyboard.encoder()
except Exception as e:
    print("presets: no encoder yet (%s: %s)" % (type(e).__name__, e))
    E = None
if E is None or not E.encoders:
    print("presets: no encoder at startup, will keep looking")

# The other way the knob dies, and the one that survives a sketch restart.
# amyboard's seesaw helpers catch OSError and park the offending address in
# this set -- read_encoder() and read_buttons() then short-circuit to 0 and
# False for the rest of the session, and nothing ever takes the address back
# out. One NACK on a shared bus is enough. Nothing raises, E.encoders stays 1,
# so neither the try/except in _poll_encoder nor the re-probe above can see
# it: the knob is simply numb while MIDI and audio carry on. Re-probing alone
# doesn't help either, because a fresh Encoder snapshots its offset through
# the same short-circuit and is born just as numb. Clearing the set is the
# part that actually recovers. getattr in case a firmware drops the name.
_SEESAW_MISSING = getattr(amyboard, '_seesaw_missing', None)

# ------------------------------------------------------------------ state

PANE_PRESET  = 0    # the preset list for the channel we are editing
PANE_CHANNEL = 1    # the channel list, to change which channel that is
PANE_MENU    = 2    # the root menu, one hold away from anywhere
PANE_SOUND   = 3    # per-channel parameters
PANE_FX      = 4    # global effects
PANE_EDIT    = 5    # turning a single parameter
PANES        = 6

# What the menu offers, and which pane each row opens.
MENU = (("Presets", PANE_PRESET),
        ("Channel", PANE_CHANNEL),
        ("Sound",   PANE_SOUND),
        ("FX",      PANE_FX))

_pane = PANE_PRESET
_sel = [0] * PANES  # highlighted row, per pane
_top = [0] * PANES  # first visible row, per pane
_chan = 0           # index into CHANNELS: the channel the preset pane edits
_loaded = [-1] * len(CHANNELS)   # preset index loaded on each channel, -1 = none
_dirty = True       # screen needs a redraw
_status = ''
_enc_raw = 0
_enc_accum = 0
_btn = False
_held = 0           # loop ticks the button has been down
_long_done = False  # the long-press action already fired for this hold
_gate_high = False
_aud_left = 0
_aud_synth = None   # channel the audition notes went to
_saved = None       # copy of _loaded as last written to flash
_save_left = 0      # loop ticks until the pending save is committed
_enc_retry = 0      # ticks since we last went looking for a missing encoder
_beat = 0           # loop() calls; a frozen counter means the callback died
_errors = 0
_last_error = ''

# Parameter values. A channel key that isn't here has never been touched, and
# is left exactly as the preset set it -- we can't read values back out of AMY,
# so there is nothing honest to show for one and no reason to overwrite it.
# Effects are different: they're global and always live, so every key is
# present from startup, either restored or at its default.
_chan_vals = [{} for _c in range(len(CHANNELS))]
_fx_vals = {}
_edit_from = PANE_SOUND   # which list the editor was opened from
_edit_i = 0               # row in that list

# ------------------------------------------------------------------ diagnostics

def _note_error(where, e):
    """Record a fault so it shows on screen even with no console attached.

    Only the first few get printed: _gate_tick runs ~86 times a second, so a
    persistent fault there would otherwise bury the console in tracebacks."""
    global _errors, _last_error, _dirty
    _errors += 1
    _last_error = "%s %s" % (where, type(e).__name__)
    _dirty = True
    if _errors <= 5:
        print("presets: %s: %s: %s" % (where, type(e).__name__, e))
        try:
            sys.print_exception(e)
        except AttributeError:
            pass


def _i2c_errors():
    try:
        return tulip.i2c_bg_errors()
    except Exception:
        return 0


def _render_load():
    try:
        return tulip.amy_render_load()
    except Exception:
        return 0.0


def status():
    """Print a diagnostic snapshot. From a host:

        mpremote resume exec "import presets; presets.status()"

    A _beat that doesn't move between two calls means loop() has stopped. One
    that does move while the board is silent means AMY was reset underneath us
    -- most likely by the overload failsafe, which also bleeps.
    """
    print("beat      ", _beat, "errors", _errors, _last_error)
    for c in range(len(CHANNELS)):
        print("  ch %-3d %s%s" % (CHANNELS[c],
                                  PRESETS[_loaded[c]][0] if _loaded[c] >= 0 else "-",
                                  "   <- current" if c == _chan else ""))
    for c in range(len(CHANNELS)):
        if _chan_vals[c]:
            print("  ch %-3d %s" % (CHANNELS[c],
                  " ".join("%s=%s" % (p[P_KEY], _num(_chan_vals[c][p[P_KEY]]))
                           for p in CH_PARAMS if p[P_KEY] in _chan_vals[c])))
    print("fx        ", " ".join("%s=%s" % (p[P_LABEL], _param_text(PANE_FX, i))
                                 for i, p in enumerate(FX_PARAMS)))
    print("heap      ", gc.mem_free())
    print("amy load  ", "%.2f" % _render_load())
    try:
        print("i2c bg    ", tulip.i2c_bg_pending(), "errors", _i2c_errors())
    except Exception:
        print("i2c bg     unavailable")
    print("gate      ", _gate_high,
          amyboard.cv_in(GATE_CV) if GATE_CV is not None else "-")
    print("seqs      ", "ui", getattr(amyboard, '_presets_ui_seq', None),
          "gate", getattr(amyboard, '_presets_gate_seq', None),
          "sketch", getattr(amyboard, '_sketch_seq', None))
    print("hardware  ", PANEL, E.type if E is not None else None)

# ------------------------------------------------------------------ persistence

def _state_path():
    # run_sketch() cds to /user/current, so anchor this rather than using a
    # relative path -- same place amyboard keeps display_rotate.
    return tulip.root_dir() + 'user/preset_last'


def _restore():
    """Read the last save, returning {channel index: preset index} and filling
    _chan_vals / _fx_vals on the way.

    One item per line, in one of three shapes:
        <channel> <preset name>       a preset
        s <channel> <key> <value>     a channel parameter
        g <key> <value>               an effect parameter
    Presets are stored by name rather than index, so editing PRESETS or
    regenerating dx7_bank.py can't leave a stale number pointing at some
    unrelated sound. Anything unrecognised -- a name, a channel no longer in
    CHANNELS, a key renamed since -- is dropped rather than guessed at, which
    is also what lets an older preset-only file still load."""
    out = {}
    if not REMEMBER:
        return out
    try:
        text = open(_state_path()).read()
    except Exception:
        return out
    by_name = {}
    for i in range(len(PRESETS)):
        by_name[PRESETS[i][0]] = i
    ch_keys = [p[P_KEY] for p in CH_PARAMS]
    fx_keys = [p[P_KEY] for p in FX_PARAMS]
    for line in text.split('\n'):
        line = line.strip()
        parts = line.split(' ')
        if len(parts) < 2:
            continue
        try:
            if parts[0] == 's' and len(parts) == 4:
                ch = int(parts[1])
                if ch in CHANNELS and parts[2] in ch_keys:
                    _chan_vals[CHANNELS.index(ch)][parts[2]] = float(parts[3])
            elif parts[0] == 'g' and len(parts) == 3:
                if parts[1] in fx_keys:
                    _fx_vals[parts[1]] = float(parts[2])
            else:
                # '<channel> <preset name>'; the name may contain spaces.
                ch = int(parts[0])
                name = line.split(' ', 1)[1]
                if ch in CHANNELS and name in by_name:
                    out[CHANNELS.index(ch)] = by_name[name]
        except ValueError:
            continue
    return out


def _save():
    global _saved
    _saved = list(_loaded)   # set first: on a read-only fs, don't retry every cycle
    try:
        with open(_state_path(), 'w') as f:
            for c in range(len(CHANNELS)):
                if _loaded[c] >= 0:
                    f.write('%d %s\n' % (CHANNELS[c], PRESETS[_loaded[c]][0]))
            for c in range(len(CHANNELS)):
                for p in CH_PARAMS:
                    v = _chan_vals[c].get(p[P_KEY], None)
                    if v is not None:
                        f.write('s %d %s %s\n' % (CHANNELS[c], p[P_KEY], _num(v)))
            for p in FX_PARAMS:
                v = _fx_vals.get(p[P_KEY], None)
                if v is not None:
                    f.write('g %s %s\n' % (p[P_KEY], _num(v)))
    except Exception as e:
        print("presets: could not save settings (%s: %s)" % (type(e).__name__, e))


def _touch_save():
    """Ask for a save a moment from now. Deferred because a gate walking the
    bank, or a knob being swept, would otherwise hammer flash -- and both of
    those arrive on the fast callbacks."""
    global _save_left
    if REMEMBER:
        _save_left = SAVE_DELAY

# ------------------------------------------------------------------ actions

def _pane_len(pane):
    if pane == PANE_PRESET:
        return len(PRESETS)
    if pane == PANE_CHANNEL:
        return len(CHANNELS)
    if pane == PANE_MENU:
        return len(MENU)
    if pane == PANE_SOUND:
        return len(CH_PARAMS)
    if pane == PANE_FX:
        return len(FX_PARAMS)
    return 1            # PANE_EDIT: one thing on screen, and the knob edits it


def _set_sel(pane, value):
    """Move a pane's highlight to an absolute row, scrolling its window."""
    global _dirty
    n = _pane_len(pane)
    value %= n
    _sel[pane] = value
    if value < _top[pane]:
        _top[pane] = value
    elif value >= _top[pane] + VISIBLE:
        _top[pane] = value - VISIBLE + 1
    limit = n - VISIBLE
    if limit < 0:
        limit = 0
    if _top[pane] > limit:
        _top[pane] = limit
    _dirty = True


def select(delta):
    """Move the active pane's highlight by delta rows.

    Enough detents landing in one poll means the knob is being spun, so with
    ENC_ACCEL set they count for more -- otherwise 300-odd presets is a lot of
    clicking. Anything short of a spin is one row per click."""
    if ENC_ACCEL and (delta >= ENC_ACCEL_MIN or delta <= -ENC_ACCEL_MIN):
        delta = delta * ENC_ACCEL
    n = _pane_len(_pane)
    v = _sel[_pane] + delta
    if not WRAP:
        if v < 0:
            v = 0
        elif v >= n:
            v = n - 1
    _set_sel(_pane, v)


def set_channel(c):
    """Make CHANNELS[c] the channel the preset pane edits."""
    global _chan, _dirty
    _chan = c % len(CHANNELS)
    if _loaded[_chan] >= 0:
        _set_sel(PANE_PRESET, _loaded[_chan])   # follow what's playing there
    if E is not None and E.leds:
        r, g, b = _LED[_chan % len(_LED)]
        E.led(0, r, g, b)
    _dirty = True


def _param_table(pane):
    return CH_PARAMS if pane == PANE_SOUND else FX_PARAMS


def _param_store(pane):
    return _chan_vals[_chan] if pane == PANE_SOUND else _fx_vals


def _param_value(pane, i):
    """The stored value, or None for a channel parameter nobody has touched."""
    return _param_store(pane).get(_param_table(pane)[i][P_KEY], None)


def _param_text(pane, i):
    p = _param_table(pane)[i]
    v = _param_value(pane, i)
    if v is None:
        return '--'                       # still whatever the preset set
    if p[P_KIND] == 'enum':
        return p[P_LO][int(v) % len(p[P_LO])][0]
    if p[P_DP] == 0:
        return '%d' % int(v + 0.5)
    return ('%%.%df' % p[P_DP]) % v       # MicroPython has no '%.*f'


def _to_t(p, v):
    """Value -> 0..1 position along the range, for the editor's bar."""
    if p[P_KIND] == 'log':
        return math.log(v / p[P_LO]) / math.log(p[P_HI] / p[P_LO])
    span = p[P_HI] - p[P_LO]
    return (v - p[P_LO]) / span if span else 0.0


def _from_t(p, t):
    if t < 0:
        t = 0.0
    elif t > 1:
        t = 1.0
    if p[P_KIND] == 'log':
        return p[P_LO] * (p[P_HI] / p[P_LO]) ** t
    return p[P_LO] + (p[P_HI] - p[P_LO]) * t


def set_param(pane, i, value, send=True):
    """Store one parameter and push it at AMY."""
    p = _param_table(pane)[i]
    _param_store(pane)[p[P_KEY]] = value
    if send:
        try:
            if pane == PANE_SOUND:
                p[P_APPLY](CHANNELS[_chan], value)
            else:
                p[P_APPLY](value)
        except Exception as e:
            _note_error('param', e)
    _touch_save()


def _nudge(steps):
    """Encoder movement with the editor open."""
    global _dirty
    p = _param_table(_edit_from)[_edit_i]
    v = _param_value(_edit_from, _edit_i)
    if p[P_KIND] == 'enum':
        v = (int(p[P_DEF] if v is None else v) + steps) % len(p[P_LO])
    elif v is None:
        # Nothing to move from, so the first detent lands on the default. It
        # will jump away from whatever the preset had -- unavoidable, since
        # AMY has no way to read a coefficient back.
        v = p[P_DEF]
    else:
        v = _from_t(p, _to_t(p, v) + float(steps) / PARAM_STEPS)
    set_param(_edit_from, _edit_i, v)
    _dirty = True


def _reset_param():
    """Hold in the editor: an effect goes back to its default; a channel
    parameter goes back to the preset's own value, which means reloading the
    preset, since that value only exists inside the patch."""
    global _dirty
    p = _param_table(_edit_from)[_edit_i]
    if _edit_from == PANE_SOUND:
        _param_store(_edit_from).pop(p[P_KEY], None)
        _touch_save()
        if _loaded[_chan] >= 0:
            load(_loaded[_chan], audition=False)
    else:
        set_param(_edit_from, _edit_i, p[P_DEF])
    _dirty = True


def _clear_midi_maps(synth):
    """Drop the MIDI mappings the last patch left on this channel.

    Mappings live in a global list keyed by (channel, type, code) that loading
    another patch does not touch -- handy for CCs, which is why we register
    ours once at startup, and a trap for everything else. The drum kits at
    384-390 and the MIDI drum patches install 38-42 note->sample mappings, and
    patch 257 installs 12 CCs; without this, a kit you audition keeps answering
    notes underneath every preset you pick afterwards, so playing a tune gets
    you a drum machine as well. A bare code 255 clears one type on one channel.
    """
    amy.send(synth=synth, midi_note_cmd='255')
    amy.send(synth=synth, midi_cc='255')


def _register_ccs(synth):
    for cc in CC_MAP:
        amy.send(synth=synth, midi_cc=cc)   # one per message: 'ic' swallows the rest


def _silence_channel(synth):
    """Give an unused channel a synth that swallows its notes. The CC maps go
    too, since they'd be tweaking nothing; load() registers them again."""
    _clear_midi_maps(synth)
    amy.send(synth=synth, num_voices=0)
    amy.send(synth=synth, num_voices=1, oscs_per_voice=1)
    amy.send(synth=synth, osc=0, wave=amy.SILENT, amp=0)


def _apply_channel(chan):
    """Re-send one channel's parameters. Loading a preset replaces the whole
    patch, so anything the knob has changed has to go back on top of it."""
    store = _chan_vals[chan]
    for p in CH_PARAMS:
        if p[P_KEY] in store:
            try:
                p[P_APPLY](CHANNELS[chan], store[p[P_KEY]])
            except Exception as e:
                _note_error('apply', e)


def _apply_fx():
    """Send every effect parameter. Unlike the channel ones these always have
    a value, so this is also what puts chorus II on at boot."""
    for p in FX_PARAMS:
        try:
            p[P_APPLY](_fx_vals.get(p[P_KEY], p[P_DEF]))
        except Exception as e:
            _note_error('fx', e)


def load(i=None, audition=True, chan=None):
    """Load preset i (default: the highlighted one) onto a channel."""
    global _aud_left, _aud_synth, _dirty
    if i is None:
        i = _sel[PANE_PRESET]
    i %= len(PRESETS)
    if chan is None:
        chan = _chan
    chan %= len(CHANNELS)
    synth = CHANNELS[chan]
    if chan == _chan:
        _set_sel(PANE_PRESET, i)          # keep the highlight on what's playing
    name, loader = PRESETS[i]
    amy.send(synth=synth, vel=0)          # release anything still sounding there
    _clear_midi_maps(synth)               # ...and whatever the last patch mapped
    loader(synth)
    # After the loader, so a drum kit gets to install its own note map and our
    # CCs still win over the set patch 257 brings with it.
    _register_ccs(synth)
    _loaded[chan] = i
    _apply_channel(chan)          # the patch just overwrote everything we'd set
    _dirty = True
    if _loaded != _saved:
        _touch_save()
    if audition and AUDITION:
        for n in AUDITION:
            amy.send(synth=synth, note=n, vel=AUDITION_VEL)
        _aud_left = AUDITION_LEN
        _aud_synth = synth
    return name


def _go(pane):
    global _pane, _dirty
    if pane == PANE_CHANNEL:
        _set_sel(PANE_CHANNEL, _chan)     # open on the channel we're editing
    _pane = pane
    _dirty = True


def _back():
    """Long press outside the editor: step out to the menu, with the row we
    came from already highlighted so a second press walks straight back in."""
    if _pane == PANE_MENU:
        _go(PANE_PRESET)
        return
    for i in range(len(MENU)):
        if MENU[i][1] == _pane:
            _set_sel(PANE_MENU, i)
            break
    _go(PANE_MENU)


def _commit():
    """Short press: act on whatever is highlighted."""
    global _edit_from, _edit_i
    if _pane == PANE_MENU:
        _go(MENU[_sel[PANE_MENU]][1])
    elif _pane == PANE_CHANNEL:
        set_channel(_sel[PANE_CHANNEL])
        _go(PANE_PRESET)
    elif _pane == PANE_SOUND or _pane == PANE_FX:
        _edit_from = _pane
        _edit_i = _sel[_pane]
        _go(PANE_EDIT)
    elif _pane == PANE_EDIT:
        _go(_edit_from)
    else:
        load()

# ------------------------------------------------------------------ polling

def _poll_encoder():
    global _enc_raw, _enc_accum, _btn, _held, _long_done, E, _enc_retry
    if _SEESAW_MISSING:
        # A transient bus error has poisoned amyboard's blacklist (see above).
        # Forgive it and drop the encoder so the branch below re-probes: about
        # two seconds of dead knob rather than the rest of the session.
        _SEESAW_MISSING.clear()
        E = None
        _enc_retry = 0
        _note_error('encoder', OSError('seesaw i2c'))
    if E is None or not E.encoders:
        _enc_retry += 1
        if _enc_retry >= ENC_RETRY:
            _enc_retry = 0
            try:
                found = amyboard.encoder()
            except Exception:
                return                    # nothing on the bus; try again later
            if found is not None and found.encoders:
                E = found
                _enc_raw = E.read(0)      # adopt its position, don't jump
                _enc_accum = 0            # ...and drop any half-step from before
                if E.leds:
                    r, g, b = _LED[_chan % len(_LED)]
                    E.led(0, r, g, b)
                print("presets: encoder found (%s)" % E.type)
        return
    try:
        raw = E.read(0)
        pressed = E.button(0)
    except Exception:
        return                            # transient I2C hiccup; try again next tick
    if raw != _enc_raw:
        _enc_accum += raw - _enc_raw
        _enc_raw = raw
        if _enc_accum >= ENC_DIV or _enc_accum <= -ENC_DIV:
            sign = 1 if _enc_accum > 0 else -1
            steps = sign * (abs(_enc_accum) // ENC_DIV)
            _enc_accum -= steps * ENC_DIV
            if _pane == PANE_EDIT:
                _nudge(steps)
            else:
                select(steps)
    # Long press fires the moment the threshold is crossed, so the pane changes
    # while you're still holding; the short press has to wait for the release,
    # since until then we don't know which one it is.
    if pressed:
        _held += 1
        if not _long_done and _held >= LONG_PRESS:
            _long_done = True
            if _pane == PANE_EDIT:
                _reset_param()    # the editor is a leaf, so the hold is free
            else:
                _back()
    else:
        if _btn and not _long_done:
            _commit()
        _held = 0
        _long_done = False
    _btn = pressed


def _gate_tick(tick):
    """Runs every sequencer tick (~10ms) so short gates aren't missed.

    cv_in() reads a value cached by the firmware's CV task (refreshed once per
    audio block, ~5.8ms), so this is just a float compare -- no I2C.
    """
    global _gate_high
    try:
        v = amyboard.cv_in(GATE_CV)
        if not _gate_high:
            if v > GATE_HI:
                _gate_high = True
                # Always step the preset list, whichever pane is on screen.
                nxt = _sel[PANE_PRESET] + 1
                _set_sel(PANE_PRESET, nxt)
                if GATE_LOADS:
                    load(nxt)
        elif v < GATE_LO:
            _gate_high = False
    except Exception as e:
        _note_error('gate', e)

# ------------------------------------------------------------------ screen

def _status_text():
    """The bottom line, rotating between views every STATUS_HOLD ticks.

    The rotation is itself the heartbeat -- if the line stops changing, loop()
    has stopped being called. The counter is _beat scaled down to the view rate
    so the string doesn't change (and force a redraw) on every single tick."""
    if GATE_CV is None:
        cur = _loaded[_chan]
        live = PRESETS[cur][0] if cur >= 0 else "no preset"
    else:
        live = "gate %+.1fV %s" % (amyboard.cv_in(GATE_CV), "^" if _gate_high else "_")
    if not DIAG:
        return live
    views = [live, "b%d L%d%% i%d" % (_beat // STATUS_HOLD,
                                      int(_render_load() * 100), _i2c_errors())]
    if _errors:
        views.append("E%d %s" % (_errors, _last_error))
    return views[(_beat // STATUS_HOLD) % len(views)]


def _header():
    """(inverse, text). Only the preset list gets a plain header; everything
    else is reversed out, so one glance says you are somewhere else."""
    if _pane == PANE_PRESET:
        return (False, "CH%-2d %3d/%d" % (CHANNELS[_chan], _sel[PANE_PRESET] + 1,
                                          len(PRESETS)))
    if _pane == PANE_CHANNEL:
        return (True, "CHANNEL")
    if _pane == PANE_MENU:
        return (True, "MENU")
    if _pane == PANE_SOUND:
        return (True, "CH%d SOUND" % CHANNELS[_chan])
    if _pane == PANE_FX:
        return (True, "EFFECTS")
    if _edit_from == PANE_SOUND:
        return (True, "CH%d SOUND" % CHANNELS[_chan])
    return (True, "EFFECTS")


def _row(pane, i):
    """(marker, text) for one list row. Markers flag what is live: the preset
    playing on this channel, the channel the other panes act on. Parameter rows
    have no marker -- they use all 16 columns for label and value."""
    if pane == PANE_PRESET:
        return (">" if i == _loaded[_chan] else " ", PRESETS[i][0][:14])
    if pane == PANE_CHANNEL:
        name = PRESETS[_loaded[i]][0] if _loaded[i] >= 0 else "-"
        return (">" if i == _chan else " ", ("%d %s" % (CHANNELS[i], name))[:14])
    if pane == PANE_MENU:
        return (" ", MENU[i][0])
    return ("", "%-9s%7s" % (_param_table(pane)[i][P_LABEL], _param_text(pane, i)))


def _draw_edit():
    p = _param_table(_edit_from)[_edit_i]
    v = _param_value(_edit_from, _edit_i)
    text = _param_text(_edit_from, _edit_i)
    DRAW.text(p[P_LABEL], 2, 34, 255)
    DRAW.text(text, 126 - 8 * len(text), 34, 255)
    # A bar for where we are in the range, so a glance says how much travel is
    # left -- worth having when a log range's numbers move very unevenly.
    if v is None:
        t = 0.0
    elif p[P_KIND] == 'enum':
        t = (int(v) % len(p[P_LO]) + 1.0) / len(p[P_LO])
    else:
        t = _to_t(p, v)
        if t < 0:
            t = 0.0
        elif t > 1:
            t = 1.0
    DRAW.rect(2, 50, 124, 10, 255)
    DRAW.fill_rect(4, 52, int(120 * t), 6, 255)
    DRAW.text("press  ok", 2, 76, 255)
    DRAW.text("hold   reset", 2, 88, 255)


def _draw():
    global _dirty, _status
    if PANEL is None:
        return
    st = _status_text()
    if st != _status:
        _status = st
        _dirty = True
    if not _dirty:
        return
    _dirty = False
    DRAW.fill(0)
    inverse, head = _header()
    if inverse:
        DRAW.fill_rect(0, 0, 128, 12, 255)
    DRAW.text(head, 0, 2, 0 if inverse else 255)
    DRAW.hline(0, 12, 128, 255)
    if _pane == PANE_EDIT:
        _draw_edit()
    else:
        n = _pane_len(_pane)
        for row in range(VISIBLE):
            i = _top[_pane] + row
            if i >= n:
                break
            y = TOP + row * LINE
            on = (i == _sel[_pane])
            if on:
                DRAW.fill_rect(0, y - 2, 128, LINE, 255)
            fg = 0 if on else 255
            mark, text = _row(_pane, i)
            if mark:
                DRAW.text(mark, 0, y, fg)
                DRAW.text(text, 10, y, fg)
            else:
                DRAW.text(text, 0, y, fg)
    DRAW.hline(0, 112, 128, 255)
    DRAW.text(_status[:16], 0, 116, 255)
    PANEL.show()

# ------------------------------------------------------------------ main loop

def loop(step=0):
    """Called every 32nd note. UI polling and redraw only -- the gate has its
    own faster callback, so nothing time-critical depends on the tempo here."""
    global _aud_left, _save_left, _beat
    _beat += 1
    # We self-register with tulip.seq_add_callback rather than going through
    # amyboard's _guarded_loop, so nothing else is catching exceptions here.
    try:
        _poll_encoder()
        if _aud_left:
            _aud_left -= 1
            if not _aud_left and _aud_synth is not None:
                amy.send(synth=_aud_synth, vel=0)
        if _save_left:
            _save_left -= 1
            if not _save_left:
                _save()
        if GC_EVERY and _beat % GC_EVERY == 0:
            gc.collect()
        _draw()
    except Exception as e:
        _note_error('loop', e)

# ------------------------------------------------------------------ startup

def _replace_seq(name, seq):
    """Register a TulipSequence on the amyboard module, clearing any previous
    one first -- module globals are wiped when a sketch reloads, but the
    firmware's tick callbacks are not, so they'd otherwise stack up."""
    old = getattr(amyboard, name, None)
    if old is not None:
        try:
            old.clear()
        except Exception:
            pass
    setattr(amyboard, name, seq)


_replace_seq('_presets_gate_seq',
             sequencer.TulipSequence(192, _gate_tick) if GATE_CV is not None else None)

# Clear first: mappings outlive a soft restart, so a kit auditioned before the
# last reload would otherwise still be sitting on the channel.
for _ch in CHANNELS:
    _clear_midi_maps(_ch)
    _register_ccs(_ch)

if FREE_CHANNEL_1 and 1 not in CHANNELS:
    amy.send(synth=1, num_voices=0)

# Restore what each channel had, plus every parameter that was tweaked.
# Channels with nothing saved are left empty rather than filled with a default,
# so we don't spend oscs on silent channels; a first-ever boot just gets preset
# 0 on the first channel.
_restored = _restore()
if not _restored:
    _restored = {0: 0}

# Effects always have a value, so fill in the gaps and send the lot -- this is
# what puts chorus II on at boot. Channel parameters deliberately stay absent
# until touched, and load() lays the touched ones back over each patch.
for _p in FX_PARAMS:
    if _p[P_KEY] not in _fx_vals:
        _fx_vals[_p[P_KEY]] = _p[P_DEF]
_apply_fx()

for _c in range(len(CHANNELS)):
    if _c in _restored:
        load(_restored[_c], audition=False, chan=_c)
if SILENT_FILL:
    for _ch in range(1, 17):
        if _ch in SILENT_SKIP or (_ch == 1 and not FREE_CHANNEL_1):
            continue
        if _ch in CHANNELS and _loaded[CHANNELS.index(_ch)] >= 0:
            continue
        _silence_channel(_ch)
_saved = list(_loaded)      # already on disk, so don't write it straight back
_save_left = 0              # ...and nothing restored counts as a change
set_channel(0)
_draw()

if __name__ != 'sketch':
    # Imported by hand rather than autostarted: only /user/current/sketch.py
    # gets its loop() driven for it, so run our own at the same rate.
    _replace_seq('_presets_ui_seq', sequencer.TulipSequence(32, loop))
    print("presets: %d presets on channels %s. Turn/press to load, hold for the menu."
          % (len(PRESETS), CHANNELS))
