# LAGCAST™ : DATV Latency Meter

How long does your DATV picture take to go out and come back? And is your sound in sync with it?
LAGCAST measures both, locally or through QO-100.

![LAGCAST](docs/screenshot.png)

## What it measures

- **Latency**: the left half of the screen shows a barcode with the time in it. You film it, transmit it,
  and when it comes back LAGCAST reads the barcode and knows how old the picture is.
- **Lip sync**: same trick with sound. LAGCAST plays a chirp with the time in it, your mic picks it up,
  and LAGCAST listens for it in the received stream.

## Download

Get **LAGCAST_Portable** from the [Releases](../../releases/latest) page, unzip it and double-click `LAGCAST.exe`.
Nothing to install, VLC is included.

You need:

- Windows 10 or 11, 64-bit
- A MiniTiouner (FTDI D2XX driver) or a PicoTuner (WinUSB driver)
- Your own DATV transmitter, and a webcam

## Quick start

1. Point your webcam at the screen, so it sees the barcode
2. Start transmitting
3. Choose your tuner
   - **Local**: pick your symbol rate and press *Scan*
   - **QO-100**: click your own signal in the spectrum
4. Wait for the green *Measuring*
5. For lip sync: mic on, speakers up, press *Start test* (and *Calibrate* the first time)

## Running from source

With 64-bit VLC 3 installed:

```
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python latency_lab.py
```

To build the portable exe: `pip install pyinstaller`, then `pwsh -File build_exe.ps1`.

## Credits and licence

GNU GPL v3, see [LICENSE](LICENSE).

- Tuner code from [Open Tuner](https://github.com/tomvdb/open_tuner) by Tom ZR6TG and contributors
- QO-100 spectrum by [BATC](https://eshail.batc.org.uk)
- [VLC](https://www.videolan.org) by VideoLAN

73 de HB9IIU
