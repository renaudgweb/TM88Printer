#!/usr/bin/env python3
# CatPrinter's print server, ported to the Epson TM-T88III (serial port, tm88 library)
# can be used as a raw postscript printer (a4, one page only) on localhost:9100 (needs ghostscript)
#
# status : curl localhost:5000
#
# curl -X POST localhost:5000 \
#   -F image=@/image.jpg \           # optional
#   --form-string text="hello" \     # optional (printed above the image)
#   -F size=48 \                     # optional (text size, default 20, fit = longest word fills the paper)
#   -F font=Peignot.ttf \            # optional (a font file of fonts/)
#   -F feed=100 \                    # optional (extra blank paper, in dots, rounded up to a line)
#   -F cut=0                         # optional (default 1: one request = one ticket)
import logging
import queue
import re
import socketserver
import threading
import time
import traceback
from configparser import ConfigParser
from io import BytesIO
from pathlib import Path

import PIL.Image
import PIL.ImageChops
import PIL.ImageDraw
import PIL.ImageFont
import PIL.ImageOps
from flask import Flask, abort, jsonify, request
from tm88 import BANDE, ESC, GS, LARGEUR, ErreurImprimante, Imprimante

ROOT = Path(__file__).resolve().parent
FONT_DIR = ROOT / "fonts"
DEFAULT_FONT = "Lucida_Console_Regular.ttf"

config = ConfigParser(interpolation=None)
config.read(ROOT / "app" / "config" / "config.ini")
Port = config.get("Printer", "PORT", fallback="").strip() or "/dev/ttyUSB0"
Baud = int(config.get("Printer", "BAUD", fallback="").strip() or 38400)

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024
# the monitor polls the status every 5 s: keep those requests out of the journal
logging.getLogger("werkzeug").addFilter(lambda record: '"GET / ' not in record.getMessage())

PrinterWidth = LARGEUR  # 512 dots
LineHeight = 30         # dots fed by one ESC d line (1/6 inch at 180 dpi)
MaxFeed = 255 * LineHeight
SliceHeight = 192       # rows: the 12 KB of image the printer can store
StatusInterval = 5      # seconds between two printer status requests
ReconnectDelay = 5      # seconds before opening the serial port again after an error
BusyTimeout = 60        # seconds the printer may refuse data (no paper, cover open, hot head...) during a ticket

