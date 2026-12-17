"""The Help window of LAGCAST."""
import json
import os

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import (QButtonGroup, QCheckBox, QDialog, QGridLayout, QHBoxLayout, QLabel,
                             QPushButton, QVBoxLayout, QWidget)

VERSION = "1.0.0"

SETTINGS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "settings.json")


def read_settings():
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_setting(key, value):
    data = read_settings()
    data[key] = value
    with open(SETTINGS, "w", encoding="utf-8") as f:
        json.dump(data, f)


def show_at_startup():
    return not read_settings().get("hide_help", False)

ICON = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lagcast.png")


def _card(icon, title, text):
    card = QWidget()
    card.setObjectName("helpcard")
    card.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
    row = QHBoxLayout(card)
    row.setContentsMargins(18, 10, 18, 10)
    row.setSpacing(20)
    pic = QLabel(icon)
    pic.setFixedWidth(64)
    pic.setAlignment(Qt.AlignmentFlag.AlignCenter)
    pic.setStyleSheet("font-family:'Segoe UI Emoji'; font-size:44px;")
    row.addWidget(pic)
    html = f"<b style='color:#ff9800'>{title}</b>"
    if text:
        html += f"<br>{text}"
    label = QLabel(html)
    label.setWordWrap(True)
    label.setStyleSheet("font-size:27px;")
    row.addWidget(label, 1)
    return card


def _page(cards):
    page = QWidget()
    col = QVBoxLayout(page)
    col.setContentsMargins(0, 0, 0, 0)
    col.setSpacing(10)
    for c in cards:
        col.addWidget(_card(*c))
    col.addStretch()
    return page


PAGES = [
    ("\U0001F4A1  What is it?", [
        ("\u23F1\uFE0F", "Latency",
         "How long your picture takes to go out and come back."),
        ("\U0001F444", "Lip sync",
         "Whether your sound is early or late compared to your picture."),
        ("\U0001F4F7", "How is that possible?",
         "The left half of the screen shows a barcode with the time in it. You film it and transmit it. "
         "When it comes back, LAGCAST reads the barcode and knows how old the picture is."),
        ("\U0001F50A", "And the sound?",
         "Same trick. LAGCAST plays a chirp with the time in it, your mic picks it up, "
         "and LAGCAST listens for it when it comes back."),
    ]),
    ("\U0001F3E0  Local test", [
        ("\U0001F4F7", "1.  Point your webcam at this screen", "It must see the barcode on the left."),
        ("\U0001F4E1", "2.  Start transmitting", "A short local hop is enough, no satellite needed."),
        ("\U0001F39B\uFE0F", "3.  Choose your tuner, and mode \u201cLocal\u201d", ""),
        ("\U0001F50D", "4.  Pick your symbol rate, press Scan", "LAGCAST finds your transmitter by itself."),
        ("\u2705", "5.  Wait for the green \u201cMeasuring\u201d", "Your latency appears."),
        ("\U0001F444", "Lip sync?",
         "Mic on, speakers up, press <b>Start test</b>. The first time, also press <b>Calibrate</b>."),
    ]),
    ("\U0001F6F0\uFE0F  QO-100 test", [
        ("\U0001F4F7", "1.  Point your webcam at this screen", "It must see the barcode on the left."),
        ("\U0001F4E1", "2.  Start transmitting to QO-100", ""),
        ("\U0001F39B\uFE0F", "3.  Choose your tuner, and mode \u201cQO-100\u201d", "Check your LNB frequency."),
        ("\U0001F446", "4.  Click your own signal in the spectrum", "The tuner goes there by itself."),
        ("\u2705", "5.  Wait for the green \u201cMeasuring\u201d", "Your latency appears."),
        ("\U0001F444", "Lip sync?",
         "Mic on, speakers up, press <b>Start test</b>. The first time, also press <b>Calibrate</b>."),
    ]),
]


class HelpDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("LAGCAST Help")
        self.setStyleSheet("""
            QWidget { font-family:'Segoe UI'; background:#111; }
            QLabel { background:transparent; }
            QWidget#helpcard { background:#1b1b1b; border:1px solid #2a2a2a; border-radius:10px; }
            QPushButton { font-size:26px; padding:12px 10px; border-radius:8px;
                          background:#1b1b1b; color:#aaa; border:1px solid #2a2a2a; }
            QPushButton:hover { background:#252525; }
            QPushButton:checked { background:#ff9800; color:black; font-weight:600; }
            QCheckBox { font-size:23px; color:#aaa; spacing:12px; background:transparent; }
            QCheckBox::indicator { width:28px; height:28px; border:2px solid #555; border-radius:6px; }
            QCheckBox::indicator:checked { background:#ff9800; border-color:#ff9800; }
        """)
        col = QVBoxLayout(self)
        col.setContentsMargins(22, 18, 22, 18)
        col.setSpacing(14)

        head = QHBoxLayout()
        head.setSpacing(18)
        icon = QLabel()
        icon.setPixmap(QPixmap(ICON).scaled(88, 88, Qt.AspectRatioMode.KeepAspectRatio,
                                            Qt.TransformationMode.SmoothTransformation))
        head.addWidget(icon)
        title = QLabel("<span style='font-size:46px; font-weight:700; color:#ff9800'>LAGCAST</span>"
                       "<sup style='color:#ff9800'>TM</sup><br>"
                       f"<span style='font-size:23px; color:#999'>DATV Latency Meter  \u00b7  by HB9IIU  \u00b7  v{VERSION}</span>")
        head.addWidget(title, 1)
        col.addLayout(head)

        tabs = QHBoxLayout()
        tabs.setSpacing(10)
        self._pages = []
        group = QButtonGroup(self)
        for i, (name, cards) in enumerate(PAGES):
            b = QPushButton(name)
            b.setCheckable(True)
            b.setChecked(i == 0)
            b.setAutoDefault(False)
            group.addButton(b, i)
            tabs.addWidget(b, 1)
            self._pages.append(_page(cards))
        group.idClicked.connect(self._show_page)
        self.tab_buttons = group
        col.addLayout(tabs)
        for i, page in enumerate(self._pages):
            page.setVisible(i == 0)
            col.addWidget(page, 1)

        bottom = QGridLayout()
        for c in (0, 2):
            bottom.setColumnStretch(c, 1)
        self.dont_show = QCheckBox("Don't show again")
        self.dont_show.setChecked(not show_at_startup())
        bottom.addWidget(self.dont_show, 0, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        close = QPushButton("Close")
        close.setFixedWidth(200)
        close.clicked.connect(self.accept)
        bottom.addWidget(close, 0, 1)
        col.addLayout(bottom)

        self._fit()

    def _show_page(self, index):
        for i, page in enumerate(self._pages):
            page.setVisible(i == index)
        self._fit()

    def _fit(self):
        """As tall as the current tab needs, centred on the app."""
        area = self.parent().geometry()
        w = min(1000, area.width() // 2 - 10)
        lay = self.layout()
        lay.invalidate()
        lay.activate()
        need = lay.totalHeightForWidth(w) if lay.hasHeightForWidth() else lay.totalSizeHint().height()
        h = min(need, area.height() - 10)
        self.resize(w, h)
        self.move(area.x() + (area.width() - w) // 2, area.y() + (area.height() - h) // 2)

    def done(self, result):
        try:
            save_setting("hide_help", self.dont_show.isChecked())
        except OSError:
            pass
        super().done(result)
