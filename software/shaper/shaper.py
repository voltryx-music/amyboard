# shaper.py -- build your own subtractive voice per MIDI channel on AMYboard
#
# Each channel in CHANNELS is a Juno-style voice you shape from scratch:
#
#     Osc 1, Osc 2   pulse / saw / triangle / sine, level, octave, semi,
#                    detune, pulse width
#     Sub            square or sine, one or two octaves under Osc 1
#     Noise          level
#     Filter         LP24 / LP12 / HP / BP, cutoff, resonance, key tracking,
#                    filter-envelope amount
#     Filter Env     ADSR
#     LFO            wave, rate, delay, and how much it moves pitch, filter, PW
#     Amp Env        ADSR
#     Voice          polyphony (0 = channel off), level, pan, glide
#     FX             volume, reverb, chorus, echo -- global
#
# One encoder: turn to move, press to open a page or start editing a value,
# press again to finish. Hold steps back out of a page; holding while editing
# resets that value to its default. Holding on the main page jumps to the
# next channel. Everything is saved to flash a few seconds after it changes.
#
# Under the hood every voice is the structure AMY's own Juno patches use, six
# oscs per voice:
#     0  SILENT sum bus: amp envelope (bp0), filter + filter envelope (bp1)
#     1  LFO, the mod_source of everything else
#     2  Osc 1 --chained--> 3  Osc 2 --> 4  Sub --> 5  Noise
# Notes on these channels are played by AMY in C, so none of this is in the
# MIDI path. A source at level 0 is skipped by the renderer, so it costs
# nothing; a full voice is about 6% of the render budget, which is why the
# Voice page shows the load and you choose polyphony per channel.
#
# Install as the autostart sketch (with sketch.py from this folder):
#     mpremote resume cp shaper.py :/user/current/shaper.py
#     mpremote resume cp sketch.py :/user/current/sketch.py
# or try it by hand -- it starts its own UI loop when imported:
#     mpremote resume exec "import shaper"

import amyboard, amy, sequencer, tulip
import gc, sys, math
from array import array

# ------------------------------------------------------------------ settings

CHANNELS     = [11, 12, 13, 14]  # MIDI channels you can shape (AMY synth == channel;
                                 # 10 avoided: AMY treats it as the GM drum channel)
START_VOICES = (4, 0, 0, 0)      # polyphony on a first boot; 0 leaves a channel off
MAX_VOICES   = 8                 # per channel. ~6% load per full voice, so mind the total
ROTATE       = 90                # display rotation (sh1107), None to leave it
FREE_CHANNEL_1 = True            # release AMYboard's default patch on channel 1

# Park a silent one-osc synth on every MIDI channel that isn't making sound. AMY
# tries to play notes for channels that have no synth, and enough of them (a MIDI
# box sending everything to every output, say) stalls its MIDI input, so notes on
# the channels in use arrive hundreds of ms late or not at all. Channels in
# SILENT_SKIP are left alone; 10 is AMY's own drum synth.
SILENT_FILL    = True
SILENT_SKIP    = (10,)

ENC_I2C_DELAY= 0.001    # seesaw turnaround (see presets.py _fast_seesaw)
ENC_RETRY    = 32       # loop ticks between re-probes when the encoder is gone
LONG_PRESS   = 8        # loop ticks held to count as a hold (~0.5s)
SAVE_DELAY   = 64       # loop ticks of quiet before writing to flash
GC_EVERY     = 512
LOAD_EVERY   = 32       # loop ticks between load readouts in the header
PARAM_STEPS  = 48       # detents end to end on a continuous value (before accel)

# Clip indicator. On ESP32, AMY halves its output after the soft clipper
# (amy.c: `uintval >>= 1`, "have to drop a bit to stop hard wrapping on esp"),
# so the DAC never sees more than 16383. Soft clipping starts at 29491 >> 1, so
# anything at or above CLIP_AT is being squashed. Each loop tick samples one
# 256-frame block (~6 ms of the ~67 ms between ticks): sustained clipping is
# caught at once, a lone transient may slip through.
CLIP_AT      = 14745
CLIP_HOLD    = 16       # loop ticks 'CLIP' stays up after the last clipped block

# CCs mapped natively by AMY on every active channel. They set the constant
# term only, so the encoder carries on from its own value next time you edit.
CC_MAP = ['74,1,20,12000,0,i%iv0F%v',     # cutoff
          '71,1,0.5,12,0,i%iv0R%v']       # resonance

# screen: 128x128, 8x8 font, 16 columns
LINE = 12
TOP = 16
ROWS = 9

# ------------------------------------------------------------------ the voice

ROOT, LFO, OSC1, OSC2, SUB, NOISE = range(6)
OSCS_PER_VOICE = 6

