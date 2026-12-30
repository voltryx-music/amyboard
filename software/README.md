# Amyboard software

MicroPython scripts for the AMYboard, driven by one rotary encoder and a 128x128 OLED.
They use [AMY](https://github.com/shorepine/amy) and the AMYboard firmware from
[tulipcc](https://github.com/shorepine/tulipcc).

- [presets](presets/) - browse presets per MIDI channel and tweak sound and effects. Channels 6-9 by default.
- [shaper](shaper/) - build a subtractive voice per MIDI channel: two oscillators, sub, noise, filter, envelopes, LFO. Channels 11-14 by default.
- [tools](tools/) - `make_banks.py` and `syx_to_amy.py` generate preset banks on a computer; `hw_test.py` checks the I2C accessories on the board.

## Install

Needs `mpremote` (`pip install mpremote`). Each folder has a `sketch.py` that starts
its script on boot, so install one or the other. This replaces the board's current sketch.

Presets:

    cd software/presets
    mpremote resume cp bank.py custom_bank.py juno_bank.py dx7rom_bank.py extras_bank.py dx7_bank.py presets.py sketch.py :/user/current/

Shaper:

    cd software/shaper
    mpremote resume cp shaper.py sketch.py :/user/current/

Then restart the board. In Git Bash on Windows, set `MSYS_NO_PATHCONV=1` first.

The presets sketch can also join WiFi and start WebREPL: copy
`wifi_config.example.py` to `wifi_config.py`, fill it in and copy it to the board as well.

## MIDI on unused channels

Notes sent to a channel with no synth can stall AMY's MIDI input and make other notes
late or go missing. Both scripts avoid this by putting a silent synth on every unused
channel except 10, which is AMY's drum channel. Set `SILENT_FILL = False` to turn it off.
