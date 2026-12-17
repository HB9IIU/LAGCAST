"""LAGCAST chirp test: play a sound that carries the time, see if the mic can read it back.

Standalone experiment, not used by latency_lab.py. Nothing is transmitted.
    .venv\\Scripts\\python.exe chirp_test.py
    .venv\\Scripts\\python.exe chirp_test.py --selftest
"""
import sys
import time
from datetime import datetime

import numpy as np
from PyQt6.QtCore import QBuffer, QByteArray, QIODevice, Qt, QTimer
from PyQt6.QtGui import QColor, QFont, QPainter
from PyQt6.QtMultimedia import QAudioFormat, QAudioSink, QAudioSource, QMediaDevices
from PyQt6.QtWidgets import (QApplication, QComboBox, QLabel, QPushButton, QVBoxLayout,
                             QWidget)

RATE = 48000
SWEEP_S, GAP_S, BIT_S = 0.10, 0.12, 0.045
F0, F1 = 2000, 3200
NBITS = 48  # 32 bits of ms + CRC-16


def crc16(value):
    crc = 0xFFFF
    for byte in value.to_bytes(4, "big"):
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021 if crc & 0x8000 else crc << 1) & 0xFFFF
    return crc


def sweep():
    t = np.arange(int(SWEEP_S * RATE)) / RATE
    phase = 2 * np.pi * (1500 * t + 0.5 * (3000 / SWEEP_S) * t * t)
    return np.sin(phase) * np.hanning(len(t))


def encode(ms):
    ms &= 0xFFFFFFFF
    word = ms << 16 | crc16(ms)
    n = int(BIT_S * RATE)
    t = np.arange(n) / RATE
    env = np.minimum(1, np.minimum(np.arange(n), np.arange(n)[::-1]) / (0.003 * RATE))
    parts = [sweep(), np.zeros(int(GAP_S * RATE))]
    for i in range(NBITS - 1, -1, -1):
        parts.append(np.sin(2 * np.pi * (F1 if word >> i & 1 else F0) * t) * env)
    return np.concatenate(parts) * 0.6


def decode(x):
    """Return the ms value carried by the first valid chirp in x, or None."""
    found = locate(x)
    return found[0] if found else None


