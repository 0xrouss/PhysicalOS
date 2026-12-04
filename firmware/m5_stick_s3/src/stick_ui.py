"""Display and active-low GPIO buttons on UIFlow2's StickS3."""

import M5
from machine import Pin

from stick_protocol import sleep_ms, ticks_diff, ticks_ms


class Button:
    def __init__(self, gpio):
        self.pin = Pin(gpio)
        self.sample = self.stable = self.pin.value()
        self.changed = ticks_ms()

    def pressed(self):
        value = self.pin.value()
        now = ticks_ms()
        if value != self.sample:
            self.sample = value
            self.changed = now
        if value != self.stable and ticks_diff(now, self.changed) >= 35:
            self.stable = value
            return value == 0
        return False


class View:
    def __init__(self):
        M5.begin()
        self.lcd = M5.Lcd
        self.lcd.setRotation(0)
        self.lcd.setFont(self.lcd.FONTS.DejaVu12)
        self.lcd.setTextSize(1)
        # This device's UIFlow2 BtnB was unreliable. Use the pins initialized by M5.begin.
        self.a = Button(11)
        self.b = Button(12)
        self.width = self.lcd.width()
        self.height = self.lcd.height()
        self.lines_per_page = max(1, (self.height - 102) // 16)
        self.status("Starting")

    def status(self, text):
        self.show(text, [])

    def wrap(self, message):
        lines = []
        for paragraph in message.split("\n"):
            while self.lcd.textWidth(paragraph) > self.width - 16:
                end = 1
                while self.lcd.textWidth(paragraph[:end + 1]) <= self.width - 16:
                    end += 1
                at_space = paragraph.rfind(" ", 0, end + 1)
                if at_space > 0:
                    end = at_space
                lines.append(paragraph[:end])
                paragraph = paragraph[end:].lstrip()
            lines.append(paragraph)
        return lines

    def show(self, message, choices):
        self.choices = choices
        self.lines = self.wrap(message)
        self.pages = (len(self.lines) + self.lines_per_page - 1) // self.lines_per_page
        self.page = 0
        self.index = 0
        self.enabled = False
        self.choice = None
        self.sending = False
        self.draw()

    def enable(self):
        self.enabled = True
        self.draw()

    def take_choice(self):
        choice = self.choice
        self.choice = None
        return choice

    def text(self, line, x, y, color=0xFFFFFF, background=0x0E1723):
        self.lcd.setTextColor(color, background)
        self.lcd.drawString(line, x, y)

    def draw(self):
        self.lcd.fillScreen(0x0E1723)
        self.text("Physical OS", 8, 8, 0x83DFD3)
        if self.pages > 1:
            self.text("%d/%d" % (self.page + 1, self.pages), self.width - 30, 8, 0x83DFD3)
        offset = self.page * self.lines_per_page
        for row, line in enumerate(self.lines[offset:offset + self.lines_per_page]):
            self.text(line, 8, 30 + row * 16)
        if self.page + 1 < self.pages:
            self.text("A  Next page", 8, self.height - 22, 0x83DFD3)
        elif self.sending:
            self.text("Sending response", 8, self.height - 22, 0x83DFD3)
        elif self.choices and self.enabled:
            label = self.choices[self.index]["label"]
            # Page-style choice navigation keeps all three §8 choices reachable.
            self.lcd.fillRoundRect(5, self.height - 63, self.width - 10, 37, 5, 0x224554)
            for row, line in enumerate(self.wrap(label)[:2]):
                self.text(line, 8, self.height - 59 + row * 14, 0xFFFFFF, 0x224554)
            footer = "A  Change / B  Select" if len(self.choices) > 1 else "B  Select"
            self.text(footer, 8, self.height - 22, 0x83DFD3)
        elif self.choices:
            self.text("Waiting for server", 8, self.height - 22, 0x83DFD3)
        elif self.pages > 1:
            self.text("A  First page", 8, self.height - 22, 0x83DFD3)

    async def update(self):
        while True:
            M5.update()
            a, b = self.a.pressed(), self.b.pressed()
            if a and self.page + 1 < self.pages:
                self.page += 1
                self.draw()
            elif a and self.enabled and len(self.choices) > 1:
                self.index = (self.index + 1) % len(self.choices)
                self.draw()
            elif a and not self.choices and self.pages > 1:
                self.page = 0
                self.draw()
            elif b and self.enabled and self.choices and self.page + 1 == self.pages:
                self.choice = self.choices[self.index]["id"]
                self.enabled = False
                self.sending = True
                self.draw()
            await sleep_ms(15)
