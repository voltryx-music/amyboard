# Amyboard software

MicroPython scripts for the AMYboard, driven by one rotary encoder and a 128x128 OLED.
They use [AMY](https://github.com/shorepine/amy) and the AMYboard firmware from
[tulipcc](https://github.com/shorepine/tulipcc).

- [presets](presets/) - browse presets per MIDI channel and tweak sound and effects. Channels 6-9 by default.
- [shaper](shaper/) - build a subtractive voice per MIDI channel: two oscillators, sub, noise, filter, envelopes, LFO. Channels 11-14 by default.
- [tools](tools/) - run on a computer, apart from the last:
  - `make_banks.py` and `syx_to_amy.py` generate preset banks.
  - `compare_dx7.py` records a DX7 voice on Dexed and on the board, one after the other, in a WAV. Windows only, and set up for a Tascam Model 12.
  - `hw_test.py` checks the I2C accessories on the board.

## Install

Needs `mpremote` (`pip install mpremote`). Each folder has a `sketch.py` that starts
its script on boot, so install one or the other. This replaces the board's current sketch.

Presets:

    cd software/presets
    mpremote resume cp bank.py custom_bank.py juno_bank.py dx7rom_bank.py extras_bank.py dx7_bank.py analgset_bank.py presets.py sketch.py :/user/current/

Shaper:

    cd software/shaper
    mpremote resume cp shaper.py sketch.py :/user/current/

Then restart the board. In Git Bash on Windows, set `MSYS_NO_PATHCONV=1` first.

The presets sketch can also join WiFi and start WebREPL: copy
`wifi_config.example.py` to `wifi_config.py`, fill it in and copy it to the board as well.

## DX7 voices

`syx_to_amy.py` corrects several things in AMY's own DX7 conversion, using
[Dexed](https://github.com/asb2m10/dexed) as the reference: octave, transpose,
envelope timing, detune and operator start phase.

Two more differences are in AMY itself and need a firmware build with
[amy-dx7-fixes.patch](../firmware/amy-dx7-fixes.patch), made against AMY `9f2128c`:
a click when an envelope rises again partway through a note, and feedback that
ignores the operator's output level. The banks work without it, but sound less like a DX7.

## MIDI on unused channels

Notes sent to a channel with no synth can stall AMY's MIDI input and make other notes
late or go missing. Both scripts avoid this by putting a silent synth on every unused
channel except 10, which is AMY's drum channel. Set `SILENT_FILL = False` to turn it off.
