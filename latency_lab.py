#!/usr/bin/env python3
"""HB9IIU DATV Latency Lab — PyQt6"""

import sys
import os
import json
import tempfile
import time
import io
import ctypes
import threading
import queue
import functools
import numpy as np
import cv2
from collections import deque
from PyQt6.QtWidgets import (QInputDialog, QMessageBox, 
    QApplication, QMainWindow, QWidget, QHBoxLayout, QVBoxLayout,
    QLabel, QPushButton, QLineEdit, QSplitter, QSizePolicy, QSpinBox, QDoubleSpinBox, QComboBox, QSlider, QStackedWidget, QProgressBar,
)
from PyQt6.QtCore import Qt, QTimer, QRect, QProcess, QProcessEnvironment, QUrl, QPointF, pyqtSignal
from PyQt6.QtWebSockets import QWebSocket, QWebSocketHandshakeOptions
from PyQt6.QtGui import QPixmap, QImage, QPainter, QColor, QPen, QPolygonF, QFont
from PIL import Image, ImageDraw, ImageFont
from lagcast_audio import AudioCard
from lagcast_help import HelpDialog, VERSION, save_setting, show_at_startup

try:
    import vlc as libvlc
    VLC_OK = True
except (ImportError, OSError):
    libvlc = None
    VLC_OK = False

# ── Configuration ─────────────────────────────────────────────────────────────
UPDATE_HZ    = 10
CAPTURE_HZ   = 20
N_DATA_BITS  = 40           # 32 bits of milliseconds (49 days) + 8 bits CRC
N_TIME_BITS  = 32
N_SYNC_BITS  = 8
TOTAL_BLOCKS = N_SYNC_BITS + N_DATA_BITS
GEN_SIZE     = 500          # reference size for marker generation
MAX_HISTORY  = 600          # max latency samples kept

APP_START = time.perf_counter()

SETTINGS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "settings.json")