def locate(x):
    """Return (ms value, sample where the chirp starts) for a valid chirp in x, or None."""
    ref = sweep()
    if len(x) < len(ref):
        return None
    size = 1 << (len(x) + len(ref)).bit_length()
    corr = np.abs(np.fft.irfft(np.fft.rfft(x, size) * np.conj(np.fft.rfft(ref, size)), size))
    corr = corr[:len(x) - len(ref) + 1]
    n = int(BIT_S * RATE)
    t = np.arange(n) / RATE
    k0, k1 = (np.exp(-2j * np.pi * f * t) for f in (F0, F1))
    for _ in range(5):
        peak = int(corr.argmax())
        if corr[peak] <= 0:
            break
        for shift_ms in (0, -2, 2, -4, 4, 6, 8):
            start = peak + int((SWEEP_S + GAP_S + shift_ms / 1000) * RATE)
            if start < 0 or start + NBITS * n > len(x):
                continue
            bits = x[start:start + NBITS * n].reshape(NBITS, n)
            word = 0
            for one in np.abs(bits @ k1) > np.abs(bits @ k0):
                word = word << 1 | int(one)
            if crc16(word >> 16) == word & 0xFFFF:
                return word >> 16, peak
        corr[max(0, peak - RATE // 50):peak + RATE // 50] = 0
    return None


def selftest():
    rng = np.random.default_rng(1)
    ok, runs = 0, 200
    for _ in range(runs):
        ms = int(rng.integers(1, 2**32))
        sig = encode(ms) * 0.1
        room = np.zeros(RATE // 10)
        room[0] = 1
        room[rng.integers(100, len(room), 25)] = rng.normal(0, 0.15, 25)
        sig = np.convolve(sig, room)
        x = rng.normal(0, 0.02, 4 * RATE)
        at = int(rng.integers(0, RATE))
        x[at:at + len(sig)] += sig
        ok += decode(x) == ms
    false = sum(decode(rng.normal(0, 0.05, 3 * RATE)) is not None for _ in range(100))
    print(f"decoded {ok}/{runs} noisy, echoey chirps; {false}/100 false reads on pure noise")


def audio_format():
    f = QAudioFormat()
    f.setSampleRate(RATE)
    f.setChannelCount(1)
    f.setSampleFormat(QAudioFormat.SampleFormat.Float)
    return f


class VuMeter(QWidget):
    FLOOR = -60

    def __init__(self):
        super().__init__()
        self.setFixedHeight(120)
        self.level = self.hold = self.FLOOR
        self.hold_until = 0

    def feed(self, peak):
        db = max(self.FLOOR, min(0, 20 * np.log10(max(peak, 1e-9))))
        self.level = max(db, self.level - 2)  # fast up, slow down
        now = time.monotonic()
        if db >= self.hold or now > self.hold_until:
            self.hold, self.hold_until = db, now + 1.5
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        w, bar = self.width(), 74
        x = lambda db: int((db - self.FLOOR) / -self.FLOOR * w)
        for lo, hi, color in ((-60, -18, "#4caf50"), (-18, -6, "#ff9800"), (-6, 0, "#ff5252")):
            dim = QColor(color)
            dim.setAlpha(35)
            p.fillRect(x(lo), 0, x(hi) - x(lo), bar, dim)
            lit = min(x(hi), x(self.level)) - x(lo)
            if lit > 0:
                p.fillRect(x(lo), 0, lit, bar, QColor(color))
        if self.hold > self.FLOOR:
            p.fillRect(min(x(self.hold), w - 5), 0, 5, bar, QColor("white"))
        font = QFont()
        font.setPixelSize(24)
        p.setFont(font)
        p.setPen(QColor("#9aa0a6"))
        for db in (-48, -36, -24, -12):
            p.drawText(x(db) - 30, bar + 8, 60, 32, Qt.AlignmentFlag.AlignCenter, str(db))
        p.drawText(w - 70, bar + 8, 70, 32, Qt.AlignmentFlag.AlignRight, "0 dB")


class Window(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("LAGCAST chirp test")
        self.resize(860, 880)
        self.setStyleSheet("""
            QWidget { background: #15171a; color: #e8e8e8; font-size: 24px; }
            QComboBox { background: #22262b; padding: 10px; border-radius: 8px; }
            QPushButton { background: #ff9800; color: black; font-size: 34px; font-weight: bold;
                          padding: 22px; border-radius: 12px; }
            QPushButton:disabled { background: #5c4a2c; }
        """)
        box = QVBoxLayout(self)
        box.setContentsMargins(34, 28, 34, 28)
        box.setSpacing(14)
        self.mics = QMediaDevices.audioInputs()
        self.outs = QMediaDevices.audioOutputs()
        self.mic = self.combo(box, "Microphone", self.mics, "C920")
        self.out = self.combo(box, "Speakers", self.outs, "Realtek")
        box.addSpacing(10)
        box.addWidget(QLabel("Microphone level"))
        self.vu = VuMeter()
        box.addWidget(self.vu)
        self.btn = QPushButton("CHIRP")
        self.btn.clicked.connect(self.run)
        box.addWidget(self.btn)
        self.result = QLabel("Press CHIRP and stay quiet for 5 seconds")
        self.result.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.result.setWordWrap(True)
        box.addWidget(self.result, 1)
        self.recording = False
        self.source = self.stream = None
        self.data = bytearray()
        self.pending = bytearray()
        self.mic.currentIndexChanged.connect(self.open_mic)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(40)
        self.open_mic()

    def open_mic(self):
        if self.source:
            self.source.stop()
        self.pending.clear()
        self.source = QAudioSource(self.mics[self.mic.currentIndex()], audio_format())
        self.stream = self.source.start()
        if self.stream is None:
            self.show_result("#ff5252", "Could not open the microphone")

    def poll(self):
        if self.stream is None:
            return
        self.pending.extend(bytes(self.stream.readAll()))
        n = len(self.pending) // 4 * 4
        chunk = bytes(self.pending[:n])
        del self.pending[:n]
        if self.recording:
            self.data.extend(chunk)
        x = np.frombuffer(chunk, np.float32)
        self.vu.feed(float(np.abs(x).max()) if len(x) else 0)

    def combo(self, box, title, devices, prefer):
        box.addWidget(QLabel(title))
        c = QComboBox()
        for d in devices:
            c.addItem(d.description())
        c.setCurrentIndex(next((i for i, d in enumerate(devices) if prefer in d.description()), 0))
        box.addWidget(c)
        return c

    def show_result(self, color, text):
        self.result.setStyleSheet(f"color: {color}; font-size: 38px; font-weight: bold;")
        self.result.setText(text)

    def run(self):
        self.btn.setEnabled(False)
        self.show_result("#e8e8e8", "Listening...")
        if self.stream is None:
            self.btn.setEnabled(True)
            self.show_result("#ff5252", "Could not open the microphone")
            return
        self.mic.setEnabled(False)
        self.data = bytearray()
        self.recording = True
        QTimer.singleShot(800, self.play)
        QTimer.singleShot(5000, self.finish)

    def play(self):
        self.sent = time.time_ns() // 1_000_000 & 0xFFFFFFFF
        self.sent_text = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        self.buf = QBuffer()
        self.buf.setData(QByteArray(encode(self.sent).astype(np.float32).tobytes()))
        self.buf.open(QIODevice.OpenModeFlag.ReadOnly)
        self.sink = QAudioSink(self.outs[self.out.currentIndex()], audio_format())
        self.sink.start(self.buf)

    def finish(self):
        self.poll()
        self.recording = False
        self.mic.setEnabled(True)
        self.sink.stop()
        self.btn.setEnabled(True)
        x = np.frombuffer(bytes(self.data[:len(self.data) // 4 * 4]), np.float32).astype(float)
        peak = np.abs(x).max() if len(x) else 0
        got = decode(x)
        if got == self.sent:
            self.show_result("#4caf50", f"I heard it!\n\nThe sound said:\n{self.sent_text}")
        elif peak < 0.001:
            self.show_result("#ff5252", "The microphone gave only silence\n\nTry another microphone")
        else:
            self.show_result("#ff9800", "I hear something,\nbut I can't read the chirp\n\n"
                                        "Try turning the speakers up")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
    else:
        app = QApplication(sys.argv)
        w = Window()
        w.show()
        sys.exit(app.exec())
