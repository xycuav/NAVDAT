"""NAVDAT baseband receiver (demodulator) - Tkinter + Matplotlib GUI.

Receives 48 kHz complex baseband IQ (complex64) over UDP, performs frame sync,
channel estimation, MIS/TIS decoding, LDPC decoding and message display.
Propagation mode, bandwidth, modulation and code rate are auto-detected.
"""

from __future__ import annotations

import ipaddress
import queue
import socket
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk

import matplotlib
matplotlib.use("TkAgg")
matplotlib.rcParams["font.sans-serif"] = ["DejaVu Sans", "Arial"]
matplotlib.rcParams["axes.unicode_minus"] = False
import numpy as np
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from matplotlib.figure import Figure

import navdat_core as nc


class RxApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("NAVDAT Receiver / Baseband Demodulator")
        self.root.geometry("1220x840")

        self.q = queue.Queue()
        self.lock = threading.Lock()
        self.running = True
        self.samples = np.zeros(0, dtype=np.complex64)
        self.receivers = {}
        self.messages = []
        self.last_cells = None
        self.last_psd = None
        self.waterfall = np.zeros((90, 256), dtype=np.float32)
        self.frames_ok = 0
        self.frames_bad = 0
        self.sock = None
        self.bound_endpoint = None
        self.last_attempt = None

        self.ip = tk.StringVar(value="0.0.0.0")
        self.port = tk.IntVar(value=5000)
        self.mode = tk.StringVar(value="A")
        self.bw = tk.IntVar(value=10)
        self.mod = tk.StringVar(value="4QAM")
        self.rate = tk.StringVar(value="0.5")
        self.auto = tk.BooleanVar(value=True)
        self.threshold = tk.DoubleVar(value=0.25)

        self.snr_var = tk.StringVar(value="-- dB")
        self.cfo_var = tk.StringVar(value="-- Hz")
        self.sync_var = tk.StringVar(value="--")
        self.evm_var = tk.StringVar(value="--")
        self.stat_var = tk.StringVar(value="OK 0 / Failed 0")
        self.listen_var = tk.StringVar(value="starting...")
        self.cfg = {}

        self._build_ui()
        self._sync_config()
        self._start_threads()
        self.root.after(150, self._poll)
        self._log("Ready. Listening on UDP {}:{}, sample rate {} Hz".format(self.ip.get(), self.port.get(), nc.FS))

    # ------------------------------------------------------------------ UI
    def _build_ui(self):
        root = self.root
        cfg = ttk.LabelFrame(root, text="Receiver Settings", padding=8)
        cfg.pack(fill=tk.X, padx=8, pady=6)

        def add(label, widget, row, col):
            ttk.Label(cfg, text=label).grid(row=row, column=col, sticky="w", padx=(4, 4))
            widget.grid(row=row, column=col + 1, sticky="w", padx=(2, 14))

        add("Listen IP", ttk.Entry(cfg, textvariable=self.ip, width=14), 0, 0)
        add("Port", ttk.Entry(cfg, textvariable=self.port, width=7), 0, 2)
        add("Mode", ttk.Combobox(cfg, values=["A", "B"], textvariable=self.mode, width=6, state="readonly"), 0, 4)
        add("Bandwidth kHz", ttk.Combobox(cfg, values=[1, 3, 5, 10], textvariable=self.bw, width=6, state="readonly"), 0, 6)
        add("DS modulation", ttk.Combobox(cfg, values=["4QAM", "16QAM", "64QAM"], textvariable=self.mod, width=9, state="readonly"), 1, 0)
        add("Code rate", ttk.Combobox(cfg, values=["0.5", "0.75"], textvariable=self.rate, width=6, state="readonly"), 1, 2)
        add("Sync threshold", ttk.Entry(cfg, textvariable=self.threshold, width=6), 1, 4)
        ttk.Checkbutton(cfg, text="Auto detect (mode/bandwidth from sync correlation; modulation/rate from MIS)",
                        variable=self.auto).grid(row=1, column=6, sticky="w")
        ttk.Label(cfg, text="Listener:").grid(row=2, column=0, sticky="w", padx=(4, 4), pady=(4, 0))
        ttk.Label(cfg, textvariable=self.listen_var, width=26).grid(row=2, column=1, columnspan=3,
                                                                    sticky="w", pady=(4, 0))
        ttk.Label(cfg, text="(changes are applied automatically)").grid(row=2, column=4, columnspan=4,
                                                                        sticky="w", pady=(4, 0))

        metrics = ttk.LabelFrame(root, text="Receiver Status", padding=6)
        metrics.pack(fill=tk.X, padx=8, pady=4)
        for i, (label, var) in enumerate([
            ("Sync quality", self.sync_var), ("SNR", self.snr_var),
            ("CFO", self.cfo_var), ("EVM", self.evm_var), ("Frames", self.stat_var),
        ]):
            ttk.Label(metrics, text=label + ": ").grid(row=0, column=i * 2, sticky="e")
            ttk.Label(metrics, textvariable=var, width=16).grid(row=0, column=i * 2 + 1, sticky="w")

        body = ttk.Frame(root)
        body.pack(fill=tk.BOTH, expand=True, padx=8, pady=4)
        left = ttk.Frame(body)
        left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        right = ttk.LabelFrame(body, text="Visualization", padding=4)
        right.pack(side=tk.RIGHT, fill=tk.BOTH, expand=True)

        lst = ttk.LabelFrame(left, text="Received Messages (double-click to view)", padding=4)
        lst.pack(fill=tk.BOTH, expand=True)
        cols = ("time", "prio", "subject", "station", "text")
        self.tree = ttk.Treeview(lst, columns=cols, show="headings", height=10)
        for c, name, width in zip(cols, ["Time", "Priority", "Subject", "Station", "Content"], [70, 70, 55, 70, 360]):
            self.tree.heading(c, text=name)
            self.tree.column(c, width=width, anchor=tk.W)
        self.tree.pack(fill=tk.BOTH, expand=True, side=tk.LEFT)
        sb = ttk.Scrollbar(lst, orient=tk.VERTICAL, command=self.tree.yview)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree.config(yscrollcommand=sb.set)
        self.tree.bind("<<TreeviewSelect>>", self._on_select)

        detail = ttk.LabelFrame(left, text="Message Details", padding=4)
        detail.pack(fill=tk.BOTH, expand=True, pady=(6, 0))
        self.detail = scrolledtext.ScrolledText(detail, wrap=tk.WORD, font=("Microsoft YaHei", 10), height=8)
        self.detail.pack(fill=tk.BOTH, expand=True)
        btns = ttk.Frame(left)
        btns.pack(fill=tk.X, pady=6)
        ttk.Button(btns, text="Clear Messages", command=self.clear_messages).pack(side=tk.LEFT, padx=2)
        ttk.Button(btns, text="Export Messages", command=self.export_messages).pack(side=tk.LEFT, padx=2)

        self.fig = Figure(figsize=(6.6, 6.2), dpi=100)
        self.ax_const = self.fig.add_subplot(311)
        self.ax_spec = self.fig.add_subplot(312)
        self.ax_water = self.fig.add_subplot(313)
        self.canvas = FigureCanvasTkAgg(self.fig, master=right)
        self.canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True)

        logframe = ttk.LabelFrame(root, text="Run Log", padding=4)
        logframe.pack(fill=tk.BOTH, side=tk.BOTTOM, padx=8, pady=(0, 8))
        self.logw = scrolledtext.ScrolledText(logframe, height=5, font=("Consolas", 9))
        self.logw.pack(fill=tk.BOTH, expand=True)

    # ------------------------------------------------------------- threads
    def _sync_config(self):
        """Copy Tk variables into plain values; worker threads must not touch Tk.

        While the user is typing (e.g. an empty port field), keep the previous
        valid configuration instead of raising an exception in the UI loop.
        """
        try:
            cfg = dict(ip=self.ip.get(), port=int(self.port.get()), mode=self.mode.get(),
                       bw=int(self.bw.get()), mod=self.mod.get(), rate=float(self.rate.get()),
                       auto=bool(self.auto.get()), threshold=float(self.threshold.get()))
            self.cfg = cfg
        except (tk.TclError, ValueError):
            pass

    def _start_threads(self):
        threading.Thread(target=self._udp_loop, daemon=True).start()
        threading.Thread(target=self._decode_loop, daemon=True).start()

    def _udp_loop(self):
        while self.running:
            ip = self.cfg.get("ip", "0.0.0.0").strip() or "0.0.0.0"
            port = int(self.cfg.get("port", 5000))
            want = (ip, port)
            if self.bound_endpoint != want:
                # Rebind whenever Listen IP or Port changes - otherwise an old
                # binding (typically 0.0.0.0) would keep receiving traffic.
                if self.sock is not None:
                    try:
                        self.sock.close()
                    except OSError:
                        pass
                    self.sock = None
                    self.bound_endpoint = None
                if want == self.last_attempt:
                    time.sleep(0.3)          # invalid config: retry quietly
                    continue
                self.last_attempt = want
                try:
                    ipaddress.ip_address(ip)  # reject invalid IP strings
                    if not 1 <= port <= 65535:
                        raise ValueError("port must be 1-65535")
                    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
                    s.bind(want)
                    s.settimeout(0.4)
                    self.sock = s
                    self.bound_endpoint = want
                    self.q.put(("listen", "{}:{}".format(*want)))
                    self.q.put(("log", "UDP listener started on {}:{}".format(*want)))
                except (ValueError, OSError) as e:
                    self.bound_endpoint = None
                    self.q.put(("listen", "INVALID - listener stopped"))
                    self.q.put(("log", "Cannot listen on {}:{} - {}".format(ip, port, e)))
                    time.sleep(0.5)
                continue
            try:
                packet, _ = self.sock.recvfrom(65535)
                if len(packet) < nc.UDP_HEADER.size:
                    continue
                magic, seq, count, ts = nc.UDP_HEADER.unpack_from(packet)
                if magic != b"NDAT" or count <= 0:
                    continue
                data = np.frombuffer(packet, dtype=np.complex64, offset=nc.UDP_HEADER.size, count=count)
                with self.lock:
                    self.samples = np.concatenate([self.samples, data.astype(np.complex64)])
                    if len(self.samples) > nc.FRAME_SAMPLES * 5:
                        self.samples = self.samples[-nc.FRAME_SAMPLES * 4:]
            except socket.timeout:
                continue
            except OSError as e:
                self.q.put(("log", "UDP error: {}".format(e)))
                self.sock = None
                self.bound_endpoint = None
                time.sleep(0.5)

    def _candidates(self):
        if self.cfg["auto"]:
            return [(m, b) for m in ("A", "B") for b in (1, 3, 5, 10)]
        return [(self.cfg["mode"], self.cfg["bw"])]

    def _receiver(self, mode, bw):
        key = (mode, bw, self.cfg["mod"], self.cfg["rate"])
        if key not in self.receivers:
            p = nc.Profile(mode, bw, self.cfg["mod"], self.cfg["rate"])
            self.receivers[key] = nc.NAVDATReceiver(p)
            if len(self.receivers) > 16:
                self.receivers.clear()
        return self.receivers[key]

    def _decode_loop(self):
        while self.running:
            time.sleep(0.18)
            with self.lock:
                buf = self.samples.copy()
            if len(buf) < nc.FRAME_SAMPLES:
                self._waterfall_update(buf)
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
            rx, metric, off, cfo = best
            self.q.put(("metric", ("sync", metric)))
            if metric < self.cfg["threshold"]:
                self._waterfall_update(buf)
                with self.lock:
                    if len(self.samples) > nc.FRAME_SAMPLES * 3:
                        self.samples = self.samples[-nc.FRAME_SAMPLES * 2:]
                continue
            if off + nc.FRAME_SAMPLES > len(buf):
                continue
            try:
                result = rx.demodulate(buf, off, cfo)
            except Exception as e:
                result = nc.DemodResult(False, reason=str(e))
            self.q.put(("result", result))
            consumed = max(nc.FRAME_SAMPLES, off + nc.FRAME_SAMPLES)
            with self.lock:
                self.samples = self.samples[min(consumed, len(self.samples)):]
            self._waterfall_update(buf)

    def _waterfall_update(self, buf):
        if len(buf) < 4096:
            return
        seg = buf[-8192:]
        win = np.hanning(len(seg))
        psd = np.abs(np.fft.fft(seg * win, n=512)) ** 2
        psd = 10 * np.log10(psd + 1e-12)
        psd = np.fft.fftshift(psd)
        self.last_psd = psd
        self.waterfall = np.roll(self.waterfall, -1, axis=0)
        self.waterfall[-1] = np.interp(np.linspace(0, 511, 256), np.arange(512), psd)

    # ------------------------------------------------------------- results
    def _poll(self):
        self._sync_config()
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "log":
                    stamp = time.strftime("%H:%M:%S")
                    self.logw.insert(tk.END, f"[{stamp}] {payload}\n")
                    self.logw.see(tk.END)
                elif kind == "listen":
                    self.listen_var.set(payload)
                elif kind == "metric":
                    self.sync_var.set("{:.3f}".format(payload[1]))
                elif kind == "result":
                    self._handle_result(payload)
        except queue.Empty:
            pass
        self._draw()
        self.root.after(150, self._poll)

    def _handle_result(self, r: nc.DemodResult):
        self.snr_var.set("{:.1f} dB".format(r.snr_db))
        self.cfo_var.set("{:.1f} Hz".format(r.cfo_hz))
        self.evm_var.set("{:.3f}".format(r.evm))
        if r.cells is not None:
            self.last_cells = r.cells
        if r.ok and r.message is not None:
            self.frames_ok += 1
            station = r.tis.get("station", "--") if r.tis else "--"
            self.tree.insert("", 0, values=(
                time.strftime("%H:%M:%S"), r.message.priority, r.message.subject,
                station, r.message.text.replace("\n", " ")[:100]))
            self.messages.append((time.strftime("%Y-%m-%d %H:%M:%S"), r.message, r.tis, r.profile))
            if len(self.messages) > 500:
                self.messages.pop(0)
                self.tree.delete(self.tree.get_children()[-1])
            self._log("Decoded: {} / {} bytes / SNR {:.1f} dB".format(
                r.profile, len(r.message.text.encode()), r.snr_db))
        else:
            self.frames_bad += 1
            self._log("Frame rejected: {} (SNR {:.1f} dB)".format(r.reason, r.snr_db))
        self.stat_var.set("OK {} / Failed {}".format(self.frames_ok, self.frames_bad))

    def _on_select(self, _event=None):
        sel = self.tree.selection()
        if not sel:
            return
        idx = len(self.tree.get_children()) - 1 - self.tree.index(sel[0])
        if 0 <= idx < len(self.messages):
            ts, msg, tis, profile = self.messages[idx]
            text = ("Time: {}\nMode: {}\nStation info: {}\nPriority: {}   Subject: {}   Number: {}\n"
                    "Broadcast: {}\n\n{}").format(ts, profile, tis, msg.priority,
                                               msg.subject, msg.number, msg.broadcast, msg.text)
            self.detail.delete("1.0", tk.END)
            self.detail.insert("1.0", text)

    def clear_messages(self):
        for item in self.tree.get_children():
            self.tree.delete(item)
        self.messages.clear()
        self.detail.delete("1.0", tk.END)

    def export_messages(self):
        if not self.messages:
            messagebox.showinfo("Info", "No messages yet")
            return
        path = filedialog.asksaveasfilename(defaultextension=".txt", filetypes=[("Text files", "*.txt")])
        if path:
            with open(path, "w", encoding="utf-8") as f:
                for ts, msg, tis, profile in self.messages:
                    f.write("=" * 60 + "\n{}\n{}\n{}\nSubject {} Number {} Priority {}\n{}\n".format(
                        ts, profile, tis, msg.subject, msg.number, msg.priority, msg.text))
            self._log("Messages exported: " + path)

    # ---------------------------------------------------------------- plots
    def _draw(self):
        self.ax_const.clear()
        if self.last_cells is not None:
            c = np.asarray(self.last_cells)[:2000]
            self.ax_const.scatter(c.real, c.imag, s=7, alpha=0.6)
        self.ax_const.axhline(0, color="gray", lw=0.5)
        self.ax_const.axvline(0, color="gray", lw=0.5)
        self.ax_const.set_title("Equalized constellation")
        self.ax_const.set_xlim(-1.6, 1.6)
        self.ax_const.set_ylim(-1.6, 1.6)
        self.ax_const.set_aspect("equal")

        self.ax_spec.clear()
        if self.last_psd is not None:
            f = np.fft.fftshift(np.fft.fftfreq(512, 1 / nc.FS)) / 1000
            self.ax_spec.plot(f, self.last_psd, lw=0.7)
            self.ax_spec.set_xlim(-8, 8)
        self.ax_spec.set_title("Live spectrum (dB)")
        self.ax_spec.set_xlabel("kHz")
        self.ax_spec.grid(alpha=0.3)

        self.ax_water.clear()
        self.ax_water.imshow(self.waterfall, aspect="auto", origin="lower",
                             extent=[-nc.FS / 2000, nc.FS / 2000, 0, self.waterfall.shape[0]],
                             cmap="magma", vmin=-20, vmax=45)
        self.ax_water.set_title("Waterfall")
        self.ax_water.set_xlabel("kHz")
        self.fig.tight_layout()
        self.canvas.draw_idle()

    def _log(self, msg):
        self.q.put(("log", msg))

    def on_close(self):
        self.running = False
        if self.sock:
            self.sock.close()
        self.root.destroy()


def main():
    root = tk.Tk()
    app = RxApp(root)
    root.protocol("WM_DELETE_WINDOW", app.on_close)
    root.mainloop()


if __name__ == "__main__":
    main()
