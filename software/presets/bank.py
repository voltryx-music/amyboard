# bank.py -- the bit every preset bank needs.
#
# Polyphony and the built-in-patch loader live here rather than in presets.py
# so that a bank module can import them without importing the UI back, which
# would be circular. presets.py reads NUM_VOICES from here too.

import amy

# Watch the osc budget: AMY has 180 oscillators. A Juno patch is 6 per voice
# and a DX7 patch 8, so four channels of DX7 at 4 voices comes to 128 -- fine,
# but the same at 6 voices is 192 and won't fit. Raise this if you cut
# CHANNELS down in presets.py.
NUM_VOICES = 4


def patch(n):
    """Loader for one of AMY's built-in patches.

    0-127 Juno-6, 128-255 DX7, 256 dpwe piano, 257 amyboard default,
    258 MIDI drums, 384-390 drum kits, 1024-1055 user patches built at runtime.
    Read at load time, so changing NUM_VOICES takes effect on the next load
    rather than needing the banks re-imported.
    """
    def load(synth):
        amy.send(synth=synth, num_voices=NUM_VOICES, patch=n)
    return load
