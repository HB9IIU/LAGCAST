"""The AUDIO card of LAGCAST. Plays a chirp carrying the time every 5 seconds, and listens for it in the received stream."""
import ctypes
import json
import os
import threading
import time
from collections import deque

import numpy as np
from PyQt6.QtCore import QBuffer, QByteArray, QIODevice, Qt, QTimer
from PyQt6.QtMultimedia import QAudioSink, QAudioSource, QMediaDevices
from PyQt6.QtWidgets import (QComboBox, QHBoxLayout, QLabel, QPushButton, QSizePolicy,
                             QVBoxLayout, QWidget)

from chirp_test import RATE, VuMeter, audio_format, encode, locate

try:
    import vlc as libvlc
except (ImportError, OSError):
    libvlc = None


class AudioTap:
    """Receives the decoded sound from libVLC instead of letting VLC play it.

    The callback runs on a VLC thread and must not touch Qt.
    """

    def __init__(self):
        self._mutex = threading.Lock()
        self._queue = deque(maxlen=2000)    # (perf_counter when it would be heard, samples)
        self._play = libvlc.CallbackDecorators.AudioPlayCb(self._on_play)

    def attach(self, player):
        player.audio_set_callbacks(self._play, None, None, None, None, None)
        player.audio_set_format("S16N", RATE, 1)

    def _on_play(self, opaque, samples, count, pts):
        t = time.perf_counter() + (pts - libvlc.libvlc_clock()) / 1e6
        x = np.frombuffer(ctypes.string_at(samples, count * 2), np.int16)
        with self._mutex:
            self._queue.append((t, x))

    def take(self):
        with self._mutex:
            chunks = list(self._queue)
            self._queue.clear()
        return chunks


CALIBRATION_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "audio_calibration.json")


