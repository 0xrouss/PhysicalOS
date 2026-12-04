"""USB-only check for the StickS3 screen and GPIO buttons."""

import M5
from machine import Pin
from time import sleep_ms, ticks_add, ticks_diff, ticks_ms

M5.begin()
M5.Lcd.setRotation(0)
M5.Lcd.fillScreen(0)
M5.Lcd.setFont(M5.Lcd.FONTS.DejaVu12)
M5.Lcd.setTextColor(0xFFFFFF, 0)
M5.Lcd.drawString("Physical OS", 8, 10)
M5.Lcd.drawString("Press A and B", 8, 36)
print("Press A and B")

buttons = [("A", Pin(11)), ("B", Pin(12))]
pressed = set()
deadline = ticks_add(ticks_ms(), 20000)
while len(pressed) < 2 and ticks_diff(deadline, ticks_ms()) > 0:
    M5.update()
    for label, button in buttons:
        if label not in pressed and not button.value():
            pressed.add(label)
            M5.Lcd.drawString(label + " OK", 8, 65 + len(pressed) * 22)
            print("StickS3 button", label, "OK")
    sleep_ms(20)
if len(pressed) != 2:
    raise RuntimeError("Expected a press on both A and B")