# A ticket cut short (service restarted, paper out...) leaves the printer waiting for the rest of an image:
# it would swallow the beginning of the next one, then print the remainder as garbage. Null bytes, more of them
# than an image can still need, settle that debt (they are ignored otherwise).
Resync = bytes(BANDE * LARGEUR // 8) + ESC + b"@"

# What GET / answers. "address" is None while the printer does not answer. Replaced, never modified.
Offline = {"ready": False, "address": None, "status": {}}
state = Offline

# Tickets (list of 1-bit images, feed in dots, cut), filled by the HTTP and postscript servers,
# emptied by drive_printer().
print_queue = queue.Queue()


# --- printer -----------------------------------------------------------------

def read_status(printer):
    """Refresh `state`. True if the printer can print now."""
    global state
    try:
        flags = printer.etat()
    except ErreurImprimante:  # off, or wrong cable or speed
        new_state = Offline
    else:
        status = {
            "no_paper": flags["papier_vide"],
            "cover_open": flags["capot_ouvert"],
            "paper_low": flags["papier_presque_vide"],
            "error": flags["erreur"],
        }
        blocked = status["no_paper"] or status["cover_open"] or status["error"]
        new_state = {"ready": not blocked, "address": Port, "status": status}
    if new_state != state:
        print("printer status:", new_state if new_state["address"] else "no answer")
    state = new_state
    return state["ready"]


def cut_slices(image):
    """Split the image into slices the printer can store: [(first row, next row)].

    A joint only shows where black runs from one slice to the next. Among all the possible joints (one row
    out of eight), keep the series crossing the least black; squaring it rules the worst ones out."""
    black = image.convert("L").point(lambda p: 255 - p)
    through = PIL.ImageChops.darker(black, black.crop((0, -1, black.width, black.height - 1)))
    best = {0: (0, None)}  # joint -> (total cost, previous joint)
    for y in range(8, image.height + 1, 8):
        row = through.crop((0, y, black.width, y + 1)).histogram()[255]
        best[y] = min((best[start][0] + row ** 2 + 50, start) for start in range(max(0, y - SliceHeight), y, 8))
    slices, end = [], image.height
    while end:
        slices.append((best[end][1], end))
        end = best[end][1]
    return slices[::-1]


def print_image(printer, image):
    """Print a 1-bit image as wide as the paper.

    Imprimante.image() prints while receiving: at 38400 baud the head keeps waiting for data, and each stop
    leaves a streak in the blacks. Each slice is stored first (GS *), then printed in one go (GS /)."""
    page = PIL.Image.new("1", (image.width, -(-image.height // 8) * 8), 1)  # whole bytes, vertically
    page.paste(image)
    for top, end in cut_slices(page):
        # the printer reads column by column; 1 = black, the opposite of Pillow
        columns = page.crop((0, top, page.width, end)).transpose(PIL.Image.Transpose.TRANSPOSE)
        printer.brut(GS + b"*" + bytes([page.width // 8, (end - top) // 8])
                     + bytes(b ^ 0xFF for b in columns.tobytes()) + GS + b"/\x00")


def print_ticket(printer, images, feed, cut):
    for image in images:
        print_image(printer, image)
    if feed:
        printer.avance(-(-feed // LineHeight))
    if cut:
        printer.coupe()  # feeds the paper up to the blade first


def drive_printer():
    """Own the serial port and print the queued tickets, forever."""
    global state
    ticket, attempts = None, 0
    cut_short = False  # the beginning of a ticket is still on the paper
    last_error = None  # log a missing serial port once, not every 5 s
    while True:
        try:
            with Imprimante(Port, Baud, attente=BusyTimeout) as printer:
                if not read_status(printer):
                    while not read_status(printer):
                        time.sleep(1)
                    continue  # open again: tm88 only detects the flow control line of a printer that is ready
                last_error = None
                printer.brut(Resync)
                if cut_short:
                    printer.coupe()
                    cut_short = False
                while state["ready"]:
                    if ticket is None:
                        try:
                            ticket = print_queue.get(timeout=StatusInterval)
                        except queue.Empty:
                            pass
                    if ticket:
                        attempts += 1
                        print("sending ticket to printer")
                        print_ticket(printer, *ticket)
                        ticket, attempts = None, 0
                    read_status(printer)
        except (OSError, ErreurImprimante) as e:  # serial.SerialException is an OSError
            if str(e) != last_error:
                print(f"printer error: {e}")
            last_error = str(e)
            cut_short = cut_short or attempts > 0
            if attempts == 2:  # once more is enough: do not waste a whole roll on it
                print("ticket lost: it failed twice")
                ticket, attempts = None, 0
        except Exception:
            traceback.print_exc()
            ticket, attempts = None, 0
        else:
            continue
        state = Offline
        time.sleep(ReconnectDelay)


# --- images and text ---------------------------------------------------------

def to_bitmap(image, dither=True):
    """1-bit image exactly as wide as the paper: scaled down if wider, centered if narrower."""
    image = PIL.ImageOps.exif_transpose(image).convert("RGBA")
    if image.width < PrinterWidth:
        page = PIL.Image.new("RGBA", (PrinterWidth, image.height), "white")
        page.alpha_composite(image, ((PrinterWidth - image.width) // 2, 0))
        image = page
    return Imprimante.preparer(image, PrinterWidth, dither)


def get_wrapped_text(text: str, font: PIL.ImageFont.FreeTypeFont, line_length: int):
        lines = ['']
        for word in text.split():
            line = f'{lines[-1]} {word}'.strip()
            if font.getlength(line) <= line_length:
                lines[-1] = line
                continue
            if lines[-1]:
                lines.append('')
            # hard-break words wider than the paper (URLs, keys...)
            while font.getlength(word) > line_length:
                lo, hi = 1, len(word) - 1  # longest prefix that fits
                while lo < hi:
                    mid = (lo + hi + 1) // 2
                    if font.getlength(word[:mid]) <= line_length:
                        lo = mid
                    else:
                        hi = mid - 1
                lines[-1] = word[:lo]
                lines.append('')
                word = word[lo:]
            lines[-1] = word
        return '\n'.join(lines)

def trim(im):
    """Remove the blank rows above and below. None if there is nothing else."""
    bg = PIL.Image.new(im.mode, im.size, (255,255,255))
    diff = PIL.ImageChops.difference(im, bg)
    diff = PIL.ImageChops.add(diff, diff, 2.0)
    bbox = diff.getbbox()
    if bbox:
        return im.crop((0, bbox[1], im.width, min(bbox[3]+10, im.height))) # don't cut off the end of the image

def create_text(text, font_name=str(FONT_DIR / DEFAULT_FONT), font_size=12):
    font = PIL.ImageFont.truetype(font_name, font_size)
    lines = "\n".join(get_wrapped_text(line, font, PrinterWidth) for line in text.splitlines())
    height = PIL.ImageDraw.Draw(PIL.Image.new('RGB', (1, 1))).multiline_textbbox((0, 0), lines, font=font)[3]
    img = PIL.Image.new('RGB', (PrinterWidth, int(height) + 10), color = (255, 255, 255))
    PIL.ImageDraw.Draw(img).text((0,0), lines, fill=(0,0,0), font=font)
    return trim(img)


def fit_size(text, font_name, low=8, high=400):
    """Biggest size at which the longest word fits the paper: a banner, one big word per line if need be."""
    words = text.split()
    if not words:
        return 20

    def widest(size):
        font = PIL.ImageFont.truetype(font_name, size)
        return max(font.getlength(word) for word in words)

    # width grows with the size: guess from size 100, then adjust (hinting, kerning)
    size = max(low, min(high, int(100 * PrinterWidth / max(widest(100), 1))))
    while size > low and widest(size) > PrinterWidth:
        size -= 1
    while size < high and widest(size + 1) <= PrinterWidth:
        size += 1
    return size


# --- postscript server -------------------------------------------------------

def render_postscript(ps):
    """Turn a raw postscript job (as sent by CUPS) into a ticket. Needs ghostscript."""
    start = ps.find(b"%!PS")
    if start > 0:
        ps = ps[start:]  # drop PJL header
    if b"%%BoundingBox" not in ps:
        ps = ps.replace(b"\n", b"\n%%BoundingBox: 0 0 595 842\n",1) # hack in bounding box if not found
    ps = re.sub(b"\x1b.*?\x0a", b"", ps)
    ps = re.sub(b"@PJL.*?\x0a", b"", ps)
    ps = re.sub(b"\x1b.*?$", b"", ps)
    return [to_bitmap(PIL.Image.open(BytesIO(ps)))], 0, True


class PostscriptHandler(socketserver.StreamRequestHandler):
    timeout = 60

    def handle(self):
        print("postscript client connected")
        try:
            ps = self.rfile.read()  # until the client closes
        except TimeoutError:
            print("postscript client timed out")
            return
        try:
            ticket = render_postscript(ps)
        except Exception:
            traceback.print_exc()
            return
        print("adding postscript job to queue")
        print_queue.put(ticket)


class PostscriptServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


# --- HTTP server -------------------------------------------------------------

def form_int(name, default, low, high):
    value = request.form.get(name, "").strip()
    if not value:
        return default
    try:
        number = int(value)
    except ValueError:
        abort(400, f"{name} must be an integer")
    if not low <= number <= high:
        abort(400, f"{name} must be between {low} and {high}")
    return number


def resolve_font(name):
    """Only font files of fonts/, whatever the client sends."""
    path = FONT_DIR / Path(name).name
    if path.suffix.lower() not in (".ttf", ".otf") or not path.is_file():
        abort(400, f"unknown font: {name}")
    return str(path)


@app.errorhandler(400)
def bad_request(error):
    return f"{error.description}\n", 400


@app.route("/", methods=['GET', 'POST'])
def http_server_upload():
    if request.method == 'GET':
        return jsonify(state)

    feed = form_int("feed", 0, 0, MaxFeed)
    cut = bool(form_int("cut", 1, 0, 1))
    images = []  # build everything first: a bad request queues nothing
    if 'text' in request.form:
        font = resolve_font(request.form.get("font") or DEFAULT_FONT)
        if request.form.get("size", "").strip() == "fit":
            size = fit_size(request.form['text'], font)
        else:
            size = form_int("size", 20, 1, 1000)
        text = create_text(request.form['text'], font, size)
        if text:  # None for a blank text
            images.append(to_bitmap(text, dither=False))
    if 'image' in request.files:
        try:
            images.append(to_bitmap(PIL.Image.open(request.files['image'].stream)))
        except (OSError, ValueError, PIL.Image.DecompressionBombError) as e:
            abort(400, f"invalid image: {e}")
    print_queue.put((images, feed, cut))
    return "Sent to printer queue\n"


if __name__ == "__main__":
    postscript_server = PostscriptServer(("localhost", 9100), PostscriptHandler)
    threading.Thread(target=postscript_server.serve_forever, daemon=True).start()
    threading.Thread(target=drive_printer, daemon=True).start()
    app.run()