WAVES     = (('Pulse', 'PLS', amy.PULSE), ('Saw', 'SAW', amy.SAW_DOWN),
             ('Tri', 'TRI', amy.TRIANGLE), ('Sine', 'SIN', amy.SINE))
LFO_WAVES = (('Tri', 'TRI', amy.TRIANGLE), ('Sine', 'SIN', amy.SINE),
             ('Square', 'SQR', amy.PULSE), ('Saw Dn', 'SWD', amy.SAW_DOWN),
             ('Saw Up', 'SWU', amy.SAW_UP))
SUB_WAVES = (('Square', 'SQR', amy.PULSE), ('Sine', 'SIN', amy.SINE))
SUB_OCTS  = (('-1', '-1', -1), ('-2', '-2', -2))
FILTERS   = (('LP24', 'LP24', amy.FILTER_LPF24), ('LP12', 'LP12', amy.FILTER_LPF),
             ('HP', 'HP', amy.FILTER_HPF), ('BP', 'BP', amy.FILTER_BPF),
             ('Off', 'OFF', amy.FILTER_NONE))
CHORUS    = (('Off', 'OFF', '0'), ('I', 'I', '1,,0.5,0.5'),
             ('II', 'II', '1,,0.83,0.5'), ('I+II', 'I+II', '1,,1,0.08'))

# Parameters: (key, label, kind, lo, hi, default, dp, unit, sender)
#   kind  'lin' / 'log' (lo > 0) / 'sq' (fine at the low end) / 'int' / 'enum'
#         for 'enum', lo is the choice tuple and the value is an index
#   sender  which part of the voice to resend when it changes
# Keys are what's saved, so renaming one drops its saved value.
K, LABEL, KIND, LO, HI, DEF, DP, UNIT, SEND = range(9)


def _osc_params(n, wave, level, octave, detune):
    k = 'o%d' % n
    return (
        (k + 'w', 'Wave',    'enum', WAVES, None, wave,  0, '',   'osc'),
        (k + 'l', 'Level',   'lin',  0.0,   1.0,  level, 2, '',   'osc'),
        (k + 'o', 'Octave',  'int',  -3,    2,    octave, 0, '',  'osc'),
        (k + 's', 'Semi',    'int',  -12,   12,   0,     0, '',   'osc'),
        (k + 'd', 'Detune',  'int',  -50,   50,   detune, 0, 'c', 'osc'),
        (k + 'p', 'PW',      'lin',  0.05,  0.95, 0.5,   2, '',   'osc'),
    )


CH_PARAMS = _osc_params(1, 0, 0.6, 0, 0) + _osc_params(2, 1, 0.5, 0, 7) + (
    ('sbl', 'Level',    'lin',  0.0,  1.0,    0.4,  2, '',    'osc'),
    ('sbo', 'Octave',   'enum', SUB_OCTS, None, 0,  0, '',    'osc'),
    ('sbw', 'Wave',     'enum', SUB_WAVES, None, 0, 0, '',    'osc'),
    ('nzl', 'Noise',    'lin',  0.0,  1.0,    0.0,  2, '',    'osc'),
    ('fty', 'Type',     'enum', FILTERS, None, 0,   0, '',    'flt'),
    ('fct', 'Cutoff',   'log',  20.0, 12000.0, 1200.0, 0, 'Hz', 'flt'),
    ('frs', 'Reso',     'lin',  0.7,  10.0,   1.5,  1, '',    'flt'),
    ('fkt', 'Key Trk',  'lin',  0.0,  1.0,    0.5,  2, '',    'flt'),
    ('fen', 'Env Amt',  'lin',  -4.0, 6.0,    2.0,  1, 'oct', 'flt'),
    ('fea', 'Attack',   'sq',   0.0,  4000.0, 5.0,  0, 'ms',  'fenv'),
    ('fed', 'Decay',    'sq',   0.0,  8000.0, 300.0, 0, 'ms', 'fenv'),
    ('fes', 'Sustain',  'lin',  0.0,  1.0,    0.3,  2, '',    'fenv'),
    ('fer', 'Release',  'sq',   0.0,  8000.0, 300.0, 0, 'ms', 'fenv'),
    ('lfw', 'Wave',     'enum', LFO_WAVES, None, 0, 0, '',    'lfo'),
    ('lfr', 'Rate',     'log',  0.05, 30.0,   5.0,  2, 'Hz',  'lfo'),
    ('lfd', 'Delay',    'sq',   0.0,  3000.0, 0.0,  0, 'ms',  'lfo'),
    ('lpt', '>Pitch',   'sq',   0.0,  12.0,   0.0,  2, 'st',  'osc'),
    ('lft', '>Filter',  'sq',   0.0,  4.0,    0.0,  2, 'oct', 'flt'),
    ('lpw', '>PW',      'sq',   0.0,  0.45,   0.0,  2, '',    'osc'),
    ('aea', 'Attack',   'sq',   0.0,  4000.0, 5.0,  0, 'ms',  'amp'),
    ('aed', 'Decay',    'sq',   0.0,  8000.0, 200.0, 0, 'ms', 'amp'),
    ('aes', 'Sustain',  'lin',  0.0,  1.0,    0.8,  2, '',    'amp'),
    ('aer', 'Release',  'sq',   0.0,  8000.0, 300.0, 0, 'ms', 'amp'),
    ('vno', 'Voices',   'int',  0,    MAX_VOICES, 4, 0, '',   'build'),
    ('vlv', 'Level',    'lin',  0.0,  1.5,    0.6,  2, '',    'amp'),
    ('vpn', 'Pan',      'lin',  0.0,  1.0,    0.5,  2, '',    'amp'),
    ('vgl', 'Glide',    'sq',   0.0,  1000.0, 0.0,  0, 'ms',  'osc'),
)

