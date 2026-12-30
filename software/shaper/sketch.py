# AMYboard sketch -- starts the voice shaper on boot.
#
#     mpremote resume cp shaper.py :/user/current/shaper.py
#     mpremote resume cp sketch.py :/user/current/sketch.py
#
# shaper.py registers its own UI callback when imported under any name other
# than 'sketch', so there is deliberately no `loop` here.

import sys

# restart_sketch() only drops sys.modules['sketch'], so without this an edited
# shaper.py would be a no-op import and the old code would keep running.
if 'shaper' in sys.modules:
    del sys.modules['shaper']

import shaper