class AudioCard(QWidget):
    PERIOD_MS = 5000
    CAL_GOOD  = 3       # chirps that must be measured for a calibration
    CAL_TRIES = 6

    def __init__(self, clock_ms, video_latency):
        super().__init__()
        self._tap = AudioTap() if libvlc else None
        self._chunks = deque()
        self._last_ms = -1
        self._sound = None
        self._next_search = 0.0
        self._clock_ms = clock_ms               # callable: the same clock the barcode uses, in ms
        self._video_latency = video_latency     # callable: latest video latency in s, or None
        self._sink = self._buf = None
        self.connected = lambda: False          # set by the app: is a stream open?
        self.receiving = lambda: False          # set by the app: is video actually arriving?
        self.on_result = lambda offset: None    # set by the app: seconds the sound is behind

        outer = QHBoxLayout(self)
        outer.setContentsMargins(12, 0, 12, 10)
        card = QWidget()
        card.setObjectName("card")
        card.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        card.setStyleSheet(
            "QWidget#card { background:#1b1b1b; border:1px solid #2a2a2a; border-radius:6px; }"
            "QWidget { background:transparent; }"
            "QLabel { border:none; }"
        )
        outer.addWidget(card)
        col = QVBoxLayout(card)
        col.setContentsMargins(16, 8, 10, 8)
        col.setSpacing(6)

        row = QHBoxLayout()
        texts = QHBoxLayout()
        texts.setSpacing(14)
        title = QLabel("LIP SYNC TEST")
        title.setStyleSheet("color:#ccc; font-size:24px; font-weight:600; letter-spacing:2px;")
        texts.addWidget(title)
        self._state = QLabel()
        texts.addWidget(self._state)
        texts.addStretch()
        row.addLayout(texts, 1)
        self.switch = QPushButton()
        self.switch.setCheckable(True)
        self.switch.setFixedWidth(165)
        self.switch.toggled.connect(self._toggled)
        row.addWidget(self.switch)
        col.addLayout(row)

        self._body = QWidget()
        body = QVBoxLayout(self._body)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(6)
        self._result = QLabel()
        self._result.setAlignment(Qt.AlignmentFlag.AlignCenter)
        body.addWidget(self._result)
        self._details = QLabel()
        self._details.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._details.setStyleSheet("color:#999; font-size:20px;")
        body.addWidget(self._details)
        received = QHBoxLayout()
        label = QLabel("Received")
        label.setStyleSheet("font-size:20px;")
        received.addWidget(label)
        self._vu = VuMeter()
        self._vu.setFixedHeight(22)
        received.addWidget(self._vu, 1)
        body.addLayout(received)
        speakers = QHBoxLayout()
        label = QLabel("Speakers")
        label.setStyleSheet("font-size:20px;")
        speakers.addWidget(label)
        self._devices = QMediaDevices.audioOutputs()
        self._combo = QComboBox()
        self._combo.setStyleSheet("font-size:20px; background:#1a1a1a;")
        for d in self._devices:
            self._combo.addItem(d.description())
        default = QMediaDevices.defaultAudioOutput().description()
        names = [d.description() for d in self._devices]
        self._combo.setCurrentIndex(next((i for i, n in enumerate(names) if "Realtek" in n),
                                         names.index(default) if default in names else 0))
        speakers.addWidget(self._combo, 1)
        body.addLayout(speakers)
        mic_row = QHBoxLayout()
        label = QLabel("Mic")
        label.setStyleSheet("font-size:20px;")
        label.setFixedWidth(label.fontMetrics().horizontalAdvance("0") * 14)
        mic_row.addWidget(label)
        self._mics = QMediaDevices.audioInputs()
        self._mic = QComboBox()
        self._mic.setStyleSheet("font-size:20px; background:#1a1a1a;")
        mic_names = [d.description() for d in self._mics]
        self._mic.addItems(mic_names)
        self._mic.setCurrentIndex(next((i for i, n in enumerate(mic_names) if "C920" in n), 0))
        mic_row.addWidget(self._mic, 1)
        self._cal_btn = QPushButton("Calibrate")
        self._cal_btn.setStyleSheet("font-size:20px; padding:6px 16px;")
        self._cal_btn.clicked.connect(self._calibrate)
        mic_row.addWidget(self._cal_btn)
        body.addLayout(mic_row)
        col.addWidget(self._body)

        self._cal = self._load_calibration()
        self._cal_source = self._cal_stream = None
        self._cal_timer = QTimer(self)
        self._cal_timer.timeout.connect(self._cal_poll)
        self._combo.currentIndexChanged.connect(self.reset)

        # these texts change while running and must not set the width of the window
        for label in (self._state, self._result, self._details):
            label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        texts.setStretchFactor(self._state, 1)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._chirp)
        self._ui_timer = QTimer(self)
        self._ui_timer.timeout.connect(self._show_video)
        self._ui_timer.start(250)
        self._listen_timer = QTimer(self)
        self._listen_timer.timeout.connect(self._listen)
        self._toggled(False)

    # ── calibration: how long between "play this chirp" and the mic hearing it ──
    @staticmethod
    def _load_calibration():
        try:
            with open(CALIBRATION_FILE, encoding="utf-8") as f:
                c = json.load(f)
            return {"speakers": str(c["speakers"]), "delay": float(c["delay"])}
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _pc_delay(self):
        """Calibrated delay in s for the selected speakers, or None."""
        if self._cal and self._cal["speakers"] == self._combo.currentText():
            return self._cal["delay"]
        return None

    def _open_mic(self):
        self._cal_source = QAudioSource(self._mics[self._mic.currentIndex()], audio_format())
        return self._cal_source.start()

    def _calibrate(self):
        if not self._mics or not self._devices:
            self._show_result("No microphone or speakers found", "#ff5252")
            return
        self._timer.stop()
        self._listen_timer.stop()
        self.stop()
        self._cal_found, self._cal_try = [], 0
        for w in (self._cal_btn, self._mic, self._combo):
            w.setEnabled(False)
        self._cal_next()

    def _cal_next(self):
        self._cal_try += 1
        self._show_result(f"Calibrating {len(self._cal_found) + 1} of {self.CAL_GOOD}   \u00b7   please stay quiet")
        self._cal_data, self._cal_samples, self._cal_t0 = bytearray(), 0, None
        self._cal_ms = self._cal_play = None
        self._cal_start = time.perf_counter()
        self._cal_stream = self._open_mic()
        if self._cal_stream is None:
            self._cal_end("Could not open the microphone", "#ff5252")
            return
        self._cal_timer.start(10)

    def _cal_poll(self):
        chunk = bytes(self._cal_stream.readAll())
        now = time.perf_counter()
        if chunk:
            self._cal_data.extend(chunk)
            # sample 0 was recorded at most this long ago; the fastest delivery is the best estimate
            t0 = now - len(self._cal_data) / 4 / RATE
            self._cal_t0 = t0 if self._cal_t0 is None else min(self._cal_t0, t0)
        elapsed = now - self._cal_start
        if self._cal_ms is None and elapsed > 0.8:
            self._cal_play = now
            self._cal_ms = self._clock_ms()
            self._play_chirp(self._cal_ms)
        elif elapsed > 4.6:
            self._cal_analyse()

    def _cal_analyse(self):
        self._cal_close()
        n = len(self._cal_data) // 4 * 4
        x = np.frombuffer(bytes(self._cal_data[:n]), np.float32).astype(float)
        found = locate(x)
        if found and found[0] == self._cal_ms & 0xFFFFFFFF:
            delay = self._cal_t0 + found[1] / RATE - self._cal_play
            if 0 < delay < 2:
                self._cal_found.append(delay)
        if len(self._cal_found) >= self.CAL_GOOD:
            delay = float(np.median(self._cal_found))
            self._cal = {"speakers": self._combo.currentText(), "delay": delay}
            try:
                with open(CALIBRATION_FILE, "w", encoding="utf-8") as f:
                    json.dump(self._cal, f)
            except OSError:
                pass
            self._cal_end(f"Calibrated: your PC takes {delay * 1000:.0f} ms", "#4caf50")
        elif self._cal_try >= self.CAL_TRIES:
            self._cal_end("I couldn't hear the chirp well enough. Speakers up?", "#ff5252")
        else:
            self._cal_next()

    def _cal_close(self):
        self._cal_timer.stop()
        if self._cal_source:
            self._cal_source.stop()
            self._cal_source.deleteLater()
        self._cal_source = self._cal_stream = None
        self.stop()

    def _cal_end(self, text, color):
        self._cal_close()
        for w in (self._cal_btn, self._mic, self._combo):
            w.setEnabled(True)
        self.reset()
        self.on_result(None)
        self._show_result(text, color)
        if self.is_on():
            self._timer.start(self.PERIOD_MS)
            self._listen_timer.start(50)

    def attach(self, player):
        if self._tap and self.is_on():
            self._tap.attach(player)

    def reset(self):
        if self._tap:
            self._tap.take()
        self._chunks.clear()
        self._sound = None
        self._show_result("Listening for the first chirp...", "#888")
        self._show_details()

    def _show_result(self, text, color="#ff9800"):
        self._result.setText(text)
        self._result.setStyleSheet(f"color:{color}; font-size:28px; font-weight:600;")

    def _show_details(self):
        fmt = lambda v: "\u2014" if v is None else f"{v:.2f} s"
        note = "" if self._pc_delay() is not None else "   \u00b7   not calibrated"
        self._details.setText(f"Picture takes {fmt(self._video_latency())}   \u00b7   "
                              f"Sound takes {fmt(self._sound)}{note}")

    def _listen(self):
        new = self._tap.take() if self._tap else []
        self._chunks.extend(new)
        peak = max((np.abs(x.astype(np.int32)).max() for _, x in new if len(x)), default=0)
        self._vu.feed(peak / 32768)
        now = time.perf_counter()
        while self._chunks and now - self._chunks[0][0] > 12:
            self._chunks.popleft()
        if now < self._next_search or not self._chunks:
            return
        self._next_search = now + 0.5
        x = np.concatenate([c for _, c in self._chunks]).astype(float) / 32768
        found = locate(x)
        if not found:
            return
        ms, sample = found
        first = 0
        for t0, c in self._chunks:
            if sample < first + len(c):
                heard = t0 + (sample - first) / RATE
                break
            first += len(c)
        self._chunks.clear()
        latency = heard - (now - (self._clock_ms() - ms) / 1000)
        if ms <= self._last_ms or not 0 < latency < 60:
            return
        self._last_ms = ms
        latency -= self._pc_delay() or 0
        self._sound = latency
        self._show_details()
        video = self._video_latency()
        if video is not None:
            self.on_result(latency - video)
        if video is None:
            self._show_result("Sound received. Waiting for the picture...", "#888")
        elif abs(latency - video) < 0.05:
            self._show_result("Your sound and picture are in sync", "#4caf50")
        else:
            where = "behind" if latency > video else "ahead of"
            self._show_result(f"Your sound is {abs(latency - video):.1f} s {where} the picture"
                              if abs(latency - video) >= 0.95 else
                              f"Your sound is {abs(latency - video) * 1000:.0f} ms {where} the picture")

    def is_on(self):
        return self.switch.isChecked()

    def _toggled(self, on):
        self.switch.setText("Stop test" if on else "Start test")
        self.switch.setStyleSheet(
            "QPushButton { font-size:20px; font-weight:600; padding:9px 4px; min-width:0px; border-radius:6px;" +
            ("background:#252525; color:#ccc; }" if on else "background:#ff9800; color:black; }") +
            "QPushButton:disabled { background:#222; color:#555; border-color:#2a2a2a; }")
        self._body.setVisible(on)
        self._update_header()
        if on:
            self.reset()
            self._chirp()
            self._timer.start(self.PERIOD_MS)
            self._listen_timer.start(50)
        else:
            self._timer.stop()
            self._listen_timer.stop()
            self._cal_close()
            for w in (self._cal_btn, self._mic, self._combo):
                w.setEnabled(True)
            self.stop()

    def _update_header(self):
        on = self.is_on()
        ready = on or self.receiving()
        self.switch.setEnabled(ready)
        self._state.setStyleSheet(f"color:{'#ff9800' if on else '#999'}; font-size:17px;")
        self._state.setText("Keep your mic on and your speakers up" if on else
                            "Is your sound early or late compared to your picture?" if ready else
                            "First tune in and receive your own signal")

    def _chirp(self):
        self._play_chirp(self._clock_ms())

    def _play_chirp(self, ms):
        self.stop()
        if not self._devices:
            self._state.setText("No speakers found")
            return
        self._buf = QBuffer()
        self._buf.setData(QByteArray(encode(ms).astype(np.float32).tobytes()))
        self._buf.open(QIODevice.OpenModeFlag.ReadOnly)
        self._sink = QAudioSink(self._devices[self._combo.currentIndex()], audio_format())
        self._sink.start(self._buf)

    def stop(self):
        if self._sink:
            self._sink.stop()
            self._sink.deleteLater()
            self._sink = None

    def _show_video(self):
        if self.is_on() and not self.connected():   # tuner was stopped
            self.switch.setChecked(False)
        self._update_header()
        self._show_details()
