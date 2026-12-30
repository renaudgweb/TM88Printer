"""A TM-T88III without printer nor paper: a fake serial port, and a decoder of what it received."""
from PIL import Image

import print_server as ps


class FakePort:
    """Replaces serial.Serial. Events change it when the printer has received that many bytes."""
    cts = False

    def __init__(self, events=()):
        self.events = sorted(events, key=lambda event: event[0])
        self.received, self.answer = b"", b""
        self.dsr = self.power = True
        self.paper_out = self.cover_open = self.error = self.unplugged = False
        self.repair_after = 3  # status requests before somebody solves the problem

    @property
    def broken(self):
        return self.paper_out or self.cover_open or self.error or not self.power

    def write(self, data):
        if self.unplugged:
            self.unplugged = False  # plugged again for the next opening
            raise OSError(5, "Input/output error")
        self.received += data
        if data.startswith(b"\x10\x04"):
            self.answer_status(data[2])
        while self.events and len(self.received) >= self.events[0][0]:
            for name, value in self.events.pop(0)[1].items():
                setattr(self, name, value)

    def answer_status(self, n):
        if n == 2 and self.broken:
            self.repair_after -= 1
            if self.repair_after < 0:
                self.power = self.dsr = True
                self.paper_out = self.cover_open = self.error = False
        flags = {2: self.cover_open * 0x04 | self.error * 0x40, 4: self.paper_out * 0x60}[n]
        self.answer = bytes([0x12 | flags]) if self.power else b""

    def read(self, _size):
        return self.answer

    def reset_input_buffer(self):
        self.answer = b""

    def flush(self):
        pass

    def close(self):
        pass


def decode(stream):
    """What comes out of the printer: a list of tickets, each one being its rows of pixels (64 bytes, 1 = black),
    then what is left uncut. A byte which is neither a command nor image data would print garbage: refused,
    unless a reset erases it before a line feed."""
    tickets, rows, stray, i, loaded = [], b"", b"", 0, None
    while i < len(stream):
        if stream[i] == 0:                               # null out of a command
            i += 1
        elif stream.startswith(b"\x1b@", i):             # reset
            stray, i = b"", i + 2
        elif stream.startswith(b"\x10\x04", i):          # status request
            i += 3
        elif stream.startswith(b"\x1bt", i):             # code page
            i += 3
        elif stream.startswith(b"\x1bd", i):             # feed lines
            rows, i = rows + bytes(64 * ps.LineHeight * stream[i + 2]), i + 3
        elif stream.startswith(b"\x1d*", i):             # store a slice
            width, height = stream[i + 2], stream[i + 3]
            assert 0 < width * height <= 1536, "slice too big for the printer"
            size = width * height * 8
            loaded = Image.frombytes("1", (height * 8, width * 8), stream[i + 4:i + 4 + size])
            i += 4 + size
        elif stream.startswith(b"\x1d/\x00", i):         # print it
            assert not stray, f"garbage {stray[:20]}"
            rows += loaded.transpose(Image.Transpose.TRANSPOSE).tobytes()
            i += 3
        elif stream.startswith(b"\x1dVB\x00", i):        # feed and cut
            assert not stray, f"garbage {stray[:20]}"
            tickets, rows, i = tickets + [rows], b"", i + 4
        else:
            stray, i = stray + stream[i:i + 1], i + 1
    assert not stray, f"garbage {stray[:20]}"
    return tickets, rows


def ink(image):
    """The rows of a 1-bit image as the printer should print them, completed to a multiple of 8."""
    return bytes(b ^ 0xFF for b in image.tobytes()) + bytes(-image.height % 8 * 64)