FX_PARAMS = (
    ('vol', 'Volume',    'lin',  0.0,  8.0,   1.0,  2, '',   'fx'),   # AMY allows 11
    ('rvb', 'Reverb',    'lin',  0.0,  1.0,   0.2,  2, '',   'fx'),
    ('rvt', 'Rev Time',  'lin',  0.0,  1.0,   0.85, 2, '',   'fx'),
    ('cho', 'Chorus',    'enum', CHORUS, None, 2,   0, '',   'fx'),
    ('ech', 'Echo',      'lin',  0.0,  1.0,   0.0,  2, '',   'fx'),
    ('ecd', 'Echo Time', 'lin',  20.0, 740.0, 250.0, 0, 'ms', 'fx'),
    ('ecf', 'Echo Fb',   'lin',  0.0,  0.9,   0.4,  2, '',   'fx'),
)

PARAMS = {}
for _p in CH_PARAMS + FX_PARAMS:
    PARAMS[_p[K]] = _p
FX_KEYS = [p[K] for p in FX_PARAMS]

# Pages. A row is ('p', key) to edit a value, ('g', page) to open a page,
# ('ch',) to pick the channel, or ('init',) to reset the channel.
PAGES = {
    'main': ('', (('ch',), ('g', 'o1'), ('g', 'o2'), ('g', 'sub'), ('p', 'nzl'),
                  ('g', 'flt'), ('g', 'fenv'), ('g', 'lfo'), ('g', 'amp'),
                  ('g', 'voice'), ('g', 'fx'), ('init',))),
    'o1':    ('Osc 1',   tuple(('p', 'o1' + c) for c in 'wlosdp')),
    'o2':    ('Osc 2',   tuple(('p', 'o2' + c) for c in 'wlosdp')),
    'sub':   ('Sub',     (('p', 'sbl'), ('p', 'sbo'), ('p', 'sbw'))),
    'flt':   ('Filter',  tuple(('p', k) for k in ('fty', 'fct', 'frs', 'fkt', 'fen', 'lft'))),
    'fenv':  ('Filt Env', tuple(('p', k) for k in ('fea', 'fed', 'fes', 'fer', 'fen'))),
    'lfo':   ('LFO',     tuple(('p', k) for k in ('lfw', 'lfr', 'lfd', 'lpt', 'lft', 'lpw'))),
    'amp':   ('Amp Env', tuple(('p', k) for k in ('aea', 'aed', 'aes', 'aer'))),
    'voice': ('Voice',   tuple(('p', k) for k in ('vno', 'vlv', 'vpn', 'vgl'))),
    'fx':    ('FX',      tuple(('p', k) for k in FX_KEYS)),
}
GOTO_LABEL = {'o1': 'Osc 1', 'o2': 'Osc 2', 'sub': 'Sub', 'flt': 'Filter',
              'fenv': 'Filt Env', 'lfo': 'LFO', 'amp': 'Amp Env',
              'voice': 'Voice', 'fx': 'FX'}
ENV_PAGES = {'fenv': ('fea', 'fed', 'fes', 'fer'), 'amp': ('aea', 'aed', 'aes', 'aer')}
GRAPH_H = 38            # envelope graph height on the env pages

# ------------------------------------------------------------------ AMY sends


def _num(v):
    if v == int(v):
        return '%d' % int(v)
    return '%.4f' % v