def load_callsign():
    """The saved callsign, "" if the user chose none, None if they were never asked."""
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            return str(json.load(f)["callsign"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


CALLSIGN = load_callsign() or ""


def app_name() -> str:
    return f"{CALLSIGN}  LAGCAST" if CALLSIGN else "LAGCAST"
BLOCK_W   = GEN_SIZE // TOTAL_BLOCKS
STRIP_H   = max(40, GEN_SIZE // 6)
QUIET     = 20           # dark margin below the barcode, keeps bright surroundings from merging with its outline
STRIP_Y   = GEN_SIZE - STRIP_H - QUIET

# ── Dark stylesheet ───────────────────────────────────────────────────────────
DARK = """
* {
    background-color: #111111;
    color: #eeeeee;
    font-family: 'Consolas', 'Courier New', monospace;
}
QSplitter::handle          { background: #252525; width: 2px; height: 2px; }
QPushButton {
    background: #252525; color: #aaaaaa;
    border: 1px solid #333333; border-radius: 4px;
    padding: 5px 16px; font-size: 17px; min-width: 80px;
}
QPushButton:hover   { background: #2f2f2f; }
QPushButton:pressed { background: #1a1a1a; }
QPushButton:disabled { color: #3a3a3a; border-color: #252525; }
QPushButton#start { background: #162216; color: #4caf50; border-color: #265026; }
QPushButton#stop  { background: #221616; color: #f44336; border-color: #502626; }
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox {
    background: #1a1a1a; border: 1px solid #333;
    border-radius: 3px; padding: 4px 8px; font-size: 17px;
}
"""

# ── Binary stripe helpers ─────────────────────────────────────────────────────
# pop-up windows: big enough to read
DARK += """
QInputDialog QLabel, QMessageBox QLabel { font-size:26px; }
QInputDialog QLineEdit { font-size:34px; padding:10px; min-width:560px; }
QInputDialog QPushButton, QMessageBox QPushButton { font-size:26px; padding:10px 36px; min-width:120px; }
"""

def _ms_from_t(t: float) -> int:  return int((t - APP_START) * 1000)
def _t_from_ms(ms: int) -> float: return APP_START + ms / 1000.0


def _crc8(value: int) -> int:
    crc = 0xFF
    for byte in value.to_bytes(4, "little"):
        crc ^= byte
        for _ in range(8):
            crc = ((crc << 1) ^ 0x07 if crc & 0x80 else crc << 1) & 0xFF
    return crc


@functools.lru_cache(maxsize=None)
def font(size, name="segoeui.ttf"):
    try:
        return ImageFont.truetype(name, size)
    except OSError:
        return ImageFont.load_default(size=size)


def make_marker_pixmap(t: float, frame: int, overlay=None) -> QPixmap:
    """overlay: None, or (average latency in s, lip sync offset in s or None) shown instead of the big text."""
    W = H = GEN_SIZE
    img  = Image.new("L", (W, H), 18)
    draw = ImageDraw.Draw(img)

    def centred(y, text, f, fill):
        draw.text((W / 2, y), text, fill=fill, font=f, anchor="ma")

    # Header
    draw.rectangle([0, 0, W, 76], fill=38)
    # Clock: seconds and hundredths from the same clock
    wall = time.time()
    ts = time.strftime("%H:%M:%S", time.localtime(wall)) + f".{int(wall * 100) % 100:02d}"
    centred(92, ts, font(84), 255)

    # Explanation for viewers
    big, small = font(23), font(19)
    if overlay is None:
        centred(209, "How long does it take for live video", big, 215)
        centred(238, "to get from my camera, via a satellite", big, 215)
        centred(267, "36,000 km away, back to my screen?", big, 215)
    centred(314, "The barcode contains the time, so my computer", small, 140)
    centred(339, "can measure the total delay: encoding, modulation,", small, 140)
    centred(364, "the trip through space, and decoding.", small, 140)

    draw.rectangle([0, STRIP_Y - 2, W, STRIP_Y], fill=220)

    ms = _ms_from_t(t) & 0xFFFFFFFF
    payload = ms | (_crc8(ms) << N_TIME_BITS)
    for i in range(N_SYNC_BITS):
        c = 0 if i % 2 == 0 else 255
        draw.rectangle([i * BLOCK_W, STRIP_Y, i * BLOCK_W + BLOCK_W - 1, STRIP_Y + STRIP_H - 1], fill=c)
    for i in range(N_DATA_BITS):
        c = 255 if (payload >> i) & 1 else 0
        x = (N_SYNC_BITS + i) * BLOCK_W
        draw.rectangle([x, STRIP_Y, x + BLOCK_W - 1, STRIP_Y + STRIP_H - 1], fill=c)

    # Bright outline: this is what the reader looks for to locate the barcode
    draw.rectangle([0, STRIP_Y, W - 1, STRIP_Y + STRIP_H - 1], outline=220, width=2)

    # Header text and branding, last because it is the only part in colour
    img  = img.convert("RGB")
    draw = ImageDraw.Draw(img)
    if overlay is not None:
        latency, lip = overlay
        orange, green, grey = (255, 152, 0), (76, 175, 80), (150, 150, 150)
        columns = [(W // 4, W // 2) if lip is not None else (W // 2, W)]
        if lip is not None:
            columns = [(W // 4, W // 2), (W * 3 // 4, W // 2)]

        def column(x, label, value, color, vsize=66):
            draw.text((x, 198), label, fill=grey, font=font(19, "segoeuib.ttf"), anchor="ma")
            size = vsize
            while size > 30 and draw.textlength(value, font=font(size, "segoeuib.ttf")) > W // 2 - 20:
                size -= 2
            draw.text((x, 224), value, fill=color, font=font(size, "segoeuib.ttf"), anchor="ma")

        column(columns[0][0], "LATENCY", f"{latency:.2f} s", orange)
        if lip is not None:
            if abs(lip) < 0.05:
                column(columns[1][0], "LIP SYNC", "In sync", green)
            else:
                value = f"{abs(lip):.2f} s" if abs(lip) >= 0.95 else f"{abs(lip) * 1000:.0f} ms"
                column(columns[1][0], "LIP SYNC \u00b7 SOUND " + ("LATE" if lip > 0 else "EARLY"), value, orange)
    call = f"{CALLSIGN}  " if CALLSIGN else ""
    size = 31                               # smaller if a long callsign would run into LIVE
    while size > 16 and draw.textlength(app_name(), font=font(size, "segoeuib.ttf")) > W - 135:
        size -= 1
    bold = font(size, "segoeuib.ttf")
    x = 18
    draw.text((x, 6), call, fill=(255, 255, 255), font=bold)
    x += draw.textlength(call, font=bold)
    draw.text((x, 6), "LAGCAST", fill=(255, 152, 0), font=bold)
    x += draw.textlength("LAGCAST", font=bold)
    draw.text((x + 2, 9), "TM", fill=(255, 152, 0), font=font(max(9, size * 2 // 5), "segoeuib.ttf"))
    draw.text((18, 45), "DATV Latency Meter  \u00b7  by HB9IIU", fill=(165, 165, 165), font=font(17))
    on = frame // 5 % 2 == 0
    draw.ellipse([W - 86, 25, W - 74, 37], fill=(244, 50, 45) if on else (110, 30, 28))
    draw.text((W - 66, 18), "LIVE", fill=(230, 230, 230), font=font(19, "segoeuib.ttf"))

    return QPixmap.fromImage(QImage(img.tobytes(), W, H, 3 * W, QImage.Format.Format_RGB888).copy())


class MarkerReader:
    """Finds the barcode anywhere in a video frame (scaled, rotated a bit, in perspective).

    Remembers where it last found it, so most frames need no search at all.
    """

    W = GEN_SIZE
    WARMUP     = 15     # frames spent finding the largest barcode before anything is measured
    RESCAN     = 30     # search the whole frame at least this often
    GIVE_UP    = 150    # failed frames in a row before assuming the camera was moved
    MIN_AREA   = 0.5    # anything smaller than this share of the main barcode is a copy of it

    def __init__(self):
        self._start_over()

    def _start_over(self):
        self._quad   = None
        self._area   = 0.0      # size of the main (largest) barcode seen
        self._frames = 0
        self._failed = 0

    def decode(self, gray: np.ndarray) -> float:
        """Return the perf_counter value encoded in the barcode, or -1.0.

        A camera filming this screen also sees smaller, older copies of the barcode
        (picture in picture in picture). Only the largest one may be read, even if
        that means reading nothing from this frame.
        """
        self._frames += 1
        warming = self._frames <= self.WARMUP
        if self._quad is not None and not warming and self._frames % self.RESCAN:
            ok, ms = self._read(gray, self._quad)
            if ms is not None:
                self._failed = 0
                return _t_from_ms(ms)

        found = []
        for quad in self._candidates(gray):
            ok, ms = self._read(gray, quad)
            if ok:      # looks like a barcode, whether or not its checksum is right
                area = cv2.contourArea(quad)
                found.append((area, quad, ms))
                self._area = max(self._area, area)
        for area, quad, ms in sorted(found, key=lambda c: c[0], reverse=True):
            if ms is not None and area >= self.MIN_AREA * self._area:
                self._quad, self._failed = quad, 0
                return -1.0 if warming else _t_from_ms(ms)

        self._failed += 1
        if self._failed > self.GIVE_UP:
            self._start_over()
        return -1.0

    @staticmethod
    def _candidates(gray):
        h, w = gray.shape
        y = STRIP_Y * h / GEN_SIZE
        y2 = (STRIP_Y + STRIP_H) * h / GEN_SIZE
        yield np.float32([[0, y], [w, y], [w, y2], [0, y2]])   # barcode fills the frame
        for thr in (150, 170, 190, 130, 110, 90, 50):
            _, b = cv2.threshold(gray, thr, 255, cv2.THRESH_BINARY)
            contours, _ = cv2.findContours(b, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
            for c in sorted(contours, key=cv2.contourArea, reverse=True)[:40]:
                if cv2.contourArea(c) < 0.003 * w * h:
                    break
                q = cv2.approxPolyDP(cv2.convexHull(c), 0.02 * cv2.arcLength(c, True), True)
                if len(q) != 4:
                    continue
                q = q.reshape(4, 2).astype(np.float32)
                sm, df = q.sum(1), q[:, 0] - q[:, 1]
                q = np.float32([q[sm.argmin()], q[df.argmax()], q[sm.argmax()], q[df.argmin()]])
                aspect = np.linalg.norm(q[1] - q[0]) / max(1.0, np.linalg.norm(q[3] - q[0]))
                if 3.5 < aspect < 10:
                    yield q

    def _read(self, gray, quad):
        """(sync pattern found, milliseconds or None if the checksum is wrong)"""
        W, H = self.W, STRIP_H
        M = cv2.getPerspectiveTransform(quad, np.float32([[0, 0], [W, 0], [W, H], [0, H]]))
        r = cv2.warpPerspective(gray, M, (W, H))
        v = np.array([np.median(r[int(H * .36):int(H * .66),
                                  i * BLOCK_W + 4:i * BLOCK_W + 7]) for i in range(TOTAL_BLOCKS)])
        black, white = np.median(v[0:N_SYNC_BITS:2]), np.median(v[1:N_SYNC_BITS:2])
        if white - black < 40:
            return False, None
        bits = (v > (black + white) / 2).astype(int)
        if list(bits[:N_SYNC_BITS]) != [0, 1] * (N_SYNC_BITS // 2):
            return False, None
        payload = sum(int(x) << i for i, x in enumerate(bits[N_SYNC_BITS:]))
        ms = payload & 0xFFFFFFFF
        return True, (ms if _crc8(ms) == payload >> N_TIME_BITS else None)


# ── Generator panel ───────────────────────────────────────────────────────────
class GeneratorPanel(QWidget):
    def __init__(self):
        super().__init__()
        self._frame = 0
        self.overlay = lambda: None     # set by the main window: what to show instead of the big text
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._img_label = QLabel()
        self._img_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._img_label.setStyleSheet("background:#111;")
        self._img_label.setMinimumSize(1, 1)    # or the picture keeps the window from shrinking
        self._img_label.setSizePolicy(QSizePolicy.Policy.Expanding,
                                       QSizePolicy.Policy.Expanding)
        layout.addWidget(self._img_label)

        self._timer = QTimer()
        self._timer.timeout.connect(self._tick)
        self._timer.start(1000 // UPDATE_HZ)

    def _tick(self):
        t = time.perf_counter()
        self._frame += 1
        px = make_marker_pixmap(t, self._frame, self.overlay())
        s  = self._img_label.size()
        self._img_label.setPixmap(
            px.scaled(s, Qt.AspectRatioMode.KeepAspectRatio,
                      Qt.TransformationMode.SmoothTransformation)
        )


# ── Tuner list ────────────────────────────────────────────────────────────────
TUNER_HELPER = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "tuner_helper", "dist", "TunerHelper.exe")


TUNER_UDP_PORT = 12399
TRANSPONDER_OFFSET_MHZ = 8089.5     # QO-100 wideband: downlink = uplink + 8089.5 MHz
SCAN_LOW_KHZ, SCAN_HIGH_KHZ = 2403000, 2409500      # QO-100 wideband uplink, above the beacon


def scan_step_khz(rate_ks: int) -> int:
    return 125 if rate_ks <= 250 else 250 if rate_ks <= 500 else 500


class TunerBar(QWidget):
    """Lists the connected tuners and tunes one. The hardware work is done by TunerHelper.exe."""

    mode_changed = pyqtSignal()
    scan_started = pyqtSignal()
    scan_progress = pyqtSignal(int, int, int)   # kHz, step, steps
    scan_ended = pyqtSignal(str)                # message for the user

    HINTS = {False: "Click a signal in the spectrum to tune",     # by mode: is it Local?
             True:  "Press Scan to find your transmitter"}

    def __init__(self, on_tune, on_stop):
        super().__init__()
        self._on_tune = on_tune     # called with the stream URL once tuning has started
        self._on_stop = on_stop     # called when the tuner has been released
        self.setFixedHeight(190)
        self.setStyleSheet("QLabel, QPushButton, QComboBox, QSpinBox, QDoubleSpinBox { font-size:20px; }")
        col = QVBoxLayout(self)
        col.setContentsMargins(12, 8, 12, 8)
        col.setSpacing(6)

        row = QHBoxLayout()
        row.setSpacing(6)
        row.addWidget(QLabel("Tuner"))
        self.combo = QComboBox()
        row.addWidget(self.combo, 1)
        self._btn = QPushButton("Refresh")
        self._btn.setFixedWidth(130)
        self._btn.clicked.connect(self.refresh)
        row.addWidget(self._btn)
        col.addLayout(row)

        row = QHBoxLayout()
        row.setSpacing(6)
        self.mode = QComboBox()
        self.mode.addItems(["QO-100", "Local"])
        self.mode.setFixedWidth(125)
        self.mode.setToolTip("QO-100: receive the downlink through the LNB.\nLocal: receive your transmitter directly, on the uplink frequency, without LNB.")
        self.mode.currentIndexChanged.connect(self._mode_switched)
        row.addWidget(self.mode)
        # defaults: the QO-100 DATV beacon
        self.freq = QDoubleSpinBox()
        self.freq.setDecimals(3)
        self.freq.setRange(100, 13000)
        self.freq.setSingleStep(0.25)
        self.freq.setValue(10491.500)
        self.freq.setSuffix(" MHz")
        self.freq.setMinimumWidth(178)
        self.freq.hide()
        self.rate = QSpinBox()
        self.rate.setRange(20, 10000)
        self.rate.setValue(1500)
        self.rate.setSuffix(" kS/s")
        self.rate.setMinimumWidth(135)
        self.rate.hide()
        self._lnb_label = QLabel("LNB")
        row.addWidget(self._lnb_label)
        self.lnb = QDoubleSpinBox()
        self.lnb.setDecimals(3)
        self.lnb.setRange(0, 12000)
        self.lnb.setValue(9750)
        self.lnb.setSuffix(" MHz")
        self.lnb.setMinimumWidth(165)
        row.addWidget(self.lnb)
        row.addStretch()
        self._hint = QLabel(self.HINTS[False])
        self._hint.setStyleSheet("color:#ff9800; font-size:20px;")
        row.addWidget(self._hint)
        row.addStretch()                            # hint sits centred in the free space
        self._tune_btn = QPushButton("Stop tuner")
        self._tune_btn.hide()                       # only there while the tuner is running
        self._tune_btn.setFixedWidth(190)
        self._tune_btn.clicked.connect(self._toggle)
        row.addWidget(self._tune_btn)
        col.addLayout(row)
        # keep them owned by this widget now that no layout holds them
        self.freq.setParent(self)
        self.rate.setParent(self)
        self.freq.hide()
        self.rate.hide()

        self.status = QLabel("")
        self.status.setStyleSheet("color:#888; font-size:20px;")
        self.status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        card = QWidget()
        card.setObjectName("card")
        card.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        card.setFixedHeight(64)
        card.setStyleSheet(
            "QWidget#card { background:#1b1b1b; border:1px solid #2a2a2a; border-radius:6px; }"
            "QLabel { background:transparent; border:none; }"
        )
        self.status_row = QHBoxLayout(card)
        self.status_row.setContentsMargins(16, 8, 16, 8)
        self.status_row.setSpacing(6)
        self.status_row.addWidget(self.status, 1)
        col.addWidget(card)

        self._list = QProcess(self)
        self._list.finished.connect(self._list_finished)
        self._list.errorOccurred.connect(self._list_failed)
        self._tuner = QProcess(self)
        self._tuner.readyReadStandardOutput.connect(self._tuner_output)
        self._tuner.finished.connect(self._tuner_finished)
        self._output = b""
        self._error = ""
        self._scan = QProcess(self)
        self._scan.readyReadStandardOutput.connect(self._scan_output)
        self._scan.finished.connect(self._scan_finished)
        self._scan_buffer = b""
        self._scan_found = None
        self._scan_message = ""
        self._scan_rate = 333
        QTimer.singleShot(0, self.refresh)

    # ── scanning for a local transmitter ──
    def scanning(self):
        return self._busy(self._scan)

    def start_scan(self, rate_ks):
        if self.scanning() or self._busy(self._list):
            return
        tid = self.combo.currentData()
        if not tid:
            self.scan_ended.emit("No tuner available")
            return
        self.stop_tuner()
        first = 0       # always sweep from the left, don't jump to the last frequency found
        self._scan_buffer, self._scan_found, self._scan_message = b"", None, "Scan stopped"
        self._scan_rate = rate_ks
        self._scan_cancelled = False
        for w in (self.combo, self.freq, self.rate, self.lnb, self._btn, self._tune_btn):
            w.setEnabled(False)
        self.status.setText("")
        self.scan_started.emit()
        self._start_helper(self._scan, [
            "scan", tid, "0", str(rate_ks), str(SCAN_LOW_KHZ), str(SCAN_HIGH_KHZ),
            str(scan_step_khz(rate_ks)), str(first)])

    def cancel_scan(self):
        """Stop without blocking the window; the helper needs a moment to release the tuner."""
        if self.scanning():
            self._scan_found = None
            self._scan_cancelled = True
            self.scan_ended.emit("Stopping...")
            self._ask_to_stop(self._scan)
            pid = self._scan.processId()   # don't let this timer kill a later scan
            QTimer.singleShot(10000, lambda: self._scan.kill() if self.scanning() and self._scan.processId() == pid else None)

    def stop_scan(self):
        if self.scanning():
            self._ask_to_stop(self._scan)
            if not self._scan.waitForFinished(6000):
                self._scan.kill()
                self._scan.waitForFinished(1000)

    def _scan_output(self):
        self._scan_buffer += bytes(self._scan.readAllStandardOutput())
        *lines, self._scan_buffer = self._scan_buffer.split(b"\n")
        for line in lines:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            state = msg.get("state")
            if self._scan_cancelled:
                continue
            if state == "scanning":
                self.scan_progress.emit(msg["khz"], msg["step"], msg["steps"])
            elif state == "found":
                self._scan_found = msg["khz"]
            elif state == "notfound":
                self._scan_message = "Nothing found. Is your TX on, with this symbol rate?"
            elif state == "error":
                self._scan_message = msg.get("message", "Tuner error")

    def _scan_finished(self):
        self._scan_output()
        for w in (self.combo, self.freq, self.rate, self._btn, self._tune_btn):
            w.setEnabled(True)
        self.lnb.setEnabled(not self.local)
        found = self._scan_found
        if found is None:
            self.scan_ended.emit(self._scan_message)
            return
        self.scan_ended.emit(f"Found you on {found / 1000:.3f} MHz")
        self.freq.setValue(found / 1000)
        self.rate.setValue(self._scan_rate)
        self._toggle()

    @property
    def local(self):
        return self.mode.currentIndex() == 1

    def downlink_mhz(self):
        """The tuned spot as a downlink frequency, whatever the mode."""
        return self.freq.value() + (TRANSPONDER_OFFSET_MHZ if self.local else 0)

    def _mode_switched(self):
        self._scan_found = None
        self.stop_scan()
        running = self._busy(self._tuner)
        self.stop_tuner()
        shift = -TRANSPONDER_OFFSET_MHZ if self.local else TRANSPONDER_OFFSET_MHZ
        self.freq.setValue(round(self.freq.value() + shift, 3))
        self.lnb.setEnabled(not self.local)
        self.lnb.setVisible(not self.local)
        self._lnb_label.setVisible(not self.local)
        self._hint.setText(self.HINTS[self.local])
        self.mode_changed.emit()
        if running:
            self._toggle()

    @staticmethod
    def _stop_file(kind):
        return os.path.join(tempfile.gettempdir(), f"latency_lab_{os.getpid()}_{kind}.stop")

    def _start_helper(self, proc, args):
        path = self._stop_file(args[0])
        if os.path.exists(path):
            os.remove(path)
        env = QProcessEnvironment.systemEnvironment()
        env.insert("LATENCY_LAB_STOP_FILE", path)
        env.insert("LATENCY_LAB_PARENT_PID", str(os.getpid()))
        proc.setProcessEnvironment(env)
        proc.start(TUNER_HELPER, args)

    def _ask_to_stop(self, proc):
        open(self._stop_file("scan" if proc is self._scan else "tune"), "w").close()

    @staticmethod
    def _busy(proc):
        return proc.state() != QProcess.ProcessState.NotRunning

    def refresh(self):
        if self._busy(self._list) or self._busy(self._tuner):
            return
        self.combo.clear()
        self.combo.addItem("Searching for tuners...")
        self._btn.setEnabled(False)
        self._tune_btn.setEnabled(False)
        self._list.start(TUNER_HELPER, ["list"])

    def _list_failed(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self._show([], "Tuner helper not found")

    def _list_finished(self):
        try:
            result = json.loads(bytes(self._list.readAllStandardOutput()).decode("utf-8", "replace"))
            self._show(result["tuners"], "; ".join(result["errors"]))
        except (ValueError, KeyError):
            self._show([], "Tuner search failed")

    def _show(self, tuners, error):
        self.combo.clear()
        for t in tuners:
            tid = t["id"]
            detail = "" if tid.startswith("PICO-") else f"   ({tid})"
            if t.get("busy"):
                detail += "   (in use by another program)"
            self.combo.addItem(t["name"] + detail, tid)
        if not tuners:
            self.combo.addItem(error or "No tuners found")
        self.combo.setToolTip(error)
        self._btn.setEnabled(True)
        self._tune_btn.setEnabled(bool(tuners))

    def _set_locked_controls(self, tuning):
        for w in (self.combo, self.freq, self.rate, self.lnb, self._btn):
            w.setEnabled(not tuning)
        self.lnb.setEnabled(not tuning and not self.local)
        self._tune_btn.setVisible(tuning)
        self._hint.setVisible(not tuning)

    def _toggle(self):
        if self._busy(self._tuner):
            self.stop_tuner()
            return
        tid = self.combo.currentData()
        if not tid:
            return
        self._output, self._error = b"", ""
        self._set_locked_controls(True)
        self.status.setText("Opening tuner...")
        self._start_helper(self._tuner, [
            "tune", tid, str(round(self.freq.value() * 1000)), str(0 if self.local else round(self.lnb.value() * 1000)),
            str(self.rate.value()), str(TUNER_UDP_PORT)])
        self._on_tune(f"udp://@127.0.0.1:{TUNER_UDP_PORT}")

    def _tuner_output(self):
        self._output += bytes(self._tuner.readAllStandardOutput())
        *lines, self._output = self._output.split(b"\n")
        for line in lines:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            state = msg.get("state")
            if state == "error":
                self._error = msg.get("message", "Tuner error")
            elif state == "locked":
                parts = ["Locked", msg.get("station"), f"MER {msg['mer']:.1f} dB" if msg.get("mer") is not None else None]
                self.status.setStyleSheet("color:#4caf50; font-size:20px;")
                self.status.setText("   ·   ".join(x for x in parts if x))
            else:
                self.status.setStyleSheet("color:#ff9800; font-size:20px;")
                self.status.setText("Tuner not answering. Is another program using it?" if state == "disconnected" else "Searching for signal...")

    def _tuner_finished(self):
        self._tuner_output()
        self._set_locked_controls(False)
        self.status.setStyleSheet("color:#888; font-size:20px;")
        self.status.setText(self._error)
        self._on_stop()

    def tune_to(self, mhz, rate_ks):
        """Tune the selected tuner to this signal, retuning if it is already running."""
        if self._busy(self._list):
            self.status.setText("Still searching for tuners, try again in a moment")
            return
        if not self.combo.currentData():
            self.status.setText("No tuner available")
            return
        self.stop_tuner()
        if self.local:      # the spectrum gives downlink frequencies
            mhz = round(mhz - TRANSPONDER_OFFSET_MHZ, 3)
        self.freq.setValue(mhz)
        self.rate.setValue(rate_ks)
        self._toggle()

    def stop_tuner(self):
        if self._busy(self._tuner):
            self._ask_to_stop(self._tuner)
            if not self._tuner.waitForFinished(6000):
                self._tuner.kill()
                self._tuner.waitForFinished(1000)

    def stop(self):
        if self._busy(self._list):
            self._list.kill()
            self._list.waitForFinished(1000)
        if self.scanning():
            self._scan.finished.disconnect(self._scan_finished)
            self.stop_scan()
        self.stop_tuner()


# ── Receiver panel ────────────────────────────────────────────────────────────
# python-vlc declares `chroma` as c_char_p, which ctypes hands over as an
# immutable bytes object. We have to write into it, so use our own prototype.
_FormatCb = ctypes.CFUNCTYPE(
    ctypes.c_uint,
    ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p,
    ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint),
    ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint),
)


class VideoSink:
    """Receives decoded frames from libVLC in memory (no screen or widget grab).

    The callbacks run on VLC's threads and must not touch Qt.
    """

    def __init__(self):
        self._mutex  = threading.Lock()
        self._buf    = None     # VLC writes each picture here
        self._shape  = None     # (padded_h, padded_w, visible_h, visible_w)
        self._latest = None     # (BGRA array, perf_counter at display, sequence no.)
        self._queue  = deque(maxlen=12)   # frames not yet seen by the measurement
        self._seq    = 0
        cb = libvlc.CallbackDecorators
        # Kept as attributes: ctypes callbacks must outlive the player.
        self._format_raw = _FormatCb(self._format)
        self._format_cb  = ctypes.cast(self._format_raw, cb.VideoFormatCb)
        self._cleanup_cb = cb.VideoCleanupCb(lambda opaque: None)
        self._lock_cb    = cb.VideoLockCb(self._lock)
        self._unlock_cb  = cb.VideoUnlockCb(lambda opaque, picture, planes: None)
        self._display_cb = cb.VideoDisplayCb(self._display)

    def attach(self, player):
        player.video_set_callbacks(self._lock_cb, self._unlock_cb, self._display_cb, None)
        player.video_set_format_callbacks(self._format_cb, self._cleanup_cb)

    def _format(self, opaque, chroma, width, height, pitches, lines):
        w, h = width[0], height[0]
        pw, ph = (w + 31) & ~31, (h + 31) & ~31
        ctypes.memmove(chroma, b"RV32", 4)
        pitches[0], lines[0] = pw * 4, ph
        self._buf   = np.zeros((ph, pw, 4), dtype=np.uint8)
        self._shape = (ph, pw, h, w)
        return 1

    def _lock(self, opaque, planes):
        planes[0] = self._buf.ctypes.data
        return None

    def _display(self, opaque, picture):
        t = time.perf_counter()
        _, _, h, w = self._shape
        frame = self._buf[:h, :w].copy()
        with self._mutex:
            self._seq += 1
            self._latest = (frame, t, self._seq)
            self._queue.append((frame, t))

    def take(self):
        with self._mutex:
            frames = list(self._queue)
            self._queue.clear()
        return frames

    def latest(self):
        with self._mutex:
            return self._latest


class VideoSurface(QWidget):
    """Paints the most recent frame, letterboxed, or a placeholder message."""

    def __init__(self):
        super().__init__()
        self.message = "No signal\n\nTune to a signal to begin"
        self._frame  = None
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def show_frame(self, frame):
        self._frame = frame
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#000"))
        f = self._frame
        if f is None:
            p.setPen(QColor("#333"))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.message)
            return
        h, w = f.shape[:2]
        img = QImage(f.data, w, h, w * 4, QImage.Format.Format_RGB32)
        scale = min(self.width() / w, self.height() / h)
        tw, th = int(w * scale), int(h * scale)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.drawImage(QRect((self.width() - tw) // 2, (self.height() - th) // 2, tw, th), img)


class ReceiverPanel(QWidget):
    def __init__(self):
        super().__init__()
        self._player    = None
        self._instance  = None
        self._sink      = None
        self._shown_seq = 0     # last frame painted
        self.muted = lambda: False  # received sound must stay off the speakers while chirping
        self.audio_tap = None       # attaches itself to each new player

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # Header bar with URL input
        hdr = QWidget()
        hdr.setFixedHeight(44)
        hdr.setStyleSheet("background:#1e1e1e; border-bottom:1px solid #2a2a2a;")
        hl = QHBoxLayout(hdr)
        hl.setContentsMargins(8, 4, 8, 4)
        hl.setSpacing(6)
        hl.addWidget(QLabel("Receiver"))
        self._url = QLineEdit("udp://@:1234")
        self._url.setPlaceholderText("Stream URL  e.g.  udp://@:1234")
        hl.addWidget(self._url, 1)
        hl.addWidget(QLabel("VLC buffer"))
        self.buffer = QSpinBox()
        self.buffer.setRange(0, 10000)
        self.buffer.setSingleStep(100)
        self.buffer.setValue(1000)          # VLC's own default
        self.buffer.setSuffix(" ms")
        self.buffer.setFixedWidth(170)
        self.buffer.setKeyboardTracking(False)
        self.buffer.setToolTip("How long VLC waits before showing the video. Press Enter to apply.")
        hl.addWidget(self.buffer)
        hl.addWidget(QLabel("Volume"))
        self.volume = QSlider(Qt.Orientation.Horizontal)
        self.volume.setRange(0, 100)
        self.volume.setValue(15)
        self.volume.setFixedWidth(150)
        hl.addWidget(self.volume)
        self._btn = QPushButton("Connect")
        self._btn.setFixedWidth(110)
        self._btn.clicked.connect(self._toggle)
        hl.addWidget(self._btn)
        layout.addWidget(hdr)
        self.tuners = TunerBar(self._tuner_started, self._tuner_stopped)
        self._url_before_tuner = None
        layout.addWidget(self.tuners)

        # The stream address and Connect button are driven by the tuner, so their bar is not shown.
        # Buffer and volume move to the tuner's status line.
        hdr.hide()
        self.tuners.status_row.addWidget(QLabel("VLC buffer"))
        self.tuners.status_row.addWidget(self.buffer)
        self.tuners.status_row.addSpacing(12)
        self.tuners.status_row.addWidget(QLabel("Volume"))
        self.tuners.status_row.addWidget(self.volume)

        self._surface = VideoSurface()
        layout.addWidget(self._surface, 1)

        self.on_new_stream = None
        self._paint_timer = QTimer()
        self._paint_timer.timeout.connect(self._refresh)

        if not VLC_OK:
            self._btn.setEnabled(False)
            self._btn.setText("No VLC")
            self._surface.message = (
                "python-vlc not installed\n\n"
                "pip install python-vlc\n"
                "and install the VLC application"
            )

    def _tuner_started(self, url):
        self.disconnect_stream()
        if self._url_before_tuner is None:
            self._url_before_tuner = self._url.text()
        self._url.setText(url)
        self._connect()

    def _tuner_stopped(self):
        self.disconnect_stream()
        if self._url_before_tuner is not None:
            self._url.setText(self._url_before_tuner)
            self._url_before_tuner = None

    def _toggle(self):
        # Test for a player, not is_playing(): that is False while waiting for packets.
        if self._player is not None:
            self.disconnect_stream()
        else:
            self._connect()

    def _connect(self):
        if not VLC_OK:
            return
        url = self._url.text().strip()
        if not url:
            return
        self._instance = libvlc.Instance("--no-xlib")
        self._player   = self._instance.media_player_new()
        self._sink     = VideoSink()
        self._sink.attach(self._player)
        if self.audio_tap:
            self.audio_tap(self._player)
        self._shown_seq = 0
        self._player.set_media(self._instance.media_new(url, f":network-caching={self.buffer.value()}"))
        self._player.play()
        self._paint_timer.start(15)
        if self.on_new_stream:
            self.on_new_stream()
        self._surface.message = "Waiting for video..."
        self._surface.update()
        self._btn.setText("Disconnect")

    def reconnect_if_connected(self):
        if self._player is not None:
            self.disconnect_stream()
            self._connect()

    def disconnect_stream(self):
        if self._player is None:
            return
        self._paint_timer.stop()
        self._player.stop()
        self._player.release()
        self._instance.release()
        self._player = self._instance = self._sink = None
        self._surface.message = "No signal\n\nTune to a signal to begin"
        self._surface.show_frame(None)
        self._btn.setText("Connect")

    def _refresh(self):
        # VLC only accepts a volume once its audio output exists, so keep applying it
        volume = 0 if self.muted() else self.volume.value()
        if self._player is not None and self._player.audio_get_volume() not in (-1, volume):
            self._player.audio_set_volume(volume)
        latest = self._sink.latest() if self._sink else None
        if latest and latest[2] != self._shown_seq:
            self._shown_seq = latest[2]
            self._surface.show_frame(latest[0])

    def grab_frames(self) -> list[tuple[np.ndarray, float]]:
        """All frames since the last call, as (grayscale array, perf_counter when displayed)."""
        sink = self._sink       # may be released by the main thread while we are here
        if not sink:
            return []
        return [(cv2.cvtColor(f, cv2.COLOR_BGRA2GRAY), t) for f, t in sink.take()]


# ── QO-100 spectrum ───────────────────────────────────────────────────────────
BAND_LOW, BAND_HIGH = 10490.5, 10499.5
SYMBOL_RATES = [25, 33, 50, 66, 125, 250, 333, 500, 1000, 1500, 2000]


def detect_signal(spectrum: np.ndarray, clicked_mhz: float):
    """(centre MHz, symbol rate kS/s) of the signal near clicked_mhz, or None.

    Same smoothed half-height estimate as HB9 MultiTiouner.
    """
    n = len(spectrum)
    if n < 8:
        return None
    step = (BAND_HIGH - BAND_LOW) / (n - 1)
    kernel = np.ones(7)
    sm = np.convolve(spectrum, kernel, "same") / np.convolve(np.ones(n), kernel, "same")
    noise = np.sort(sm)[n // 2]
    centre_bin = min(n - 1, max(0, round((clicked_mhz - BAND_LOW) / step)))
    radius = round(0.15 / step)
    lo = max(0, centre_bin - radius)
    peak = lo + int(np.argmax(sm[lo:centre_bin + radius + 1]))
    if sm[peak] - noise < 2000:
        return None
    half = noise + (sm[peak] - noise) * 0.5
    left = right = peak
    while left > 0 and sm[left - 1] > half:
        left -= 1
    while right < n - 1 and sm[right + 1] > half:
        right += 1
    mhz = BAND_LOW + (left + right) * 0.5 * step
    if abs(mhz - 10491.5) < 0.3:
        return 10491.5, 1500
    width_khz = (right - left + 1) * step * 1000
    rate = min(SYMBOL_RATES, key=lambda r: abs(np.log(r / width_khz)))
    return round(float(mhz), 3), rate


class SpectrumView(QWidget):
    """Live QO-100 wideband spectrum from BATC. Emits tune_requested when a signal is clicked."""

    tune_requested = pyqtSignal(float, int)

    def __init__(self, current_mhz):
        super().__init__()
        self._current_mhz = current_mhz      # callable: tuned frequency, or None
        self._data = np.array([], dtype=np.float64)
        self._hover = None
        self._note = ""
        self._closing = False
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(120)

        self._ws = QWebSocket()
        self._ws.binaryMessageReceived.connect(self._frame)
        self._ws.disconnected.connect(self._lost)
        self._retry = QTimer(self)
        self._retry.setSingleShot(True)
        self._retry.timeout.connect(self._open)
        self._open()

    def _open(self):
        options = QWebSocketHandshakeOptions()
        options.setSubprotocols(["fft"])
        self._ws.open(QUrl("wss://eshail.batc.org.uk/wb/fft"), options)

    def _lost(self):
        self._data = np.array([], dtype=np.float64)
        self.update()
        if not self._closing:
            self._retry.start(3000)

    def stop(self):
        self._closing = True
        self._retry.stop()
        self._ws.abort()

    def _frame(self, message):
        raw = bytes(message)
        if len(raw) < 64 or len(raw) % 2:
            return
        self._data = np.frombuffer(raw, dtype="<u2").astype(np.float64)
        self.update()

    def _mhz_at(self, x):
        return BAND_LOW + min(1.0, max(0.0, x / max(1, self.width()))) * (BAND_HIGH - BAND_LOW)

    def _x_of(self, mhz):
        return (mhz - BAND_LOW) / (BAND_HIGH - BAND_LOW) * self.width()

    def mouseMoveEvent(self, event):
        self._hover = event.position().x()
        self.update()

    def leaveEvent(self, event):
        self._hover = None
        self.update()

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        signal = detect_signal(self._data, self._mhz_at(event.position().x()))
        self._note = "" if signal else "No signal there"
        self.update()
        if signal:
            self.tune_requested.emit(*signal)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        p.fillRect(self.rect(), QColor("#101010"))
        font = QFont("Consolas")
        font.setPixelSize(15)
        p.setFont(font)
        base = h - 16

        p.setPen(QColor("#666"))
        for mhz in range(10491, 10500):
            x = int(self._x_of(mhz))
            p.drawText(QRect(x - 30, base, 60, 16), Qt.AlignmentFlag.AlignCenter, str(mhz))

        data = self._data
        if len(data) < 8:
            p.drawText(QRect(0, 0, w, base), Qt.AlignmentFlag.AlignCenter, "Connecting to the BATC spectrum...")
            return

        bottom = np.percentile(data, 5) - 1500
        top = max(data.max(), bottom + 20000) * 1.04
        ys = base - (np.clip(data, bottom, top) - bottom) / (top - bottom) * (base - 18)
        xs = np.linspace(0, w, len(data))
        line = [QPointF(float(x), float(y)) for x, y in zip(xs, ys)]
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 152, 0, 55))
        p.drawPolygon(QPolygonF([QPointF(0, base)] + line + [QPointF(w, base)]))
        p.setPen(QPen(QColor("#ff9800"), 1.2))
        p.drawPolyline(QPolygonF(line))

        tuned = self._current_mhz()
        if tuned is not None and BAND_LOW <= tuned <= BAND_HIGH:
            x = self._x_of(tuned)
            p.setPen(QPen(QColor("#ffffff"), 1, Qt.PenStyle.DashLine))
            p.drawLine(QPointF(x, 16), QPointF(x, base))

        p.setPen(QColor("#888"))
        p.drawText(8, 13, "QO-100   ·   click a signal to tune")
        if self._note:
            p.setPen(QColor("#ff9800"))
            p.drawText(QRect(0, 0, w - 8, 16), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, self._note)
        if self._hover is not None:
            p.setPen(QColor(255, 255, 255, 60))
            p.drawLine(QPointF(self._hover, 16), QPointF(self._hover, base))
            if not self._note:
                p.setPen(QColor("#bbb"))
                p.drawText(QRect(0, 0, w - 8, 16), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, f"{self._mhz_at(self._hover):.3f} MHz")


def _panel_font(px: int, bold: bool = False) -> QFont:
    font = QFont("Consolas")
    font.setPixelSize(px)
    font.setBold(bold)
    return font


class BandBar(QWidget):
    """The uplink band as a scale, with a cursor while scanning and a marker once found."""

    def __init__(self):
        super().__init__()
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumHeight(70)
        self.cursor_mhz = None
        self.found_mhz = None

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        lo, hi = SCAN_LOW_KHZ / 1000, SCAN_HIGH_KHZ / 1000   # the bar is exactly the scanned range
        left, right = 24, self.width() - 24
        top = 24
        height = max(20, self.height() - top - 22)
        x_of = lambda mhz: left + (mhz - lo) / (hi - lo) * (right - left)

        p.setPen(QPen(QColor("#2c2c2c"), 1))
        p.setBrush(QColor("#0c0c0c"))
        p.drawRoundedRect(QRect(left, top, right - left, height), 5, 5)

        p.setFont(_panel_font(15))
        for mhz in range(2403, 2410):
            x = x_of(mhz)
            p.setPen(QColor("#1f1f1f"))
            p.drawLine(QPointF(x, top + 1), QPointF(x, top + height - 1))
            p.setPen(QColor("#666"))
            p.drawText(QRect(int(x) - 30, top + height + 4, 60, 16), Qt.AlignmentFlag.AlignCenter, str(mhz))

        def marker(mhz, color, text):
            x = x_of(mhz)
            glow = QColor(color)
            glow.setAlpha(40)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(glow)
            p.drawRoundedRect(QRect(int(x) - 14, top + 1, 28, height - 1), 4, 4)
            p.setPen(QPen(QColor(color), 2))
            p.drawLine(QPointF(x, top), QPointF(x, top + height))
            p.setFont(_panel_font(16, bold=True))
            tx = min(max(int(x) - 60, 0), self.width() - 120)
            p.drawText(QRect(tx, 2, 120, 18), Qt.AlignmentFlag.AlignCenter, text)

        if self.found_mhz is not None:
            marker(self.found_mhz, "#4caf50", f"{self.found_mhz:.3f}")
        elif self.cursor_mhz is not None:
            marker(self.cursor_mhz, "#ff9800", f"{self.cursor_mhz:.3f}")


class ScanView(QWidget):
    """Shown instead of the spectrum in Local mode: find your own transmitter."""

    IDLE = "Start transmitting, pick your symbol rate, then press Scan"

    def __init__(self, tuners):
        super().__init__()
        self._tuners = tuners
        self.setMinimumHeight(120)
        col = QVBoxLayout(self)
        col.setContentsMargins(8, 4, 8, 4)
        col.setSpacing(2)

        row = QHBoxLayout()
        row.setSpacing(8)
        title = QLabel("LOCAL TRANSMITTER SEARCH")
        title.setStyleSheet("color:#999; font-size:16px; letter-spacing:2px;")
        row.addWidget(title)
        row.addStretch()
        # shown by the main window in the tuner's status card
        self.controls = QWidget()
        self.controls.setObjectName("scan_controls")
        self.controls.setStyleSheet("QWidget#scan_controls, QLabel { background:transparent; }")
        ctl = QHBoxLayout(self.controls)
        ctl.setContentsMargins(0, 0, 0, 0)
        ctl.setSpacing(8)
        sr = QLabel("SR")
        sr.setStyleSheet("font-size:20px;")
        ctl.addWidget(sr)
        self.rate = QComboBox()
        for r in SYMBOL_RATES:
            self.rate.addItem(f"{r} kS/s", r)
        self.rate.setCurrentIndex(SYMBOL_RATES.index(333))
        self.rate.setFixedWidth(160)
        self.rate.setStyleSheet("font-size:20px;")
        ctl.addWidget(self.rate)
        self.button = QPushButton("Scan")
        self.button.setObjectName("start")
        self.button.setFixedWidth(160)
        self.button.clicked.connect(self._clicked)
        self.button.setStyleSheet("font-size:20px;")
        ctl.addWidget(self.button)
        col.addLayout(row)

        self.band = BandBar()
        col.addWidget(self.band, 1)
        self.message = QLabel(self.IDLE)
        self.message.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.message.setStyleSheet("color:#888; font-size:16px;")
        col.addWidget(self.message)

        tuners.scan_started.connect(self._started)
        tuners.scan_progress.connect(self._progress)
        tuners.scan_ended.connect(self._ended)

    def _clicked(self):
        if self._tuners.scanning():
            self._tuners.cancel_scan()
        else:
            self._tuners.start_scan(self.rate.currentData())

    def _started(self):
        self.button.setText("Stop scan")
        self.rate.setEnabled(False)
        self.band.cursor_mhz = self.band.found_mhz = None
        self.band.update()
        self.message.setText("Opening tuner...")

    def _progress(self, khz, step, steps):
        self.band.cursor_mhz = khz / 1000
        self.band.update()
        self.message.setText(f"Scanning   ·   step {step} of {steps}")

    def _ended(self, text):
        self.button.setText("Scan")
        self.rate.setEnabled(True)
        self.band.cursor_mhz = None
        if text.startswith("Found you on "):
            self.band.found_mhz = float(text.split()[3])
            text = "Signal found"
        self.band.update()
        self.message.setText(text)


class LatencyGraph(QWidget):
    """Latency over the last two minutes."""

    SPAN = 120.0

    def __init__(self, samples):
        super().__init__()
        self._samples = samples     # callable: list of (perf_counter time, latency in s)
        self.setMinimumHeight(120)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        p.fillRect(self.rect(), QColor("#101010"))
        p.setFont(_panel_font(15))
        p.setPen(QColor("#888"))
        p.drawText(8, 14, "LATENCY   ·   last 2 minutes")

        now = time.perf_counter()
        pts = [(t, v) for t, v in self._samples() if now - t <= self.SPAN]
        if not pts:
            return
        values = [v for _, v in pts]
        lo, hi = min(values), max(values)
        pad = max((hi - lo) * 0.2, (0.4 - (hi - lo)) / 2)
        lo, hi = max(0.0, lo - pad), hi + pad
        left, right, top, bottom = 58, w - 16, 28, h - 24
        start = max(now - self.SPAN, pts[0][0])
        span = max(10.0, now - start)
        x_of = lambda t: left + (t - start) / span * (right - left)
        y_of = lambda v: bottom - (v - lo) / (hi - lo) * (bottom - top)

        for i in range(4):
            v = lo + (hi - lo) * i / 3
            y = y_of(v)
            p.setPen(QColor("#202020"))
            p.drawLine(QPointF(left, y), QPointF(right, y))
            p.setPen(QColor("#666"))
            p.drawText(QRect(0, int(y) - 8, left - 6, 16), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, f"{v:.2f}")
        p.drawText(QRect(left, bottom + 4, 120, 16), Qt.AlignmentFlag.AlignLeft, f"-{span:.0f} s")
        p.drawText(QRect(right - 120, bottom + 4, 120, 16), Qt.AlignmentFlag.AlignRight, "now")

        avg = sum(values) / len(values)
        p.setPen(QPen(QColor("#ff9800"), 1, Qt.PenStyle.DashLine))
        p.drawLine(QPointF(left, y_of(avg)), QPointF(right, y_of(avg)))
        p.drawText(QRect(right - 160, 0, 160, 18), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, f"avg {avg:.2f} s")

        line = QPolygonF([QPointF(x_of(t), y_of(v)) for t, v in pts])
        fill = QPolygonF(line)
        fill.append(QPointF(x_of(pts[-1][0]), bottom))
        fill.append(QPointF(x_of(pts[0][0]), bottom))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(76, 175, 80, 40))
        p.drawPolygon(fill)
        p.setPen(QPen(QColor("#4caf50"), 1.6))
        p.drawPolyline(line)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#4caf50"))
        p.drawEllipse(line[len(pts) - 1], 3.5, 3.5)


# ── Stats bar ─────────────────────────────────────────────────────────────────
class StatsBar(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedHeight(330)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(10)
        row = QHBoxLayout()
        row.setSpacing(10)

        # DUMMY VALUES, to preview the layout. Replaced by the first real measurement.
        self._w_lat    = self._make(layout, "Latency", "1.76 s",  "#4caf50", 1, 54)
        self._w_min    = self._make(row, "Min",     "1.71 s",  "#eeeeee", 2, 30)
        self._w_max    = self._make(row, "Max",     "1.82 s",  "#eeeeee", 2, 30)
        self._w_avg    = self._make(row, "Avg",     "1.77 s",  "#eeeeee", 2, 30)
        self._w_jitter = self._make(row, "Jitter",  "±0.03 s", "#ff9800", 2, 30)
        self._w_lip    = self._make(row, "Lip sync", "\u2014", "#eeeeee", 3, 30)
        layout.addLayout(row)

        # Less important, so it lives in the control bar
        self.summary = QLabel("160 frames  ·  100% decoded")
        self.summary.setStyleSheet("color:#aaa; font-size:22px; background:transparent; border:none;")

    @staticmethod
    def _make(layout, label: str, value: str, color: str, stretch: int, size: int) -> QLabel:
        card = QWidget()
        card.setObjectName("card")
        card.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        card.setStyleSheet(
            "QWidget#card { background:#1b1b1b; border:1px solid #2a2a2a; border-radius:6px; }"
            "QLabel { background:transparent; border:none; }"
        )
        v = QVBoxLayout(card)
        v.setSpacing(0)
        v.setContentsMargins(16, 8, 16, 6)
        lbl = QLabel(label.upper())
        if label == "Latency":
            lbl.setStyleSheet("color:#ccc; font-size:26px; font-weight:600; letter-spacing:3px;")
        else:
            lbl.setStyleSheet("color:#999; font-size:16px; letter-spacing:2px;")
        val = QLabel(value)
        val.setStyleSheet(f"color:{color}; font-size:{size}px; font-weight:600;")
        v.addWidget(lbl)
        if label == "Latency":
            sub = QLabel()
            sub.setObjectName("latency_subtitle")
            sub.setStyleSheet("color:#777; font-size:16px;")
            v.addWidget(sub)
            h = QHBoxLayout()
            h.setSpacing(16)
            val.setFixedWidth(270)
            val.setAlignment(Qt.AlignmentFlag.AlignCenter)
            h.addWidget(val, 0, Qt.AlignmentFlag.AlignVCenter)
            card.side = QVBoxLayout()
            h.addLayout(card.side, 1)
            v.addLayout(h, 1)
            layout.addWidget(card, 1)
        else:
            card.setFixedHeight(78)
            layout.addWidget(card, stretch)
            v.addWidget(val, 1, Qt.AlignmentFlag.AlignVCenter)
        return val

    def show_lip_sync(self, offset):
        """offset: seconds the sound is behind the picture, or None."""
        if offset is None:
            text, color = "\u2014", "#eeeeee"
        elif abs(offset) < 0.05:
            text, color = "In sync", "#4caf50"
        else:
            text, color = f"{abs(offset) * 1000:.0f} ms {'late' if offset > 0 else 'early'}", "#ff9800"
        self._w_lip.setText(text)
        self._w_lip.setStyleSheet(f"color:{color}; font-size:30px; font-weight:600;")

    def set_side_widget(self, widget: QWidget):
        self._w_lat.parentWidget().side.addWidget(widget)

    def show_buffer(self, ms: int):
        self.findChild(QLabel, "latency_subtitle").setText(f"includes {ms} ms VLC buffer")

    def update(self, latencies: deque, total: int, decoded: int):
        rate = decoded / total * 100 if total else 0
        self.summary.setText(f"{total} frames  ·  {rate:.0f}% decoded")
        if not latencies:
            for w in (self._w_lat, self._w_min, self._w_max, self._w_avg, self._w_jitter):
                w.setText("—")
            return
        a    = np.array(latencies)
        self._w_lat.setText(f"{a[-1]:.2f} s")
        self._w_min.setText(f"{a.min():.2f} s")
        self._w_max.setText(f"{a.max():.2f} s")
        self._w_avg.setText(f"{a.mean():.2f} s")
        self._w_jitter.setText(f"±{a.std():.2f} s")


# ── Main window ───────────────────────────────────────────────────────────────
class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self._show_title()

        geo  = QApplication.primaryScreen().availableGeometry()
        self.resize(geo.width(), int(geo.height() * 0.85))

        self._latencies = deque(maxlen=MAX_HISTORY)
        self._times     = deque(maxlen=MAX_HISTORY)     # when each latency was measured
        self._total     = 0
        self._decoded   = 0
        self._last_enc  = 0.0
        self._lip       = None          # (seconds the sound is behind, perf_counter when measured)
        self._overlay_value = None
        self._overlay_at = 0.0
        self._results   = queue.SimpleQueue()   # (generation, display time, encoded time) from the search thread
        self._generation = 0                    # raised by every reset, so old results can be told apart
        self._quit      = threading.Event()

        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Two panels
        splitter = QSplitter(Qt.Orientation.Horizontal)
        self._gen = GeneratorPanel()
        self._rx  = ReceiverPanel()
        splitter.addWidget(self._gen)

        # Everything that is just for the operator stays on the right, out of the camera's view
        right = QWidget()
        col = QVBoxLayout(right)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        col.addWidget(self._rx, 1)
        self._stats = StatsBar()
        self._stats.show_buffer(self._rx.buffer.value())
        self._rx.buffer.valueChanged.connect(self._buffer_changed)
        tuners = self._rx.tuners
        self._spectrum = SpectrumView(
            lambda: tuners.downlink_mhz() if tuners._busy(tuners._tuner) else None)
        # numbers measured on one path don't belong with the other
        tuners.mode_changed.connect(self._reset)
        self._spectrum.tune_requested.connect(tuners.tune_to)
        side = QStackedWidget()
        side.addWidget(self._spectrum)
        self._scan_view = ScanView(tuners)
        side.addWidget(self._scan_view)
        tuners.status_row.insertWidget(0, self._scan_view.controls)
        self._graph = LatencyGraph(lambda: list(zip(self._times, self._latencies)))
        side.addWidget(self._graph)
        self._side = side
        tuners.mode_changed.connect(self._update_side)
        self._side_timer = QTimer()
        self._side_timer.timeout.connect(self._update_side)
        self._side_timer.start(250)
        self._stats.set_side_widget(side)
        col.addWidget(self._stats)
        self._audio = AudioCard(
            lambda: _ms_from_t(time.perf_counter()),
            lambda: self._latencies[-1] if self._latencies else None)
        self._rx.muted = self._audio.is_on
        self._rx.audio_tap = self._audio.attach
        rx = self._rx
        self._audio.connected = lambda: rx._player is not None
        self._audio.receiving = lambda: rx._sink is not None and rx._sink.latest() is not None
        # VLC only takes audio callbacks before it starts playing
        self._audio.switch.toggled.connect(self._lip_test_toggled)
        self._audio.on_result = self._lip_result
        self._gen.overlay = self._overlay
        col.addWidget(self._audio)
        col.addWidget(self._make_controls())
        self._rx.on_new_stream = self._reset
        self._reset()
        splitter.addWidget(right)
        splitter.setSizes([geo.width() // 2, geo.width() // 2])
        root.addWidget(splitter, 1)

        # Searching the barcode can take a long time. It must never hold up the clock on the left.
        self._search = threading.Thread(target=self._search_loop, name="barcode search", daemon=True)
        self._search.start()
        self._meas_timer = QTimer()
        self._meas_timer.timeout.connect(self._measure)
        self._meas_timer.start(1000 // CAPTURE_HZ)

    def _show_title(self):
        self.setWindowTitle(f"LAGCAST v{VERSION} - HB9IIU Latency Meter")

    def ask_callsign(self):
        global CALLSIGN
        text, ok = QInputDialog.getText(
            self, "LAGCAST", "Your callsign <span style='font-size:19px; color:#999'>(shown in the picture you transmit)</span>",
            QLineEdit.EchoMode.Normal, CALLSIGN)
        if ok:
            CALLSIGN = " ".join(text.upper().split())[:15]
        elif load_callsign() is not None:
            return
        try:
            save_setting("callsign", CALLSIGN)
        except OSError as e:
            QMessageBox.warning(self, "LAGCAST", f"Could not save the callsign:\n{e}")
        self._show_title()

    def _update_side(self):
        tuners = self._rx.tuners
        self._scan_view.controls.setVisible(tuners.local and not tuners._busy(tuners._tuner))
        # the graph while the barcode is being read, otherwise the way to find a signal
        measuring = self._times and time.perf_counter() - self._times[-1] < 8
        if self._rx._player is None:
            text, color = "Ready", "#666"
        elif measuring:
            text, color = "●  Measuring", "#4caf50"
        else:
            text, color = "No barcode", "#888"
        if self._status.text() != text:
            self._status.setText(text)
            self._status.setStyleSheet(f"color:{color}; font-size:22px;")
        index = 2 if measuring else 1 if self._rx.tuners.local else 0
        if self._side.currentIndex() != index:
            self._side.setCurrentIndex(index)
        if index == 2:
            self._graph.update()

    def _make_controls(self) -> QWidget:
        bar = QWidget()
        outer = QHBoxLayout(bar)
        outer.setContentsMargins(12, 0, 12, 10)
        card = QWidget()
        card.setObjectName("card")
        card.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        card.setFixedHeight(64)
        card.setStyleSheet(
            "QWidget#card { background:#1b1b1b; border:1px solid #2a2a2a; border-radius:6px; }"
            "QLabel { background:transparent; border:none; }"
        )
        outer.addWidget(card)
        hl = QHBoxLayout(card)
        hl.setContentsMargins(16, 8, 10, 8)
        hl.setSpacing(8)

        btn_reset = QPushButton("↺  Reset")
        btn_reset.clicked.connect(self._reset)
        btn_reset.setStyleSheet("font-size:21px; padding:6px 22px;")

        self._status = QLabel("Ready")
        self._status.setStyleSheet("color:#444; font-size:22px;")
        self._status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

        hl.addWidget(self._stats.summary)
        hl.addSpacing(24)
        hl.addWidget(self._status, 1)
        btn_help = QPushButton("?  Help")
        btn_help.clicked.connect(lambda: HelpDialog(self).exec())
        btn_help.setStyleSheet("font-size:21px; padding:6px 22px;")
        hl.addWidget(btn_help)
        btn_call = QPushButton("Callsign")
        btn_call.clicked.connect(self.ask_callsign)
        btn_call.setStyleSheet("font-size:21px; padding:6px 22px;")
        hl.addWidget(btn_call)
        hl.addWidget(btn_reset)
        return bar

    def _lip_test_toggled(self, on):
        self._keep_lip_sync = True      # this reconnect must not wipe the last result
        self._rx.reconnect_if_connected()
        self._keep_lip_sync = False

    def _lip_result(self, offset):
        self._lip = None if offset is None else (offset, time.perf_counter())
        self._stats.show_lip_sync(offset)

    def _overlay(self):
        """What the viewers see in place of the explanation: the average of the last 10 s, refreshed every 3 s."""
        now = time.perf_counter()
        if not self._times or now - self._times[-1] > 8:        # not measuring: never show an old number
            self._overlay_value = None
            return None
        if self._overlay_value is None or now - self._overlay_at >= 3:
            self._overlay_at = now
            recent = [v for t, v in zip(self._times, self._latencies) if now - t <= 10]
            lip = None
            if self._lip:       # the last lip sync result, until a retune or Reset, like the box on the right
                lip = self._lip[0]
            self._overlay_value = (sum(recent) / len(recent), lip) if recent else None
        return self._overlay_value

    def _reset(self):
        self._overlay_value = None      # the transmitted picture must not keep showing numbers from before
        if not getattr(self, "_keep_lip_sync", False):
            self._lip_result(None)
        self._latencies.clear()
        self._times.clear()
        self._total = self._decoded = 0
        self._last_enc = 0.0
        self._generation += 1
        self._rx.grab_frames()      # drop frames from before the reset
        self._audio.reset()
        self._stats.update(self._latencies, 0, 0)

    def _buffer_changed(self, ms: int):
        # Numbers measured with the old buffer don't belong with the new ones
        self._stats.show_buffer(ms)
        self._rx.reconnect_if_connected()
        self._reset()

    def _search_loop(self):
        """Runs in its own thread: finds the barcode in the received frames."""
        reader = MarkerReader()
        while not self._quit.is_set():
            generation = self._generation
            frames = self._rx.grab_frames()
            if not frames:
                time.sleep(0.01)
                continue
            for frame, t_display in frames:
                self._results.put((generation, t_display, reader.decode(frame)))

    def _measure(self):
        changed = False
        while True:
            try:
                generation, t_display, t_enc = self._results.get_nowait()
            except queue.Empty:
                break
            if generation != self._generation:      # from before the last reset
                continue
            changed = True
            self._total += 1
            if t_enc < 0 or not 0 < t_display - t_enc < 60:
                continue
            self._decoded += 1
            if t_enc > self._last_enc:      # count each timestamp once, when it first appears
                self._last_enc = t_enc
                self._latencies.append(t_display - t_enc)
                self._times.append(t_display)
        if changed:
            self._stats.update(self._latencies, self._total, self._decoded)

    def closeEvent(self, event):
        self._quit.set()
        self._audio.stop()
        self._spectrum.stop()
        self._rx.tuners.stop()
        self._rx.disconnect_stream()
        super().closeEvent(event)


def dark_title_bar(win: QMainWindow):
    """Make the Windows title bar as dark as the app (colour needs Windows 11)."""
    if sys.platform != "win32":
        return
    import ctypes
    def set_attribute(attribute, value):
        v = ctypes.c_int(value)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            ctypes.c_void_p(int(win.winId())), attribute, ctypes.byref(v), 4)
    set_attribute(20, 1)            # dark mode
    set_attribute(35, 0x111111)     # caption colour


def main():
    if sys.platform == "win32":
        # without this, the Windows taskbar shows Python's icon instead of ours
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("HB9IIU.LAGCAST")
    app = QApplication(sys.argv)
    from PyQt6.QtGui import QIcon
    app.setWindowIcon(QIcon(os.path.join(os.path.dirname(os.path.abspath(__file__)), "lagcast.ico")))
    app.setStyleSheet(DARK)
    win = MainWindow()
    dark_title_bar(win)
    win.show()
    def welcome():
        if load_callsign() is None:
            win.ask_callsign()
        if show_at_startup():
            HelpDialog(win).exec()
    QTimer.singleShot(300, welcome)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
