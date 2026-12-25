"""Tests the frames command and the driver under it, with a fake panel instead of the hardware.

Run from the screen folder: python -m unittest test.test_frames
"""
import base64
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).parent.parent

# Stands in for spidev and gpiozero. It keeps the panel's two memories, and writes down what it shows.
FAKE_HARDWARE = textwrap.dedent('''
    import json, sys, types
    pins, state = {}, {'command': None, 'data': b'', 'asleep': False, 'ram': {}, 'opened': 0}

    def note(**event):
        with open('LOG', 'a') as log:
            log.write(json.dumps(event) + '\\n')

    def finish():
        command, data = state['command'], state['data']
        if command in (0x24, 0x26):
            state['ram'][command] = data.hex()
        if command == 0x22:
            state['update'] = data[0]
        if command == 0x20:
            note(show=state['update'], new=state['ram'].get(0x24), old=state['ram'].get(0x26))
        if command == 0x10:
            state['asleep'] = True
            note(asleep=True)

    class LED:
        def __init__(self, pin):
            if pin in pins:
                raise RuntimeError(f'pin {pin} is already in use')
            pins[pin] = self
            self.pin, self.value = pin, 0
        def on(self):
            if self.pin == 17 and not self.value:
                state['asleep'] = False
            self.value = 1
        def off(self): self.value = 0
        def close(self):
            del pins[self.pin]
            if not pins:
                note(released=True)

    class Button(LED):
        def __init__(self, pin, pull_up): super().__init__(pin)

    class SpiDev:
        def open(self, bus, device): pass
        def close(self): pass
        def writebytes(self, data):
            if pins[25].value:
                state['data'] += bytes(data)
                if state['command'] == 0x10: finish()
                return
            if state['asleep']:
                if data != [0x10]:
                    note(error=f'command {data} while asleep')
                return
            if state['command'] not in (0x10, 0x20): finish()
            state['command'], state['data'] = data[0], b''
            if data[0] == 0x20: finish()
        writebytes2 = writebytes

    modules = {name: types.ModuleType(name) for name in
               ('spidev', 'gpiozero', 'gpiozero.pins', 'gpiozero.pins.lgpio')}
    modules['spidev'].SpiDev = SpiDev
    modules['gpiozero'].LED, modules['gpiozero'].Button = LED, Button
    modules['gpiozero'].Device = type('Device', (), {})
    modules['gpiozero.pins.lgpio'].LGPIOFactory = object
    sys.modules.update(modules)
    sys.path.insert(0, 'ROOT')
    sys.argv = ['badge', 'frames']
    from src import cli
    cli.kill_display_processes = lambda: None
    cli.main()
''')


def picture(dot: int) -> Image.Image:
    img = Image.new('1', (250, 122), 255)
    img.putpixel((dot, 5), 0)
    return img


def expected(img: Image.Image) -> str:
    return img.rotate(270, expand=True).tobytes().hex()


def frame(mode: str, img: Image.Image) -> str:
    file = io.BytesIO()
    img.save(file, 'PNG')
    return json.dumps({'mode': mode, 'image': base64.b64encode(file.getvalue()).decode()})


class FramesTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.log = os.path.join(folder.name, 'log')
        code = FAKE_HARDWARE.replace('LOG', self.log).replace('ROOT', str(ROOT))
        self.process = subprocess.Popen([sys.executable, '-c', code], text=True, stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.addCleanup(self.process.communicate)
        self.addCleanup(self.process.kill)

    def send(self, line: str) -> dict:
        self.process.stdin.write(line + '\n')
        self.process.stdin.flush()
        return json.loads(self.process.stdout.readline())

    def events(self) -> list[dict]:
        with open(self.log) as log:
            return [json.loads(line) for line in log]

    def shown(self) -> list[tuple]:
        return [(e['show'], e['new'], e['old']) for e in self.events() if 'show' in e]

    def test_draws_and_sleeps(self):
        """What: each image reaches the panel, which sleeps after each one.
        Input: full, partial, full, and then stdin closes.
        Expected: partial images are compared with the previous one, and the pins are released.
        Fails if: the panel stays awake, the pins are opened twice, or it exits with an error."""
        a, b, c = picture(1), picture(2), picture(3)
        for line in (frame('full', a), frame('partial', b), frame('full', c)):
            self.assertEqual(self.send(line), {'ok': True})
        self.process.stdin.close()
        self.assertEqual(self.process.wait(10), 0)

        a, b, c = expected(a), expected(b), expected(c)
        self.assertEqual(self.shown(), [(0xF7, a, a), (0xFF, b, a), (0xF7, c, c)])
        events = self.events()
        self.assertFalse([e for e in events if 'error' in e])
        for i, event in enumerate(events):
            if 'show' in event:
                self.assertEqual(events[i + 1], {'asleep': True})
        self.assertEqual(events[-1], {'released': True})

    def test_bad_frames(self):
        """What: a bad line gets an error, and the next image is drawn.
        Input: broken JSON, a wrong size, a wrong mode, and then a partial image as the first one.
        Expected: three errors, and a full refresh, because nothing was on the screen.
        Fails if: one bad line ends the program."""
        for line in ('{', frame('full', Image.new('1', (10, 10))), frame('fast', picture(1))):
            answer = self.send(line)
            self.assertFalse(answer['ok'])
            self.assertTrue(answer['error'])
        self.assertEqual(self.send(frame('partial', picture(1))), {'ok': True})
        self.assertEqual([update for update, _, _ in self.shown()], [0xF7])

    def test_sigterm(self):
        """What: SIGTERM ends it cleanly.
        Input: one image, and then SIGTERM while it waits.
        Expected: exit code 0 and the pins released.
        Fails if: the panel stays powered after the client stops it."""
        self.send(frame('full', picture(1)))
        self.process.send_signal(signal.SIGTERM)
        self.assertEqual(self.process.wait(10), 0)
        self.assertEqual(self.events()[-1], {'released': True})


if __name__ == '__main__':
    unittest.main()