def _send_osc(s, d, key=None):
    """Osc 1, Osc 2, Sub and Noise. The wave only goes out when it changed
    (or on a rebuild), so tweaking a level never restarts an oscillator."""
    pt = _num(d['lpt'] / 12.0)            # LFO -> pitch, in octaves
    pw = _num(d['lpw'])
    glide = int(d['vgl'])
    for n, pre in ((OSC1, 'o1'), (OSC2, 'o2')):
        wave = WAVES[int(d[pre + 'w'])][2]
        semis = d[pre + 's'] + d[pre + 'd'] / 100.0
        base = 440.0 * 2 ** (d[pre + 'o'] + semis / 12.0)
        kw = {'amp': '%s,0,0,0,0,0' % _num(d[pre + 'l']),
              'freq': '%s,1,,,,%s,1' % (_num(base), pt),
              'portamento': glide}
        if key is None or key == pre + 'w':
            kw['wave'] = wave
        if wave == amy.PULSE:
            kw['duty'] = '%s,,,,,%s' % (_num(d[pre + 'p']), pw)
        amy.send(synth=s, osc=n, **kw)
    sub_base = 440.0 * 2 ** (d['o1o'] + SUB_OCTS[int(d['sbo'])][2] + d['o1s'] / 12.0)
    kw = {'amp': '%s,0,0,0,0,0' % _num(d['sbl']),
          'freq': '%s,1,,,,%s,1' % (_num(sub_base), pt),
          'portamento': glide, 'duty': '0.5'}
    if key is None or key == 'sbw':
        kw['wave'] = SUB_WAVES[int(d['sbw'])][2]
    amy.send(synth=s, osc=SUB, **kw)
    amy.send(synth=s, osc=NOISE, amp='%s,0,0,0,0,0' % _num(d['nzl']))


def _send_flt(s, d, key=None):
    # filter_freq coefficients: const, note, vel, eg0, eg1, mod (octaves)
    kw = {'filter_freq': '%s,%s,0,0,%s,%s' % (_num(d['fct']), _num(d['fkt']),
                                             _num(d['fen']), _num(d['lft'])),
          'resonance': d['frs']}
    if key is None or key == 'fty':
        kw['filter_type'] = FILTERS[int(d['fty'])][2]
    amy.send(synth=s, osc=ROOT, **kw)


def _bp(a, dcy, sus, rel):
    return '%s,1,%s,%s,%s,0' % (_num(int(a)), _num(int(dcy)), _num(sus), _num(int(rel)))


def _send_fenv(s, d, key=None):
    amy.send(synth=s, osc=ROOT, bp1=_bp(d['fea'], d['fed'], d['fes'], d['fer']))


def _send_amp(s, d, key=None):
    amy.send(synth=s, osc=ROOT, amp='%s,0,1,1,0,0' % _num(d['vlv']), pan=d['vpn'],
             bp0=_bp(d['aea'], d['aed'], d['aes'], d['aer']))


def _send_lfo(s, d, key=None):
    kw = {'freq': d['lfr'], 'amp': '1,0,0,1,0,0',
          'bp0': '%s,1,100,1,100,0' % _num(int(d['lfd']))}
    if key is None or key == 'lfw':
        kw['wave'] = LFO_WAVES[int(d['lfw'])][2]
    amy.send(synth=s, osc=LFO, **kw)


def _clear_midi_maps(s):
    amy.send(synth=s, midi_note_cmd='255')
    amy.send(synth=s, midi_cc='255')


def _silence_channel(s):
    """Give an unused channel a synth that swallows its notes."""
    _clear_midi_maps(s)
    amy.send(synth=s, num_voices=0)
    amy.send(synth=s, num_voices=1, oscs_per_voice=1)
    amy.send(synth=s, osc=0, wave=amy.SILENT, amp=0)


def build(c):
    """(Re)create channel c's synth from scratch with its current values."""
    s = CHANNELS[c]
    d = _vals[c]
    n = int(d['vno'])
    amy.send(synth=s, vel=0)
    amy.send(synth=s, num_voices=0)
    _clear_midi_maps(s)
    if n <= 0:
        if SILENT_FILL:
            _silence_channel(s)
        return
    amy.send(synth=s, num_voices=n, oscs_per_voice=OSCS_PER_VOICE)
    amy.send(synth=s, osc=ROOT, wave=amy.SILENT, chained_osc=OSC1, mod_source=LFO)
    amy.send(synth=s, osc=OSC1, chained_osc=OSC2, mod_source=LFO)
    amy.send(synth=s, osc=OSC2, chained_osc=SUB, mod_source=LFO)
    amy.send(synth=s, osc=SUB, chained_osc=NOISE, mod_source=LFO)
    amy.send(synth=s, osc=NOISE, wave=amy.NOISE, mod_source=LFO)
    for f in (_send_lfo, _send_osc, _send_flt, _send_fenv, _send_amp):
        f(s, d)
    for cc in CC_MAP:
        amy.send(synth=s, midi_cc=cc)        # one per message


def _send_fx(key=None):
    f = _fx
    if key in (None, 'vol'):
        amy.send(volume=f['vol'])
    if key in (None, 'rvb', 'rvt'):
        amy.send(reverb='%s,%s,,' % (_num(f['rvb']), _num(f['rvt'])))
    if key in (None, 'cho'):
        amy.send(chorus=CHORUS[int(f['cho']) % len(CHORUS)][2])
    if key in (None, 'ech', 'ecd', 'ecf'):
        amy.send(echo='%s,%s,,%s,' % (_num(f['ech']), _num(int(f['ecd'])), _num(f['ecf'])))


