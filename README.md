# NAVDAT Baseband Transmitter / Receiver (English Edition)

Two independent Python applications implemented from **ITU-R M.2010-3 (02/2026)**:

- `tx_app.py` — NAVDAT transmitter (baseband modulator): edit the message text, configure modulation/coding, output complex baseband IQ.
- `rx_app.py` — NAVDAT receiver (baseband demodulator): receive baseband IQ, auto-detect parameters, display decoded messages.

Neither application contains an RF section. Frequency up/down conversion, power amplification and antennas are handled by external hardware.

## Standalone EXE (recommended for other PCs)

Two self-contained Windows 64-bit executables are provided in `g:\NAVDAT_en\dist\`:

- `NAVDAT_TX.exe` — transmitter GUI
- `NAVDAT_RX.exe` — receiver GUI

Copy these two files to another Windows 64-bit PC (no Python, conda or dependency installation needed), start `NAVDAT_RX.exe` first and then `NAVDAT_TX.exe`. Leave the default UDP settings (`127.0.0.1:5000`) for a loopback on one PC; for two PCs set the transmitter's **Target IP** to the receiver's address and set the receiver's **Listen IP** to `0.0.0.0`. If Windows Firewall or antivirus prompts on first launch, allow the application and UDP port 5000.

Each EXE is a one-file bundle (~70 MB) and unpacks itself into a temporary folder at startup, so the first start may take a few seconds.

## Web interface (browser GUI — `mainweb` branch)

This branch adds a browser-based alternative to the Tkinter GUIs. The original `tx_app.py` / `rx_app.py` and the EXE builds are unchanged and remain available on the `main` branch.

Requirements on the computer that **runs the server**: Python 3.10+ with `numpy` and `matplotlib` (`pip install -r requirements.txt`). Client computers only need a modern browser — nothing is installed there.

On Windows, double-click `start_tx_web.bat` and `start_rx_web.bat`, or run in two terminals:

```bash
python tx_web.py        # opens http://127.0.0.1:8765/ in a browser
python rx_web.py        # opens http://127.0.0.1:8766/ in a browser
```

Add `--no-browser` if you want to open the address manually, and `--port N` to choose another web port (if a port is busy, the next free one is used automatically). Press Ctrl+C in the terminal to stop a server. The UDP baseband settings and format are identical to the desktop apps: start the receiver first, keep `127.0.0.1:5000` for a loopback, or set the transmitter target IP to the receiver address and the receiver listen IP to `0.0.0.0`. The web pages show live metrics, decoded messages, baseband/constellation plots, and let you export IQ samples or messages.

To use it on another PC, copy the `.py` files plus `requirements.txt`, install the two Python packages once, and run the two scripts. No EXE packaging is needed.

## 1. Environment

Use the conda `work` environment (numpy, matplotlib and tkinter are already installed):

```bash
conda activate work
python -c "import numpy, matplotlib, tkinter; print('ok')"
```

If anything is missing: `pip install numpy matplotlib`. The GUIs use Tkinter (Python standard library) plus Matplotlib — both free and cross-platform.

## 2. Run — baseband loopback (no hardware)

Open two terminals and activate the environment in both:

```bash
conda activate work
python g:\NAVDAT_en\rx_app.py
```

```bash
conda activate work
python g:\NAVDAT_en\tx_app.py
```

Both sides default to UDP `127.0.0.1:5000`. Type a message in the transmitter and click **Send One Frame** or **Start Continuous TX**; the receiver automatically finds the sync, decodes the frame and displays the message. With **Auto detect** enabled the receiver selects mode/bandwidth by sync correlation and reads modulation/code rate from the MIS; otherwise it uses the manual settings.

> For a local loopback keep the defaults (Mode A / 10 kHz / 4-QAM / rate 0.5). Between two machines set the transmitter's **Target IP** to the receiver address and the receiver's **Listen IP** to `0.0.0.0`. Changes to **Listen IP** / **Port** are applied automatically; the **Listener** indicator shows the active binding, and an invalid IP stops the listener instead of silently falling back to `0.0.0.0`.

If `python` is not on PATH, call the interpreter directly:

```bash
D:\ProgramData\miniconda3\envs\work\python.exe g:\NAVDAT_en\rx_app.py
D:\ProgramData\miniconda3\envs\work\python.exe g:\NAVDAT_en\tx_app.py
```

## 3. Baseband interface

| Item | Value |
|---|---|
| Sample rate | 48 kHz (fixed) |
| Sample format | complex64 (interleaved I/Q, little endian) |
| Transport | UDP, at most 4096 complex samples per datagram |
| Header | `>4sIIQ`: magic=`NDAT`, sequence number, sample count, timestamp (ns) |
| Frame | 15 OFDM symbols = 19200 samples = 400 ms (paced at the sample rate) |
| OFDM | Mode A: FFT 1152 / CP 128; Mode B: FFT 1024 / CP 256 |
| Bandwidth | 1 / 3 / 5 / 10 kHz, subcarrier counts per M.2010-3 Table 2 |
| Modulation | 4-QAM / 16-QAM / 64-QAM (Gray mapping) |

The transmitter can also save any frame as `.npy` (complex64) for offline analysis or replay into the receiver.

## 4. RF hardware integration

Feed the transmitter baseband IQ into the I/Q modulator input of the RF transmitter (48 kHz sampling, centre frequency assigned to the station). Feed the IF/baseband IQ from the receiver front end into the same UDP port with the same format. This software performs no up/down conversion, filtering or power-amplifier control.

## 5. Tests

```bash
conda activate work
python g:\NAVDAT_en\test_basic.py          # common parameter combinations
python g:\NAVDAT_en\test_basic.py --full   # all 48 mode/bandwidth/modulation/rate combinations
```

The tests cover CRC, scrambling, QAM, LDPC, packetisation, AWGN-channel loopback and the UDP baseband link.

## 6. Standards mapping and engineering simplifications

Implemented per M.2010-3: OFDM parameters, 400 ms / 15-symbol frames, sync-head and pilot sequences with 2x pilot power, energy-dispersal PRBS (X^9 + X^5 + 1), MIS/TIS information lengths and CRC-8, DS packet header and CRC-16, message header layout, LDPC rates and per-frame codeword planning.

To guarantee reliable interoperability between the two applications, the following parts use engineering-equivalent implementations:

1. **LDPC parity matrices**: the matrices printed in the PDF are broken by text layout; deterministic quasi-cyclic double-diagonal matrices with the same structure, length and rate are generated instead (layered min-sum decoding), identically in TX and RX.
2. **MIS/TIS polar codes**: the standard information lengths, CRC-8 and 100 reserved carriers are retained, but equal-length repetition codes (3x/2x) with soft combining are used.
3. **Text encoding**: the standard targets IA5 characters; this edition uses UTF-8, so non-ASCII text is supported.
4. **1 kHz / Mode B / rate 0.5** cannot carry the 16-byte message header, so rate 0.75 is automatically used (overlong text is truncated in narrow configurations).

These simplifications affect bit-exact interoperability with third-party equipment only; transmitter-to-receiver loopback within this package is complete.

## 7. Files

- `navdat_core.py` — physical layer and message codec
- `navdat_tables.py` — sync/pilot sequences extracted from the recommendation PDF
- `tx_app.py` / `rx_app.py` — the original Tkinter GUIs (`main` branch)
- `tx_web.py` / `rx_web.py` — browser-based TX/RX servers (`mainweb` branch)
- `web_common.py` / `web_pages.py` — standard-library HTTP server and embedded HTML/CSS/JS
- `start_tx_web.bat` / `start_rx_web.bat` — Windows one-click launchers for the web servers
- `test_basic.py` — loopback tests
- `_ref/` — standard texts extracted from the PDFs (for reference)
