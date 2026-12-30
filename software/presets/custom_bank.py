# custom_bank.py -- the sounds you picked and the ones you built by hand.
#
# Broken out of presets.py so it can be edited without touching the UI, and so
# it stays at the top of the list: presets.py stores the selection by name, and
# these names are the ones already in your save file.
#
# The first thirteen are AMY built-ins under short names -- a shortlist of the
# full juno_bank / dx7rom_bank sets rather than anything new. The last three
# are built from oscillators here.
#
# A preset is (name, loader). The loader is handed a synth number and is free
# to set it up however it likes: patch(n) covers AMY's built-in banks, and a
# plain function covers anything hand-built.

import amy
from bank import patch, NUM_VOICES


def fat_saw(synth):
    """Two detuned saws into a resonant 24dB ladder with an envelope sweep."""
    amy.send(synth=synth, num_voices=NUM_VOICES, oscs_per_voice=2)
    for osc, base in ((0, 440), (1, 444)):      # ~16 cents apart
        amy.send(synth=synth, osc=osc, wave=amy.SAW_DOWN,
                 freq={'const': base, 'note': 1},
                 amp={'const': 0.5},
                 filter_type=amy.FILTER_LPF24, resonance=3.0,
                 filter_freq={'const': 300, 'note': 0.5, 'eg1': 3},
                 bp0='20,1,400,0.7,400,0',
                 bp1='0,1,700,0,0,0')


def rez_bass(synth):
    """One saw, mono with a little glide, through a squelchy lowpass."""
    amy.send(synth=synth, num_voices=1, oscs_per_voice=1)
    amy.send(synth=synth, osc=0, wave=amy.SAW_DOWN,
             freq={'const': 440, 'note': 1},
             amp={'const': 0.8},
             filter_type=amy.FILTER_LPF24, resonance=8.0,
             filter_freq={'const': 120, 'note': 0.3, 'eg1': 3.5},
             bp0='5,1,300,0.6,200,0',
             bp1='5,1,250,0,0,0')
    amy.send(synth=synth, portamento=80)


# AMYboard is built with AMY_WAVETABLE and GAMMA9001, so the base PCM set is
# the 19-sample TR-808 bank and pcm_wavetable_base falls at preset 19. The five
# baked-in waveeditonline tables are:
#     19 111        20 BRAIDS01    21 PPG_WA00    22 SINE2SAW    23 VIRAL
# (load_sample can add more; they must be 16,384 samples.) Confusingly
# amy.WAVETABLE is also 19 -- that one is the wave type, not the preset.
WAVETABLE_PRESET = 21


def wavetable(synth):
    """PPG table scanned by an envelope, with an LFO wobbling the scan position.

    A wavetable is 64 single-cycle waveforms of 256 samples each. `duty` picks
    the position across those 64 cycles (AMY crossfades between neighbours), and
    it's a ControlCoefficient like any other, so an EG and an LFO can drive it.
    """
    amy.send(synth=synth, num_voices=NUM_VOICES, oscs_per_voice=2)
    # osc 1 is the scan LFO. Naming it as a mod_source sets its status to
    # SYNTH_IS_MOD_SOURCE, which drops it from the output mix and makes note-ons
    # skip it -- so it stays silent even though we play notes to the whole voice.
    amy.send(synth=synth, osc=1, wave=amy.TRIANGLE, freq=1.2, amp=1)
    amy.send(synth=synth, osc=0, wave=amy.WAVETABLE, preset=WAVETABLE_PRESET,
             freq={'const': 440, 'note': 1},
             amp={'const': 0.6},
             duty={'const': 0.05, 'eg1': 0.6, 'mod': 0.25},
             mod_source=1,
             filter_type=amy.FILTER_LPF24, resonance=1.5,
             filter_freq={'const': 500, 'note': 1, 'eg1': 2},
             bp0='10,1,600,0.75,500,0',      # amplitude
             bp1='0,0,700,1,300,0')          # scans the table and opens the filter


BANK = [
    ("Juno Brass",    patch(0)),
    ("Moving Strngs", patch(4)),
    ("Juno Choir",    patch(6)),
    ("Synth Bass I",  patch(31)),
    ("Juno Lead I",   patch(32)),
    ("Synth Pad",     patch(47)),
    ("Pluck Bell",    patch(52)),
    ("Dark Strings",  patch(120)),
    ("DX7 E.Piano",   patch(138)),
    ("DX7 Bass 1",    patch(142)),
    ("DX7 Marimba",   patch(149)),
    ("DX7 Voice 3",   patch(212)),
    ("dpwe Piano",    patch(256)),
    ("Fat Saw",       fat_saw),
    ("Rez Bass",      rez_bass),
    ("PPG Wavetable", wavetable),
]

PRESETS = BANK