SENDERS = {'osc': _send_osc, 'flt': _send_flt, 'fenv': _send_fenv,
           'amp': _send_amp, 'lfo': _send_lfo}

# ------------------------------------------------------------------ values


def _defaults(c):
    d = {}
    for p in CH_PARAMS:
        d[p[K]] = p[DEF]
    d['vno'] = START_VOICES[c] if c < len(START_VOICES) else 0
    return d


_vals = [_defaults(c) for c in range(len(CHANNELS))]
_fx = {}
for _p in FX_PARAMS:
    _fx[_p[K]] = _p[DEF]


def _get(c, key):
    return _fx[key] if key in _fx else _vals[c][key]


def set_value(c, key, v):
    """Store a value and push it to AMY. Usable from the REPL too:
        shaper.set_value(0, 'fct', 800)"""
    p = PARAMS[key]
    if p[KIND] in ('int', 'enum'):
        v = int(v)
    if key in _fx:
        _fx[key] = v
        _send_fx(key)
    else:
        _vals[c][key] = v
        if _vals[c]['vno'] > 0 or key == 'vno':
            if p[SEND] == 'build':
                build(c)
                _led()
            else:
                SENDERS[p[SEND]](CHANNELS[c], _vals[c], key)
    _touch_save()


def _to_t(p, v):
    lo, hi = p[LO], p[HI]
    if p[KIND] == 'log':
        return math.log(v / lo) / math.log(hi / lo)
    t = (v - lo) / (hi - lo) if hi != lo else 0.0
    if p[KIND] == 'sq':
        return math.sqrt(max(t, 0.0))
    return t


def _from_t(p, t):
    t = 0.0 if t < 0 else 1.0 if t > 1 else t
    lo, hi = p[LO], p[HI]
    if p[KIND] == 'log':
        return lo * (hi / lo) ** t
    if p[KIND] == 'sq':
        t = t * t
    return lo + (hi - lo) * t


def _fmt(p, v):
    kind = p[KIND]
    if kind == 'enum':
        return p[LO][int(v) % len(p[LO])][0]
    unit = p[UNIT]
    if unit == 'ms':
        return '%dms' % int(v) if v < 1000 else '%.1fs' % (v / 1000.0)
    if unit == 'Hz' and v >= 1000:
        return '%.1fk' % (v / 1000.0)
    if kind == 'int':
        s = '%d' % int(v)
        if p[LO] < 0 and v > 0:
            s = '+' + s
        return s + unit
    s = ('%%.%df' % p[DP]) % v
    if p[LO] < 0 and v > 0:
        s = '+' + s
    if unit == 'Hz' and v >= 100:
        s = '%d' % int(v)
    return s + ('' if unit in ('oct',) else unit)

# ------------------------------------------------------------------ persistence


def _state_path():
    return tulip.root_dir() + 'user/shaper_state'


def _restore():
    try:
        text = open(_state_path()).read()
    except Exception:
        return False
    for line in text.split('\n'):
        parts = line.strip().split(' ')
        try:
            if parts[0] == 'c' and len(parts) == 4:
                ch = int(parts[1])
                if ch in CHANNELS and parts[2] in PARAMS and parts[2] not in _fx:
                    _vals[CHANNELS.index(ch)][parts[2]] = _clamp(PARAMS[parts[2]], float(parts[3]))
            elif parts[0] == 'g' and len(parts) == 3 and parts[1] in _fx:
                _fx[parts[1]] = _clamp(PARAMS[parts[1]], float(parts[2]))
        except ValueError:
            continue
    return True


def _clamp(p, v):
    if p[KIND] == 'enum':
        return int(v) % len(p[LO])
    lo, hi = p[LO], p[HI]
    v = lo if v < lo else hi if v > hi else v
    return int(v) if p[KIND] == 'int' else v


def _save():
    try:
        with open(_state_path(), 'w') as f:
            for c in range(len(CHANNELS)):
                for p in CH_PARAMS:
                    f.write('c %d %s %s\n' % (CHANNELS[c], p[K], _num(_vals[c][p[K]])))
            for p in FX_PARAMS:
                f.write('g %s %s\n' % (p[K], _num(_fx[p[K]])))
    except Exception as e:
        print("shaper: could not save (%s: %s)" % (type(e).__name__, e))


def _touch_save():
    global _save_left
    _save_left = SAVE_DELAY

# ------------------------------------------------------------------ hardware


