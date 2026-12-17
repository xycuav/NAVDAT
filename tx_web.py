"""NAVDAT web transmitter: browser UI + UDP baseband output.

Run with:  python tx_web.py [--port 8765] [--no-browser]
Open the printed http://127.0.0.1:<port>/ address in any browser.
"""

from __future__ import annotations

import argparse
import io
import socket
import threading
import time

import matplotlib
matplotlib.use("Agg")

import numpy as np
from matplotlib.figure import Figure

import navdat_core as nc
import web_common
import web_pages


class TxWebApp:
    def __init__(self):
        self.lock = threading.RLock()
        self.cfg = dict(mode="A", bw=10, mod="4QAM", rate=0.5, gain=0.6,
                        ip="127.0.0.1", port=5000, interval=0.4,
                        priority="Routine", subject=1, number=1,
                        broadcast="General", station="ID", area=3, station_no=85,
                        text="NAVDAT baseband loopback test: this message was sent by the transmitter.")
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.running = False
        self.stop_event = threading.Event()
        self.worker = None
        self.seq = 0
        self.frame_no = 0
        self.last_frame = None
        self.logs = []
        self.plot_seq = 0
        self.port = None
        self._plot_png = self._placeholder_png()
        self.log("Ready. UDP target {}:{}, sample rate {} Hz".format(
            self.cfg["ip"], self.cfg["port"], nc.FS))

    # ------------------------------------------------------------- helpers
    def log(self, msg: str):
        with self.lock:
            self.logs.append("[{}] {}".format(time.strftime("%H:%M:%S"), msg))
            if len(self.logs) > 200:
                self.logs.pop(0)

    def page(self) -> str:
        return web_pages.TX_PAGE

    def plot_png(self) -> bytes:
        with self.lock:
            return self._plot_png

    def status(self) -> dict:
        with self.lock:
            cfg = dict(self.cfg)
            frame_no, running, seq = self.frame_no, self.running, self.plot_seq
            logs = list(self.logs)
        try:
            p = nc.Profile(cfg["mode"], cfg["bw"], cfg["mod"], cfg["rate"])
            profile = "{} mode / {} kHz / {} / rate {}".format(p.mode, p.bw_khz, p.modulation, p.rate)
            capacity = p.payload_bytes
        except Exception:
            profile, capacity = "--", 0
        return dict(cfg=cfg, frame_no=frame_no, running=running, profile=profile,
                    payload_bytes=capacity, logs=logs, plot_seq=seq)

    def _sync_config(self, data: dict):
        allowed = set(self.cfg)
        with self.lock:
            self.cfg.update({k: v for k, v in data.items() if k in allowed})
            cfg = dict(self.cfg)
        nc.Profile(cfg["mode"], int(cfg["bw"]), cfg["mod"], float(cfg["rate"]))
        int(cfg["port"])
        float(cfg["gain"])
        float(cfg["interval"])
        self.log("Configuration updated")

    def _message(self, cfg: dict) -> nc.Message:
        return nc.Message(text=str(cfg["text"]), priority=cfg["priority"],
                          subject=int(cfg["subject"]), number=int(cfg["number"]),
                          broadcast=cfg["broadcast"], station=cfg["station"])

    def _send(self, frame: np.ndarray, cfg: dict):
        payload = np.asarray(frame, dtype=np.complex64).tobytes()
        step = nc.UDP_CHUNK * 8
        target = (cfg["ip"], int(cfg["port"]))
        with self.lock:
            seq = self.seq
        for pos in range(0, len(payload), step):
            chunk = payload[pos:pos + step]
            packet = nc.UDP_HEADER.pack(b"NDAT", seq, len(chunk) // 8, time.time_ns()) + chunk
            self.sock.sendto(packet, target)
            seq = (seq + 1) & 0xFFFFFFFF
            if pos + step < len(payload):
                time.sleep(step / 8 / nc.FS)
        with self.lock:
            self.seq = seq

    def _send_frame(self):
        with self.lock:
            cfg = dict(self.cfg)
        p = nc.Profile(cfg["mode"], int(cfg["bw"]), cfg["mod"], float(cfg["rate"]))
        frame = nc.modulate_frame(p, self._message(cfg), float(cfg["gain"]),
                                  cfg["station"], int(cfg["area"]), int(cfg["station_no"]))
        self._send(frame, cfg)
        try:
            png = self._draw_plot(frame, p)
        except Exception as exc:
            self.log("Plot error: {}".format(exc))
            png = self._plot_png
        with self.lock:
            self.last_frame = frame
            self._plot_png = png
            self.plot_seq += 1
            self.frame_no += 1
            no = self.frame_no
        self.log("Sent frame {} ({} samples / {} bytes)".format(no, len(frame), p.payload_bytes))

    def _continuous(self):
        while not self.stop_event.is_set():
            try:
                self._send_frame()
            except Exception as exc:
                self.log("TX error: {}".format(exc))
                break
            with self.lock:
                interval = float(self.cfg["interval"])
            self.stop_event.wait(max(0.05, interval))
        with self.lock:
            self.running = False

    # --------------------------------------------------------------- plots
    @staticmethod
    def _placeholder_png() -> bytes:
        fig = Figure(figsize=(6.6, 3.8), dpi=100)
        fig.text(0.5, 0.5, "Press 'Send One Frame' to generate baseband plots",
                 ha="center", va="center", color="#66788a")
        bio = io.BytesIO()
        fig.savefig(bio, format="png", dpi=100)
        return bio.getvalue()

    @staticmethod
    def _draw_plot(frame: np.ndarray, p: nc.Profile) -> bytes:
        fig = Figure(figsize=(6.6, 3.8), dpi=100)
        gs = fig.add_gridspec(2, 2, width_ratios=[1.9, 1.0])
        ax_wave = fig.add_subplot(gs[0, 0])
        ax_spec = fig.add_subplot(gs[1, 0])
        ax_const = fig.add_subplot(gs[:, 1])

        sym_len = p.nfft + p.cp
        seg = frame[5 * sym_len:6 * sym_len]
        t = np.arange(len(seg)) / float(nc.FS) * 1000
        ax_wave.plot(t, seg.real, lw=0.7, label="I")
        ax_wave.plot(t, seg.imag, lw=0.7, alpha=0.6, label="Q")
        ax_wave.set_title("Baseband waveform - data symbol 5 (I/Q)", fontsize=9)
        ax_wave.set_xlabel("ms")
        ax_wave.legend(loc="upper right", fontsize=8)
        ax_wave.grid(alpha=0.3)

        spec = np.fft.fftshift(np.fft.fft(frame))
        freqs = np.fft.fftshift(np.fft.fftfreq(len(frame), 1 / nc.FS)) / 1000
        band = np.abs(freqs) <= max(6, p.bw_khz * 0.7)
        ax_spec.plot(freqs[band], 20 * np.log10(np.abs(spec[band]) + 1e-6), lw=0.8)
        ax_spec.set_title("Baseband spectrum (whole frame)", fontsize=9)
        ax_spec.set_xlabel("kHz")
        ax_spec.set_ylabel("dB")
        ax_spec.grid(alpha=0.3)

        cells, pilot_mag = [], []
        for s in range(1, nc.NSYM):
            offset = s * sym_len + p.cp
            spectrum = np.fft.fft(frame[offset:offset + p.nfft]) / p.nfft
            for k in p.pilot_carriers(s):
                pilot_mag.append(abs(spectrum[int(k) % p.nfft]))
            for k in p.data_carriers(s):
                cells.append(spectrum[int(k) % p.nfft])
        if cells:
            c = np.asarray(cells)
            # Undo the TX level scaling using the known pilot magnitude sqrt(2).
            scale = (float(np.mean(pilot_mag)) / np.sqrt(2.0) if pilot_mag
                     else float(np.sqrt(np.mean(np.abs(c) ** 2))))
            if scale > 1e-12:
                c = c / scale
            ax_const.scatter(c.real, c.imag, s=6, alpha=0.65)
        ax_const.axhline(0, color="gray", lw=0.5)
        ax_const.axvline(0, color="gray", lw=0.5)
        ax_const.set_title("DS constellation ({})".format(p.modulation), fontsize=9)
        ax_const.set_xlim(-1.4, 1.4)
        ax_const.set_ylim(-1.4, 1.4)
        ax_const.set_aspect("equal")
        ax_const.tick_params(labelsize=8)
        ax_const.grid(alpha=0.3)
        fig.tight_layout()
        bio = io.BytesIO()
        fig.savefig(bio, format="png", dpi=100)
        return bio.getvalue()

    # ---------------------------------------------------------------- HTTP
    def api(self, method, path, query, handler):
        if method == "POST" and path == "/api/config":
            self._sync_config(handler.request_json())
            return self.status()
        if method == "POST" and path == "/api/send":
            self._sync_config(handler.request_json())
            self._send_frame()
            return self.status()
        if method == "POST" and path == "/api/continuous":
            data = handler.request_json()
            start = bool(data.get("start", False))
            with self.lock:
                already = self.running
            if start and not already:
                self.stop_event.clear()
                self.running = True
                self.worker = threading.Thread(target=self._continuous, daemon=True)
                self.worker.start()
                self.log("Continuous TX started")
            elif not start and already:
                self.stop_event.set()
                self.running = False
                self.log("Continuous TX stopped")
            return self.status()
        if method == "GET" and path == "/api/iq.npy":
            with self.lock:
                frame = self.last_frame
            if frame is None:
                raise ValueError("Send a frame first to generate baseband IQ")
            bio = io.BytesIO()
            np.save(bio, frame.astype(np.complex64))
            return bio.getvalue(), {"Content-Disposition": 'attachment; filename="navdat_tx.npy"'}
        return None

    def stop(self):
        self.stop_event.set()
        with self.lock:
            self.running = False
        if self.worker is not None:
            self.worker.join(timeout=1.0)
        self.sock.close()


def main():
    ap = argparse.ArgumentParser(description="NAVDAT web transmitter (browser GUI, UDP baseband output)")
    ap.add_argument("--port", type=int, default=8765, help="preferred local web port (default 8765)")
    ap.add_argument("--no-browser", action="store_true", help="do not open a browser automatically")
    args = ap.parse_args()
    app = TxWebApp()
    web_common.serve(app, args.port, open_browser=not args.no_browser)


if __name__ == "__main__":
    main()
