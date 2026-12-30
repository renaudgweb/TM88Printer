import io
import queue
import random
import shutil
import socket
import sys
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import PIL.Image
import PIL.ImageFont
import tm88

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import print_server as ps  # noqa: E402
from fake_printer import FakePort, decode, ink  # noqa: E402

PS_DOC = (
    b"\x1b%-12345X@PJL JOB\n"
    b"%!PS-Adobe-3.0\n"
    b"/Helvetica findfont 48 scalefont setfont 72 720 moveto (Hello) show showpage\n"
    b"\x1b%-12345X"
)


def noise(height, seed=1):
    rnd = random.Random(seed)
    return PIL.Image.frombytes("1", (ps.PrinterWidth, height), rnd.randbytes(ps.PrinterWidth // 8 * height))


def drain_queue():
    tickets = []
    while not ps.print_queue.empty():
        tickets.append(ps.print_queue.get_nowait())
    return tickets


class Stop(BaseException):
    """Ends drive_printer(), which only catches Exception."""


class DriverTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(setattr, ps, "state", ps.Offline)

    def drive(self, port, *tickets):
        """Print the tickets, then return the decoded paper and the logs."""
        jobs, output = mock.Mock(), io.StringIO()
        jobs.get.side_effect = [*tickets, queue.Empty, Stop]
        with (
            mock.patch.object(tm88.serial, "Serial", lambda *a, **k: port),
            mock.patch.multiple(ps, print_queue=jobs, Baud=10**9, BusyTimeout=0.05, ReconnectDelay=0),
            mock.patch.object(ps.time, "sleep"),
            redirect_stdout(output),
            self.assertRaises(Stop),
        ):
            ps.drive_printer()
        return *decode(port.received), output.getvalue()

    def test_pixels_reach_the_paper_unchanged(self):
        for image in (noise(8), noise(301), PIL.Image.new("1", (512, 999)), PIL.Image.new("1", (512, 1), 1)):
            with self.subTest(size=image.size):
                tickets, rest, _ = self.drive(FakePort(), ([image], 0, True))
                self.assertEqual((tickets, rest), ([ink(image)], b""))

    def test_joints_avoid_the_black(self):
        image = PIL.Image.new("1", (512, 400))
        image.paste(1, (0, 100, 512, 112))
        self.assertIn(104, [end for _, end in ps.cut_slices(image)])

    def test_cut_0_goes_on_with_the_same_ticket(self):
        a, b = noise(16, 1), noise(24, 2)
        tickets, rest, _ = self.drive(FakePort(), ([a], 0, False), ([b], 0, True), ([a], 0, False))
        self.assertEqual((tickets, rest), ([ink(a) + ink(b)], ink(a)))

    def test_feed_is_rounded_up_to_a_line(self):
        tickets, _, _ = self.drive(FakePort(), ([], 100, True))
        self.assertEqual(tickets, [bytes(64 * 120)])

    def test_nothing_is_sent_until_the_printer_is_ready(self):
        for problem in ({"paper_out": True}, {"cover_open": True}, {"error": True}, {"power": False}):
            with self.subTest(problem=problem):
                port = FakePort([(0, {**problem, "dsr": False})])
                queued = []
                get_state = lambda: queued.append(ps.state["ready"])  # noqa: E731
                with mock.patch.object(ps, "print_ticket", side_effect=lambda *a: get_state()):
                    self.drive(port, ([noise(8)], 0, True))
                self.assertEqual(queued, [True])
                self.assertLess(port.repair_after, 0)

    def test_ticket_cut_short_is_printed_again_in_full(self):
        image, following = noise(600), noise(40, 2)
        # in the resync, in the first slice, at its end, in the last one
        for received in (5000, 17000, 28650, 50000):
            for problem in ({"paper_out": True, "dsr": False}, {"cover_open": True, "dsr": False}, {"unplugged": True}):
                with self.subTest(received=received, problem=problem):
                    port = FakePort([(received, problem)])
                    tickets, rest, _ = self.drive(port, ([image], 0, True), ([following], 0, True))
                    self.assertEqual((tickets[-2:], rest), ([ink(image), ink(following)], b""))
                    self.assertLessEqual(len(tickets), 3)

    def test_ticket_failing_twice_is_dropped(self):
        image, following = noise(600), noise(40, 2)
        port = FakePort([(20000, {"unplugged": True}), (60000, {"unplugged": True})])
        tickets, _, logs = self.drive(port, ([image], 0, True), ([following], 0, True))
        self.assertIn("ticket lost", logs)
        self.assertNotIn(ink(image), tickets)
        self.assertEqual(tickets[-1], ink(following))

    def test_bug_drops_the_ticket_and_the_next_one_is_printed(self):
        with mock.patch.object(ps.traceback, "print_exc"):
            tickets, _, _ = self.drive(FakePort(), (["not an image"], 0, True), ([noise(8)], 0, True))
        self.assertEqual(tickets, [ink(noise(8))])

    def test_status(self):
        port = FakePort()
        with mock.patch.object(tm88.serial, "Serial", lambda *a, **k: port), redirect_stdout(io.StringIO()):
            with tm88.Imprimante() as printer:
                self.assertTrue(ps.read_status(printer))
                self.assertEqual(ps.state, {"ready": True, "address": ps.Port, "status": {
                    "no_paper": False, "cover_open": False, "paper_low": False, "error": False}})
                port.paper_out = True
                self.assertFalse(ps.read_status(printer))
                self.assertTrue(ps.state["status"]["no_paper"])
                port.power = False
                self.assertFalse(ps.read_status(printer))
                self.assertIsNone(ps.state["address"])


class BitmapTest(unittest.TestCase):
    def test_narrow_image_is_centered_and_unchanged(self):
        image = PIL.Image.new("1", (100, 20))
        bitmap = ps.to_bitmap(image)
        self.assertEqual((bitmap.mode, bitmap.size), ("1", (ps.PrinterWidth, 20)))
        self.assertEqual(bitmap.convert("L").point(lambda p: 255 - p).getbbox(), (206, 0, 306, 20))

    def test_wide_image_is_scaled_down(self):
        self.assertEqual(ps.to_bitmap(PIL.Image.new("RGB", (1024, 300))).size, (512, 150))

    def test_photo_is_turned_the_right_way_up(self):
        exif = PIL.Image.Exif()
        exif[0x0112] = 6
        buffer = io.BytesIO()
        PIL.Image.new("RGB", (400, 200)).save(buffer, "JPEG", exif=exif)
        self.assertEqual(ps.to_bitmap(PIL.Image.open(buffer)).size, (512, 400))


class TextTest(unittest.TestCase):
    font = PIL.ImageFont.truetype(str(ps.FONT_DIR / ps.DEFAULT_FONT), 20)

    def test_short_text_is_unchanged(self):
        self.assertEqual(ps.get_wrapped_text("hello world", self.font, ps.PrinterWidth), "hello world")

    def test_long_words_are_split_to_fit(self):
        text = "short " + "x" * 200 + " end"
        wrapped = ps.get_wrapped_text(text, self.font, ps.PrinterWidth)
        self.assertEqual(wrapped.replace("\n", "").replace(" ", ""), text.replace(" ", ""))
        self.assertTrue(all(self.font.getlength(line) <= ps.PrinterWidth for line in wrapped.split("\n")))

    def test_every_font_draws_letters_and_digits(self):
        def drawn(text, path):
            image = ps.create_text(text, str(path), 24)  # None when nothing was drawn
            return image.tobytes() if image else b""

        for path in ps.FONT_DIR.glob("*.ttf"):
            with self.subTest(font=path.name):
                # U+FFFF is in no font: it is drawn as the "missing" glyph (a box, or nothing)
                self.assertNotEqual(drawn("AZ09", path), drawn("\uffff" * 4, path))

    def test_text_stays_on_the_left(self):
        image = ps.to_bitmap(ps.create_text("I", font_size=40), dither=False)
        self.assertLess(image.convert("L").point(lambda p: 255 - p).getbbox()[2], 40)

    def test_fit_size_fills_the_paper_with_the_longest_word(self):
        path = str(ps.FONT_DIR / "Peignot.ttf")
        size = ps.fit_size("Joyeux anniversaire Marie", path)
        width = lambda s: PIL.ImageFont.truetype(path, s).getlength("anniversaire")  # noqa: E731
        self.assertLessEqual(width(size), ps.PrinterWidth)
        self.assertGreater(width(size + 1), ps.PrinterWidth)
        self.assertEqual(ps.fit_size("i", path), 400)  # capped
        self.assertEqual(ps.fit_size("   ", path), 20)

    def test_long_text_is_not_truncated(self):
        image = ps.create_text("line\n" * 400, str(ps.FONT_DIR / ps.DEFAULT_FONT), 20)
        self.assertGreater(image.height, 5000)


class HttpTest(unittest.TestCase):
    def setUp(self):
        self.client = ps.app.test_client()
        drain_queue()

    def post(self, **data):
        self.assertEqual(self.client.post("/", data=data).status_code, 200)
        (ticket,) = drain_queue()  # one request = one ticket
        return ticket

    def test_status_without_printer(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.get_json()["address"])

    def test_text_feed_and_cut(self):
        images, feed, cut = self.post(text="hello", font="Peignot.ttf", feed="100")
        self.assertEqual(([i.width for i in images], feed, cut), ([ps.PrinterWidth], 100, True))
        self.assertIs(self.post(text="hello", cut="0")[2], False)

    def test_fit_size_text(self):
        self.assertGreater(self.post(text="Miaou", font="Peignot.ttf", size="fit")[0][0].height, 100)

    def test_blank_text_prints_nothing(self):
        self.assertEqual(self.post(text=" \n", cut="0"), ([], 0, False))

    def test_text_is_above_the_transparent_image(self):
        buffer = io.BytesIO()
        PIL.Image.new("RGBA", (512, 50), (0, 0, 0, 0)).save(buffer, "PNG")
        text, image = self.post(text="hello", image=(io.BytesIO(buffer.getvalue()), "x.png"))[0]
        self.assertEqual(text.getextrema(), (0, 255))
        self.assertEqual((image.height, image.getextrema()), (50, (255, 255)))  # white, not black

    def test_bad_requests_queue_nothing(self):
        for data in (
            {"feed": "abc"},
            {"feed": "-100"},
            {"feed": str(ps.MaxFeed + 1)},
            {"cut": "2"},
            {"text": "x", "size": "0"},
            {"text": "x", "size": "abc"},
            {"text": "x", "font": "../../etc/passwd"},
            {"text": "x", "font": "missing.ttf"},
            {"text": "x", "image": (io.BytesIO(b"not an image"), "x.png")},
        ):
            with self.subTest(data=data):
                self.assertEqual(self.client.post("/", data=data).status_code, 400)
                self.assertEqual(drain_queue(), [])


@unittest.skipUnless(shutil.which("gs"), "ghostscript is not installed")
class PostscriptTest(unittest.TestCase):
    def test_server_turns_postscript_into_a_ticket(self):
        drain_queue()
        with ps.PostscriptServer(("localhost", 0), ps.PostscriptHandler) as server, redirect_stdout(io.StringIO()):
            threading.Thread(target=server.serve_forever, daemon=True).start()
            with socket.create_connection(server.server_address) as client:
                client.sendall(PS_DOC)
            (image,), feed, cut = ps.print_queue.get(timeout=20)
            server.shutdown()
        self.assertEqual((image.width, feed, cut), (ps.PrinterWidth, 0, True))
        self.assertEqual(image.getextrema(), (0, 255))


if __name__ == "__main__":
    unittest.main()