def _apply_rotation():
    if ROTATE is None:
        return
    try:
        if hasattr(amyboard, 'display_rotation') and amyboard.display_rotation() == ROTATE:
            return
        if hasattr(amyboard, 'set_display_rotation'):
            amyboard.set_display_rotation(ROTATE)
        else:
            amyboard.init_display(ROTATE)
    except Exception as e:
        print("shaper: could not rotate display (%s)" % e)


_apply_rotation()
PANEL = getattr(amyboard, 'display', None)
if PANEL is not None and hasattr(PANEL, 'available') and not PANEL.available:
    PANEL = None
DRAW = getattr(PANEL, 'framebuf', None) or PANEL
if PANEL is None:
    print("shaper: no display found")


def _fast_seesaw():
    """Same wrapper presets.py installs, and the same flag, so the two never
    stack: amyboard's seesaw reads sleep 8 ms each, 1 ms is plenty here."""
    if not ENC_I2C_DELAY or getattr(amyboard, '_presets_fast_seesaw', False):
        return
    if not (hasattr(amyboard, 'read_encoder') and hasattr(amyboard, 'read_buttons')):
        return
    state = {'ok': True}

    def wrap(fn):
        def call(*a, **kw):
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


_fast_seesaw()
try:
    E = amyboard.encoder()
except Exception as e:
    print("shaper: no encoder yet (%s)" % e)
    E = None
# One NACK parks the encoder in this set for good (see presets.py); we clear it.
_SEESAW_MISSING = getattr(amyboard, '_seesaw_missing', None)

_LED = ((40, 0, 0), (0, 40, 0), (0, 0, 40), (30, 30, 0), (30, 0, 30), (0, 30, 30))


def _led():
    if E is not None and E.encoders and E.leds:
        try:
            if _vals[_chan]['vno'] > 0:
                r, g, b = _LED[_chan % len(_LED)]
            else:
                r, g, b = 4, 4, 4
            E.led(0, r, g, b)
        except Exception:
            pass

# ------------------------------------------------------------------ UI state

_chan = 0
_page = 'main'
_sel = {}               # highlighted row per page
_top = {}               # first visible row per page
_editing = False
_confirm = False        # Init asked once, waiting for the second press
_dirty = True
_load = 0.0
_clip = 0               # loop ticks left showing 'CLIP'
_enc_raw = 0
_enc_accum = 0
_btn = False
_held = 0
_long_done = False
_enc_retry = 0
_save_left = 0
_beat = 0
_errors = 0
_last_error = ''


def _note_error(where, e):
    global _errors, _last_error, _dirty
    _errors += 1
    _last_error = "%s %s" % (where, type(e).__name__)
    _dirty = True
    if _errors <= 5:
        print("shaper: %s: %s: %s" % (where, type(e).__name__, e))
        try:
            sys.print_exception(e)
        except AttributeError:
            pass


def _rows():
    return PAGES[_page][1]


def _row():
    return _rows()[_sel.get(_page, 0)]


def _move(steps):
    global _dirty, _confirm
    n = len(_rows())
    i = _sel.get(_page, 0) + steps
    i = 0 if i < 0 else n - 1 if i >= n else i
    _sel[_page] = i
    vis = _visible()
    top = _top.get(_page, 0)
    if i < top:
        top = i
    elif i >= top + vis:
        top = i - vis + 1
    _top[_page] = top
    _confirm = False
    _dirty = True


def _visible():
    return (128 - _rows_y0()) // LINE


def _rows_y0():
    return TOP + GRAPH_H + 4 if _page in ENV_PAGES else TOP


def set_channel(c):
    global _chan, _dirty
    _chan = c % len(CHANNELS)
    _led()
    _dirty = True


def _nudge(steps):
    global _dirty
    row = _row()
    if row[0] == 'ch':
        set_channel(_chan + steps)
        return
    key = row[1]
    p = PARAMS[key]
    v = _get(_chan, key)
    kind = p[KIND]
    if kind == 'enum':
        v = (int(v) + steps) % len(p[LO])
    elif kind == 'int':
        v = _clamp(p, int(v) + steps)
    else:
        if abs(steps) > 1:
            steps *= abs(steps)               # spin faster, move further
        v = _from_t(p, _to_t(p, v) + float(steps) / PARAM_STEPS)
    set_value(_chan, key, v)
    _dirty = True


def _press():
    global _page, _editing, _confirm, _dirty
    row = _row()
    if _editing:
        _editing = False
    elif row[0] == 'g':
        _page = row[1]
    elif row[0] in ('p', 'ch'):
        _editing = True
    elif row[0] == 'init':
        if _confirm:
            keep = _vals[_chan]['vno']
            _vals[_chan] = _defaults(_chan)
            _vals[_chan]['vno'] = keep
            build(_chan)
            _touch_save()
            _confirm = False
        else:
            _confirm = True
    _dirty = True


