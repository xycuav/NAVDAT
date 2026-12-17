"""NAVDAT web receiver: browser UI + live UDP baseband input.

Run with:  python rx_web.py [--port 8766] [--no-browser]
Open the printed http://127.0.0.1:<port>/ address in any browser.
"""

from __future__ import annotations

import argparse
import io
import ipaddress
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


def _profile_text(p: nc.Profile) -> str:
    return "{} / {} kHz / {} / rate {}".format(p.mode, p.bw_khz, p.modulation, p.rate)


class RxWebApp:
    def __init__(self):
        self.lock = threading.RLock()
        self.cfg = dict(ip="0.0.0.0", port=5000, mode="A", bw=10, mod="4QAM",
                        rate=0.5, auto=True, threshold=0.25)
        self.running = True
        self.samples = np.zeros(0, dtype=np.complex64)
        self.receivers = {}
        self.messages = []
        self.logs = []
        self.last_cells = None
        self.last_psd = None
        self.waterfall = np.zeros((90, 256), dtype=np.float32)
        self.frames_ok = 0
        self.frames_bad = 0
        self.sync = "--"
        self.snr = "-- dB"
        self.cfo = "-- Hz"
        self.evm = "--"
        self.listener = "starting..."
        self.sock = None
        self.bound_endpoint = None
        self.last_attempt = None
        self.plot_seq = 0
        self.port = None
        self._plot_png = self._placeholder_png()
        self._last_plot = 0.0
        self.log("Ready. Listening on UDP {}:{}, sample rate {} Hz".format(
            self.cfg["ip"], self.cfg["port"], nc.FS))
        threading.Thread(target=self._udp_loop, daemon=True).start()
        threading.Thread(target=self._decode_loop, daemon=True).start()

    # ------------------------------------------------------------- helpers
    def log(self, msg: str):
        with self.lock:
            self.logs.append("[{}] {}".format(time.strftime("%H:%M:%S"), msg))
            if len(self.logs) > 200:
                self.logs.pop(0)

    def page(self) -> str:
        return web_pages.RX_PAGE

    def plot_png(self) -> bytes:
        with self.lock:
            return self._plot_png

    def status(self) -> dict:
        with self.lock:
            return dict(
                cfg=dict(self.cfg), listener=self.listener, sync=self.sync,
                snr=self.snr, cfo=self.cfo, evm=self.evm,
                frames="OK {} / Failed {}".format(self.frames_ok, self.frames_bad),
                messages=list(self.messages[-100:]), logs=list(self.logs),
                plot_seq=self.plot_seq)

    def _sync_config(self, data: dict):
        allowed = set(self.cfg)
        with self.lock:
            self.cfg.update({k: v for k, v in data.items() if k in allowed})
            cfg = dict(self.cfg)
        ipaddress.ip_address(str(cfg["ip"]).strip())
        port = int(cfg["port"])
        if not 1 <= port <= 65535:
            raise ValueError("port must be 1-65535")
        nc.Profile(cfg["mode"], int(cfg["bw"]), cfg["mod"], float(cfg["rate"]))
        float(cfg["threshold"])
        self.log("Configuration updated: listen {}:{}".format(cfg["ip"], port))

    # ------------------------------------------------------------- threads
    def _udp_loop(self):
        while self.running:
            with self.lock:
                ip = str(self.cfg["ip"]).strip() or "0.0.0.0"
                port = int(self.cfg["port"])
            want = (ip, port)
            if self.bound_endpoint != want:
                if self.sock is not None:
                    try:
                        self.sock.close()
                    except OSError:
                        pass
                    self.sock = None
                    self.bound_endpoint = None
                if want == self.last_attempt:
                    time.sleep(0.3)
                    continue
                self.last_attempt = want
                try:
                    ipaddress.ip_address(ip)
                    if not 1 <= port <= 65535:
                        raise ValueError("port must be 1-65535")
                    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
                    s.bind(want)
                    s.settimeout(0.4)
                    self.sock = s
                    self.bound_endpoint = want
                    with self.lock:
                        self.listener = "{}:{}".format(*want)
                    self.log("UDP listener started on {}:{}".format(*want))
                except (ValueError, OSError) as exc:
                    self.bound_endpoint = None
                    with self.lock:
                        self.listener = "INVALID - listener stopped"
                    self.log("Cannot listen on {}:{} - {}".format(ip, port, exc))
                    time.sleep(0.5)
                continue
            try:
                packet, _ = self.sock.recvfrom(65535)
                if len(packet) < nc.UDP_HEADER.size:
                    continue
                magic, seq, count, ts = nc.UDP_HEADER.unpack_from(packet)
                if magic != b"NDAT" or count <= 0:
                    continue
                data = np.frombuffer(packet, dtype=np.complex64,
                                     offset=nc.UDP_HEADER.size, count=count)
                with self.lock:
                    self.samples = np.concatenate([self.samples, data.astype(np.complex64)])
                    if len(self.samples) > nc.FRAME_SAMPLES * 5:
                        self.samples = self.samples[-nc.FRAME_SAMPLES * 4:]
            except socket.timeout:
                continue
            except OSError as exc:
                self.log("UDP error: {}".format(exc))
                self.sock = None
                self.bound_endpoint = None
                time.sleep(0.5)

    def _candidates(self):
        with self.lock:
            cfg = dict(self.cfg)
        if cfg["auto"]:
            return [(m, b) for m in ("A", "B") for b in (1, 3, 5, 10)]
        return [(cfg["mode"], int(cfg["bw"]))]

    def _receiver(self, mode, bw):
        with self.lock:
            cfg = dict(self.cfg)
        key = (mode, bw, cfg["mod"], cfg["rate"])
        with self.lock:
            if key not in self.receivers:
                p = nc.Profile(mode, bw, cfg["mod"], cfg["rate"])
                self.receivers[key] = nc.NAVDATReceiver(p)
                if len(self.receivers) > 16:
                    self.receivers.clear()
            return self.receivers[key]

    def _decode_loop(self):
        while self.running:
            time.sleep(0.18)
            with self.lock:
                buf = self.samples.copy()
                threshold = float(self.cfg["threshold"])
            if len(buf) < nc.FRAME_SAMPLES:
                self._waterfall_update(buf)
                self._maybe_plot()
                continue

            best = None
            for mode, bw in self._candidates():
                try:
                    rx = self._receiver(mode, bw)
                    off, metric, cfo = rx.find_frame(buf)
                    if best is None or metric > best[1]:
                        best = (rx, metric, off, cfo)
                except Exception:
                    continue
            if best is None:
                self._waterfall_update(buf)
                self._maybe_plot()
                continue
            rx, metric, off, cfo = best
            with self.lock:
                self.sync = "{:.3f}".format(metric)
            if metric < threshold:
                self._waterfall_update(buf)
                with self.lock:
                    if len(self.samples) > nc.FRAME_SAMPLES * 3:
                        self.samples = self.samples[-nc.FRAME_SAMPLES * 2:]
                self._maybe_plot()
                continue
            if off + nc.FRAME_SAMPLES > len(buf):
                continue
            try:
                result = rx.demodulate(buf, off, cfo)
            except Exception as exc:
                result = nc.DemodResult(False, reason=str(exc))
            self._handle_result(result)
            consumed = max(nc.FRAME_SAMPLES, off + nc.FRAME_SAMPLES)
            with self.lock:
                if consumed <= len(self.samples):
                    self.samples = self.samples[consumed:]
            self._waterfall_update(buf)
            self._maybe_plot()

    def _waterfall_update(self, buf):
        if len(buf) < 4096:
            return
        seg = buf[-8192:]
        psd = np.abs(np.fft.fft(seg * np.hanning(len(seg)), n=512)) ** 2
        psd = 10 * np.log10(psd + 1e-12)
        psd = np.fft.fftshift(psd)
        row = np.interp(np.linspace(0, 511, 256), np.arange(512), psd)
        with self.lock:
            self.last_psd = psd
            self.waterfall = np.roll(self.waterfall, -1, axis=0)
            self.waterfall[-1] = row

    def _handle_result(self, r: nc.DemodResult):
        with self.lock:
            self.snr = "{:.1f} dB".format(r.snr_db)
            self.cfo = "{:.1f} Hz".format(r.cfo_hz)
            self.evm = "{:.3f}".format(r.evm)
            if r.cells is not None:
                self.last_cells = np.asarray(r.cells)[:2000]
            ts = time.strftime("%Y-%m-%d %H:%M:%S")
            if r.ok and r.message is not None:
                self.frames_ok += 1
                station = r.tis.get("station", "--") if r.tis else "--"
                profile = _profile_text(r.profile) if r.profile else "--"
                detail = ("Time: {}\nMode: {}\nStation info: {}\nPriority: {}   Subject: {}   Number: {}\n"
                          "Broadcast: {}\n\n{}").format(
                              ts, profile, r.tis, r.message.priority, r.message.subject,
                              r.message.number, r.message.broadcast, r.message.text)
                self.messages.append(dict(
                    time=ts, priority=r.message.priority, subject=r.message.subject,
                    station=station, text=r.message.text.replace("\n", " ")[:100],
                    detail=detail))
                if len(self.messages) > 500:
                    self.messages.pop(0)
                log = "Decoded: {} / {} bytes / SNR {:.1f} dB".format(
                    profile, len(r.message.text.encode()), r.snr_db)
            else:
                self.frames_bad += 1
                log = "Frame rejected: {} (SNR {:.1f} dB)".format(r.reason, r.snr_db)
        self.log(log)

    # --------------------------------------------------------------- plots
    @staticmethod
    def _placeholder_png() -> bytes:
        fig = Figure(figsize=(6.6, 6.2), dpi=100)
        fig.text(0.5, 0.5, "Waiting for baseband samples on UDP",
                 ha="center", va="center", color="#66788a")
        bio = io.BytesIO()
        fig.savefig(bio, format="png", dpi=100)
        return bio.getvalue()

    def _maybe_plot(self):
        now = time.time()
        with self.lock:
            if now - self._last_plot < 0.5:
                return
            cells = None if self.last_cells is None else np.asarray(self.last_cells).copy()
            psd = None if self.last_psd is None else self.last_psd.copy()
            waterfall = self.waterfall.copy()
        try:
            png = self._draw_plot(cells, psd, waterfall)
        except Exception as exc:
            self.log("Plot error: {}".format(exc))
            return
        with self.lock:
            self._plot_png = png
            self.plot_seq += 1
            self._last_plot = now

    @staticmethod
    def _draw_plot(cells, psd, waterfall) -> bytes:
        fig = Figure(figsize=(6.6, 6.2), dpi=100)
        ax_const = fig.add_subplot(311)
        ax_spec = fig.add_subplot(312)
        ax_water = fig.add_subplot(313)

        if cells is not None:
            ax_const.scatter(cells.real, cells.imag, s=7, alpha=0.6)
        ax_const.axhline(0, color="gray", lw=0.5)
        ax_const.axvline(0, color="gray", lw=0.5)
        ax_const.set_title("Equalized constellation")
        ax_const.set_xlim(-1.6, 1.6)
        ax_const.set_ylim(-1.6, 1.6)
        ax_const.set_aspect("equal")

        if psd is not None:
            f = np.fft.fftshift(np.fft.fftfreq(512, 1 / nc.FS)) / 1000
            ax_spec.plot(f, psd, lw=0.7)
            ax_spec.set_xlim(-8, 8)
        ax_spec.set_title("Live spectrum (dB)")
        ax_spec.set_xlabel("kHz")
        ax_spec.grid(alpha=0.3)

        ax_water.imshow(waterfall, aspect="auto", origin="lower",
                        extent=[-nc.FS / 2000, nc.FS / 2000, 0, waterfall.shape[0]],
                        cmap="magma", vmin=-20, vmax=45)
        ax_water.set_title("Waterfall")
        ax_water.set_xlabel("kHz")
        fig.tight_layout()
        bio = io.BytesIO()
        fig.savefig(bio, format="png", dpi=100)
        return bio.getvalue()

    # ---------------------------------------------------------------- HTTP
    def api(self, method, path, query, handler):
        if method == "POST" and path == "/api/config":
            self._sync_config(handler.request_json())
            return self.status()
        if method == "POST" and path == "/api/clear":
            with self.lock:
                self.messages.clear()
            self.log("Messages cleared")
            return self.status()
        if method == "GET" and path == "/api/messages.txt":
            with self.lock:
                records = list(self.messages)
            lines = []
            for m in records:
                lines.append("=" * 60)
                lines.append(m["detail"])
            text = "\n".join(lines) if lines else "No messages yet\n"
            return (text.encode("utf-8"),
                    {"Content-Disposition": 'attachment; filename="navdat_messages.txt"'})
        return None

    def stop(self):
        self.running = False
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass


def main():
    ap = argparse.ArgumentParser(description="NAVDAT web receiver (browser GUI, live UDP baseband)")
    ap.add_argument("--port", type=int, default=8766, help="preferred local web port (default 8766)")
    ap.add_argument("--no-browser", action="store_true", help="do not open a browser automatically")
    args = ap.parse_args()
    app = RxWebApp()
    web_common.serve(app, args.port, open_browser=not args.no_browser)


if __name__ == "__main__":
    main()
