# hw_test.py - probe the i2c accessories.  mpremote resume run hw_test.py
import amyboard, time, tulip

KNOWN = {
    0x3c: 'sh1107 oled  (NB: a plain ssd1306 also sits here, and has no driver)',
    0x3d: 'ssd1327 oled',
    0x40: 'pcm9211      (on-board audio, not yours)',
    0x41: 'm5stack 8encoder',
    0x49: 'adafruit seesaw encoder (single or quad)',
    0x58: 'gp8413       (on-board cv out, not yours)',
}

# ---------- 1. what is actually on the bus ----------
i2c = amyboard.get_i2c()          # machine.I2C(0) - scl 18, sda 17, 400 kHz
found = i2c.scan()
if not found:
    print('no i2c devices. check 3v3, gnd, and that the grove cable is seated')
else:
    print('%d i2c devices:' % len(found))
    for a in found:
        print('  %s  %s' % (hex(a), KNOWN.get(a, 'unknown')))

# a healthy bus answers on a handful of addresses. if nearly everything acks,
# sda is being held low - swapped sda/scl, a device stuck mid transaction,
# or a short. reads come back as zeros, so encoders look pressed and stuck
if len(found) > 8:
    print('\n*** %d devices is not real. sda looks stuck low. ***' % len(found))
    print('    power cycle the hub, check scl is the edge conductor on the')
    print('    grove adapter, and retry one device at a time.')
    try:
        from machine import I2C
        slow = I2C(0, freq=100000).scan()
        print('    at 100 kHz: %d devices %s' % (len(slow), [hex(a) for a in slow]))
    except Exception as e:
        print('    100 kHz rescan failed:', e)
    raise SystemExit

# ---------- 2. display ----------
try:
    amyboard.init_display()
    # depending on firmware version this is either a Display wrapper or the
    # raw driver, which is itself a FrameBuffer. both accept the draw calls
    d = getattr(amyboard, 'display', None)
    if d is None:
        print('display: no panel detected (only ssd1327 @0x3d and sh1107 @0x3c work)')
    else:
        print('display: ok -', type(d).__name__)
        d.fill(0)
        d.text('AMY', 4, 4)
        d.text('oled ok', 4, 20)
        d.rect(0, 0, 127, 127, 255)
        amyboard.display_refresh()
        time.sleep(1)
        # prove refresh is really running: sweep a line down the panel
        for y in range(8, 120, 8):
            d.fill(0)
            d.hline(0, y, 128, 255)
            d.text('%d' % y, 4, 4)
            amyboard.display_refresh()
            time.sleep(0.08)
        d.fill(0)
        d.text('ready', 4, 60)
        amyboard.display_refresh()
except Exception as e:
    print('display failed:', e)

# ---------- 3. encoder ----------
# seesaw addresses: 0x36 single QT encoder, 0x49 quad breakout
SEESAW = [a for a in found if a in (0x36, 0x49)]
enc = None
have_enc = False
try:
    enc = amyboard.encoder()      # autodetects seesaw / m5stack
    have_enc = True
    print('encoder:', enc.type, enc.encoders, 'encoders,',
          'with leds' if enc.leds else 'no leds')
except AttributeError:
    if not SEESAW:
        print('no encoder on the bus (looked for 0x36 and 0x49)')
    else:
        try:
            amyboard.init_buttons(seesaw_dev=SEESAW[0])
            have_enc = True
            print('seesaw encoder at', hex(SEESAW[0]))
        except OSError as e:
            print('seesaw at %s did not respond: %s' % (hex(SEESAW[0]), e))
except Exception as e:
    print('encoder init failed:', e)

if not have_enc:
    print('skipping the encoder read loop')
    raise SystemExit

print('turn it / press it for 10 seconds...')
last = None
t_end = time.ticks_add(time.ticks_ms(), 10000)
while time.ticks_diff(t_end, time.ticks_ms()) > 0:
    if enc is not None:
        pos, btn = enc.read(0), enc.button(0)
    else:
        pos = amyboard.read_encoder(0, seesaw_dev=SEESAW[0])
        btn = amyboard.read_buttons(seesaw_dev=SEESAW[0])[0]
    now = (pos, btn)
    if now != last:
        print('  pos %-6d button %s' % (pos, 'DOWN' if btn else 'up'))
        if enc is not None and enc.leds:
            enc.led(0, 0, 40 if btn else 0, 0 if btn else 40)
        last = now
    time.sleep(0.03)

try:
    print('i2c queue pending %d, errors %d' %
          (tulip.i2c_bg_pending(), tulip.i2c_bg_errors()))
except AttributeError:
    pass          # older firmware without the background i2c queue
print('done')