def _hold():
    global _page, _editing, _dirty
    if _editing:
        row = _row()
        if row[0] == 'p':
            set_value(_chan, row[1], PARAMS[row[1]][DEF])
        _editing = False
    elif _page == 'main':
        set_channel(_chan + 1)
    else:
        _page = 'main'
    _dirty = True

# ------------------------------------------------------------------ drawing


def _env_points(c, keys, x, y, w, h):
    a, dcy, sus, rel = [_vals[c][k] for k in keys]
    seg = (w - w // 8) / 3.0
    top = 8000.0

    def width(t):
        return seg * math.log(1 + t) / math.log(1 + top)
    x1 = x + width(a)
    x2 = x1 + width(dcy)
    x3 = x2 + w // 8
    x4 = x3 + width(rel)
    ys = y + h - sus * h
    return ((x, y + h), (x1, y), (x2, ys), (x3, ys), (x4, y + h))


def _draw_env(c, keys, x, y, w, h, col):
    pts = _env_points(c, keys, x, y, w, h)
    for i in range(len(pts) - 1):
        DRAW.line(int(pts[i][0]), int(pts[i][1]), int(pts[i + 1][0]), int(pts[i + 1][1]), col)


def _bar(x, y, w, t, col):
    DRAW.rect(x, y, w, 7, col)
    f = int((w - 2) * (0 if t < 0 else 1 if t > 1 else t))
    if f:
        DRAW.fill_rect(x + 1, y + 1, f, 5, col)


def _main_right(row, y, fg):
    """The summary drawn on the right of a main-page row."""
    d = _vals[_chan]
    kind = row[0]
    if kind == 'ch':
        s = '%d' % CHANNELS[_chan]
        if d['vno'] <= 0:
            s = 'off ' + s
        DRAW.text(s, 128 - 8 * len(s), y, fg)
    elif kind == 'p':                               # Noise
        _bar(72, y, 55, d['nzl'], fg)
    elif kind == 'init':
        if _confirm:
            DRAW.text('press!', 80, y, fg)
    else:
        g = row[1]
        if g in ('o1', 'o2'):
            DRAW.text(WAVES[int(d[g + 'w'])][1], 48, y, fg)
            _bar(80, y, 47, d[g + 'l'], fg)
        elif g == 'sub':
            _bar(72, y, 55, d['sbl'], fg)
        elif g == 'flt':
            s = _fmt(PARAMS['fct'], d['fct'])
            DRAW.text(s, 128 - 8 * len(s), y, fg)
        elif g in ENV_PAGES:
            _draw_env(_chan, ENV_PAGES[g], 80, y, 46, 7, fg)
        elif g == 'lfo':
            on = d['lpt'] or d['lft'] or d['lpw']
            s = (LFO_WAVES[int(d['lfw'])][1] + ' ' + _fmt(PARAMS['lfr'], d['lfr'])) if on else '-'
            s = s[:9]
            DRAW.text(s, 128 - 8 * len(s), y, fg)
        elif g == 'voice':
            s = 'off' if d['vno'] <= 0 else '%dv' % d['vno']
            DRAW.text(s, 128 - 8 * len(s), y, fg)


def _row_label(row):
    if row[0] == 'ch':
        return 'Channel'
    if row[0] == 'g':
        return GOTO_LABEL[row[1]]
    if row[0] == 'init':
        return 'Init'
    return PARAMS[row[1]][LABEL]


def _draw():
    global _dirty
    if DRAW is None:
        return
    _dirty = False
    DRAW.fill(0)
    title = PAGES[_page][0] or 'SHAPE'
    head = 'c%d %s' % (CHANNELS[_chan], title)
    if _clip:
        right = 'CLIP'
    elif _errors:
        right = 'E%d' % _errors
    else:
        right = '%d%%' % int(_load * 100 + 0.5)
    DRAW.text(head[:15 - len(right)], 0, 2, 255)
    x = 128 - 8 * len(right)
    if _clip:
        DRAW.fill_rect(x - 2, 0, 130 - x, 12, 255)
        DRAW.text(right, x, 2, 0)
    else:
        DRAW.text(right, x, 2, 255)
    DRAW.hline(0, 12, 128, 255)
    if _page in ENV_PAGES:
        DRAW.rect(0, TOP - 1, 128, GRAPH_H + 2, 255)
        _draw_env(_chan, ENV_PAGES[_page], 2, TOP + 1, 123, GRAPH_H - 4, 255)
    rows = _rows()
    y0 = _rows_y0()
    top = _top.get(_page, 0)
    sel = _sel.get(_page, 0)
    for r in range(_visible()):
        i = top + r
        if i >= len(rows):
            break
        row = rows[i]
        y = y0 + r * LINE
        on = i == sel
        fg = 255
        if on and not _editing:
            DRAW.fill_rect(0, y - 2, 128, LINE, 255)
            fg = 0
        label = _row_label(row)
        if row[0] == 'g':
            label += '>' if _page != 'main' else ''
        DRAW.text(label, 0, y, fg)
        if _page == 'main':
            _main_right(row, y, fg)
            if on and _editing:
                DRAW.rect(0, y - 2, 128, LINE, 255)
        elif row[0] == 'p':
            s = _fmt(PARAMS[row[1]], _get(_chan, row[1]))[:7]
            x = 128 - 8 * len(s)
            if on and _editing:
                DRAW.rect(0, y - 2, 128, LINE, 255)
                DRAW.fill_rect(x - 2, y - 2, 128 - x + 2, LINE, 255)
                DRAW.text(s, x, y, 0)
            else:
                DRAW.text(s, x, y, fg)
    if len(rows) > _visible():                          # scroll hint
        h = 128 - y0
        bar = max(4, h * _visible() // len(rows))
        DRAW.vline(127, y0 - 2 + (h - bar) * top // max(1, len(rows) - _visible()), bar, 255)
    PANEL.show()

# ------------------------------------------------------------------ input


def _poll_encoder():
    global _enc_raw, _enc_accum, _btn, _held, _long_done, E, _enc_retry
    if _SEESAW_MISSING:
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
                return
            if found is not None and found.encoders:
                E = found
                _enc_raw = E.read(0)
                _enc_accum = 0
                _led()
                print("shaper: encoder found (%s)" % E.type)
        return
    try:
        raw = E.read(0)
        pressed = E.button(0)
    except Exception:
        return
    if raw != _enc_raw:
        steps = raw - _enc_raw
        _enc_raw = raw
        if _editing:
            _nudge(steps)
        else:
            _move(steps)
    if pressed:
        _held += 1
        if not _long_done and _held >= LONG_PRESS:
            _long_done = True
            _hold()
    else:
        if _btn and not _long_done:
            _press()
        _held = 0
        _long_done = False
    _btn = pressed

# ------------------------------------------------------------------ main loop


def _check_clip():
    """Peak of the block AMY last rendered; max/min run in C, so this is cheap."""
    global _clip, _dirty
    a = array('h', amy.get_output_buffer())
    if max(a) >= CLIP_AT or min(a) <= -CLIP_AT:
        if not _clip:
            _dirty = True
        _clip = CLIP_HOLD
    elif _clip:
        _clip -= 1
        if not _clip:
            _dirty = True


def loop(step=0):
    global _beat, _save_left, _load, _dirty
    _beat += 1
    try:
        _poll_encoder()
        if _HAS_OUTPUT_BUFFER:
            _check_clip()
        if _save_left:
            _save_left -= 1
            if not _save_left:
                _save()
        if _beat % LOAD_EVERY == 0:
            try:
                _load = tulip.amy_render_load()
            except Exception:
                pass
            _dirty = True
        if GC_EVERY and _beat % GC_EVERY == 0:
            gc.collect()
        if _dirty:
            _draw()
    except Exception as e:
        _note_error('loop', e)


def status():
    """mpremote resume exec "import shaper; shaper.status()" """
    print("beat", _beat, "errors", _errors, _last_error, "load", _load)
    for c in range(len(CHANNELS)):
        d = _vals[c]
        print("ch %d: %d voices  " % (CHANNELS[c], d['vno']) +
              " ".join("%s=%s" % (p[K], _fmt(p, d[p[K]])) for p in CH_PARAMS if p[K] != 'vno'))
    print("fx", " ".join("%s=%s" % (k, _num(_fx[k])) for k in FX_KEYS))


def _replace_seq(name, seq):
    old = getattr(amyboard, name, None)
    if old is not None:
        try:
            old.clear()
        except Exception:
            pass
    setattr(amyboard, name, seq)

# ------------------------------------------------------------------ startup

_HAS_OUTPUT_BUFFER = hasattr(amy, 'get_output_buffer')

# If presets.py ran earlier this session its callbacks are still registered.
_replace_seq('_presets_ui_seq', None)
_replace_seq('_presets_gate_seq', None)

if FREE_CHANNEL_1 and 1 not in CHANNELS:
    amy.send(synth=1, num_voices=0)

_restore()
_send_fx()
for _c in range(len(CHANNELS)):
    try:
        build(_c)
    except Exception as e:
        _note_error('build', e)
if SILENT_FILL:
    for _ch in range(1, 17):
        if _ch in CHANNELS or _ch in SILENT_SKIP or (_ch == 1 and not FREE_CHANNEL_1):
            continue
        _silence_channel(_ch)
set_channel(0)
_draw()

if __name__ != 'sketch':
    _replace_seq('_shaper_ui_seq', sequencer.TulipSequence(32, loop))
    print("shaper: channels %s. Turn/press to edit, hold to go back." % CHANNELS)
