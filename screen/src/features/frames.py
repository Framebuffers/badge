"""Keeps the display open and draws the images sent by another program.

Each line of stdin is a JSON with an image of 250x122 pixels, as a PNG in base64:

    {"mode": "full", "image": "..."}

"full" flashes and leaves the screen clean. "partial" is quick, but leaves traces.
Each image gets one line in stdout once it is on the screen:

    {"ok": true}   or   {"ok": false, "error": "..."}

It ends when stdin closes or with SIGTERM.
"""
import base64
import io
import json
import logging
import signal
import sys

from PIL import Image

from ..hw import EPD

logger = logging.getLogger(__name__)


def show_frames(epd: EPD) -> None:
    signal.signal(signal.SIGTERM, _stop)
    epd.init()
    shown = None  # what is on the screen, if known

    try:
        for line in sys.stdin:
            try:
                mode, buffer = _read_frame(epd, line)
                previous, shown = shown, None
                _draw(epd, mode, previous, buffer)
                shown = buffer
                answer = {'ok': True}
            except Exception as e:
                logger.exception('Frame not drawn')
                answer = {'ok': False, 'error': str(e) or type(e).__name__}
            print(json.dumps(answer), flush=True)
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        epd.sleep()


def _read_frame(epd: EPD, line: str) -> tuple[str, bytearray]:
    frame = json.loads(line)
    mode = frame['mode']
    if mode not in ('full', 'partial'):
        raise ValueError(f'unknown mode: {mode}')

    img = Image.open(io.BytesIO(base64.b64decode(frame['image'])))
    if img.size != (epd.height, epd.width):
        raise ValueError(f'the image is {img.width}x{img.height}, not {epd.height}x{epd.width}')

    return mode, epd.getbuffer(img)


def _draw(epd: EPD, mode: str, previous: bytearray | None, buffer: bytearray) -> None:
    """Without knowing what is on the screen, a partial refresh would leave a mix of both images."""
    if mode == 'full' or previous is None:
        epd.init_registers()
        epd.displayPartBaseImage(buffer)
    else:
        epd.display_change(previous, buffer)
    epd.rest()  # the panel can be damaged if it is left awake


def _stop(signum, frame):
    sys.exit(0)
