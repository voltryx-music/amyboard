# AMYboard sketch -- starts the preset browser on boot.
#
# Copy alongside presets.py and dx7_bank.py:
#     mpremote resume cp sketch.py :/user/current/sketch.py
#
# presets.py registers its own UI callback when imported under any name other
# than 'sketch', so there is deliberately no `loop` here -- defining one would
# run the UI twice, on two of the eight sequencer callback slots.

import sys

# WiFi and WebREPL are optional: copy wifi_config.example.py to wifi_config.py,
# fill it in and put it on the board too. wifi_config.py is git-ignored.
try:
    import wifi_config
except ImportError:
    wifi_config = None
if wifi_config:
    import amyboard, webrepl
    amyboard.wifi(wifi_config.SSID, wifi_config.PASSWORD)
    webrepl.start(password=wifi_config.WEBREPL_PASSWORD)

# restart_sketch() only drops sys.modules['sketch'], so without this an edited
# presets.py would be a no-op import and the old code would keep running. The
# bank modules need the same treatment, and there are enough of them now to be
# worth matching by name rather than listing.
for _m in list(sys.modules):
    if _m == 'presets' or _m == 'bank' or _m.endswith('_bank'):
        del sys.modules[_m]

import presets
