"""NAVDAT baseband transmitter (modulator) - Tkinter + Matplotlib GUI.

Outputs complex baseband IQ samples (complex64, 48 kHz) over UDP to the receiver
software or an external SDR. RF up-conversion is left to external hardware.
"""

from __future__ import annotations

import os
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


class TxApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("NAVDAT Transmitter / Baseband Modulator")
        self.root.geometry("1180x800")
        self.q = queue.Queue()
        self.running = False
        self.stop_event = threading.Event()
        self.worker = None
        self.seq = 0
        self.frame_no = 0
        self.last_frame = None
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.cfg = {}

        self.mode = tk.StringVar(value="A")
        self.bw = tk.IntVar(value=10)
        self.mod = tk.StringVar(value="4QAM")
        self.rate = tk.StringVar(value="0.5")
        self.gain = tk.DoubleVar(value=0.6)
        self.ip = tk.StringVar(value="127.0.0.1")
        self.port = tk.IntVar(value=5000)
        self.priority = tk.StringVar(value="Routine")
        self.subject = tk.IntVar(value=1)
        self.number = tk.IntVar(value=1)
        self.broadcast = tk.StringVar(value="General")
        self.station = tk.StringVar(value="ID")
        self.area = tk.IntVar(value=3)
        self.station_no = tk.IntVar(value=85)
        self.repeat = tk.BooleanVar(value=False)
        self.interval = tk.DoubleVar(value=0.4)
        self.log = scrolledtext.ScrolledText

        self._build_ui()
        self._sync_config()
        self.root.after(120, self._poll)
        self._log("Ready. UDP target {}:{}, sample rate {} Hz".format(
            self.ip.get(), self.port.get(), nc.FS))

    # ------------------------------------------------------------------ UI
    def _build_ui(self):
        root = self.root
        top = ttk.Frame(root, padding=8)
        top.pack(fill=tk.BOTH, expand=True)

        left = ttk.LabelFrame(top, text="Message / Attributes", padding=8)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        right = ttk.LabelFrame(top, text="Modulation / Baseband Output", padding=8)
        right.grid(row=0, column=1, sticky="nsew")

        ttk.Label(left, text="Message text (UTF-8)").pack(anchor="w")
        self.text = scrolledtext.ScrolledText(left, height=12, width=48, wrap=tk.WORD, font=("Microsoft YaHei", 10))
        self.text.pack(fill=tk.BOTH, expand=True)
        self.text.insert("1.0", "NAVDAT baseband loopback test: this message was sent by the transmitter.\nHello from the NAVDAT modulator!")

        meta = ttk.Frame(left)
        meta.pack(fill=tk.X, pady=8)
        rows = [
            ("Priority", ttk.Combobox(meta, values=list(nc.PRIORITY), textvariable=self.priority, width=12)),
            ("Broadcast mode", ttk.Combobox(meta, values=list(nc.BROADCAST), textvariable=self.broadcast, width=15)),
            ("Subject 1-63", ttk.Spinbox(meta, from_=1, to=63, textvariable=self.subject, width=6)),
            ("Number 1-999", ttk.Spinbox(meta, from_=1, to=999, textvariable=self.number, width=7)),
        ]
        for i, (label, widget) in enumerate(rows):
            ttk.Label(meta, text=label).grid(row=i // 2, column=(i % 2) * 2, sticky="w", pady=2)
            widget.grid(row=i // 2, column=(i % 2) * 2 + 1, sticky="w", pady=2, padx=(4, 12))

        ident = ttk.Frame(left)
        ident.pack(fill=tk.X)
        for i, (label, widget) in enumerate([
            ("Station ID", ttk.Entry(ident, textvariable=self.station, width=6)),
            ("NAV area", ttk.Spinbox(ident, from_=0, to=31, textvariable=self.area, width=5)),
            ("Station no.", ttk.Spinbox(ident, from_=0, to=2047, textvariable=self.station_no, width=6)),
        ]):
            ttk.Label(ident, text=label).grid(row=0, column=i * 2, sticky="w")
            widget.grid(row=0, column=i * 2 + 1, sticky="w", padx=(4, 10))

        btns = ttk.Frame(left)
        btns.pack(fill=tk.X, pady=10)
        ttk.Button(btns, text="Send One Frame", command=self.send_once).pack(side=tk.LEFT, padx=2)
        self.start_btn = ttk.Button(btns, text="Start Continuous TX", command=self.toggle_continuous)
        self.start_btn.pack(side=tk.LEFT, padx=2)
        ttk.Button(btns, text="Load Text", command=self.load_text).pack(side=tk.LEFT, padx=2)
        ttk.Button(btns, text="Save Frame IQ", command=self.save_iq).pack(side=tk.LEFT, padx=2)
        ttk.Checkbutton(left, text="Continuous broadcast (400 ms per frame)", variable=self.repeat).pack(anchor="w")

        def combo(parent, label, var, values, row, col=0):
            ttk.Label(parent, text=label).grid(row=row, column=col, sticky="w", pady=4)
            w = ttk.Combobox(parent, values=values, textvariable=var, width=12, state="readonly")
            w.grid(row=row, column=col + 1, sticky="w", padx=(6, 16), pady=4)
            return w

        combo(right, "Propagation mode", self.mode, ["A", "B"], 0)
        combo(right, "Bandwidth (kHz)", self.bw, [1, 3, 5, 10], 1)
        combo(right, "DS modulation", self.mod, ["4QAM", "16QAM", "64QAM"], 2)
        combo(right, "LDPC rate", self.rate, ["0.5", "0.75"], 3)
        ttk.Label(right, text="TX level").grid(row=4, column=0, sticky="w", pady=4)
        ttk.Scale(right, from_=0.05, to=1.0, variable=self.gain, orient=tk.HORIZONTAL, length=150).grid(
            row=4, column=1, sticky="w", padx=6)
        ttk.Label(right, text="Target IP").grid(row=5, column=0, sticky="w", pady=4)
        ttk.Entry(right, textvariable=self.ip, width=16).grid(row=5, column=1, sticky="w", padx=6)
        ttk.Label(right, text="Target port").grid(row=6, column=0, sticky="w", pady=4)
        ttk.Entry(right, textvariable=self.port, width=8).grid(row=6, column=1, sticky="w", padx=6)
        ttk.Label(right, text="Send interval (s)").grid(row=7, column=0, sticky="w", pady=4)
        ttk.Entry(right, textvariable=self.interval, width=8).grid(row=7, column=1, sticky="w", padx=6)

        info = ttk.LabelFrame(right, text="Current Configuration", padding=6)
        info.grid(row=8, column=0, columnspan=2, sticky="ew", pady=8)
        self.info_var = tk.StringVar(value="")
        ttk.Label(info, textvariable=self.info_var, wraplength=330, justify=tk.LEFT).pack(anchor="w")
        for var in (self.mode, self.bw, self.mod, self.rate):
            var.trace_add("write", lambda *_: self._refresh_info())
        self._refresh_info()

        self.fig = Figure(figsize=(6.5, 3.7), dpi=100)
        gs = self.fig.add_gridspec(2, 2, width_ratios=[1.9, 1.0])
        self.ax_wave = self.fig.add_subplot(gs[0, 0])
        self.ax_spec = self.fig.add_subplot(gs[1, 0])
        self.ax_const = self.fig.add_subplot(gs[:, 1])
        self.canvas = FigureCanvasTkAgg(self.fig, master=right)
        self.canvas.get_tk_widget().grid(row=9, column=0, columnspan=2, sticky="nsew", pady=4)
        right.rowconfigure(9, weight=1)
        top.rowconfigure(0, weight=1)
        top.columnconfigure(0, weight=0)
        top.columnconfigure(1, weight=1)

        logframe = ttk.LabelFrame(root, text="Run Log", padding=4)
        logframe.pack(fill=tk.BOTH, side=tk.BOTTOM, padx=8, pady=(0, 8))
        self.logw = scrolledtext.ScrolledText(logframe, height=6, font=("Consolas", 9))
        self.logw.pack(fill=tk.BOTH, expand=True)

    def _sync_config(self):
        """Cache Tk variables for worker threads."""
        self.cfg = dict(mode=self.mode.get(), bw=int(self.bw.get()), mod=self.mod.get(),
                        rate=float(self.rate.get()), gain=float(self.gain.get()),
                        ip=self.ip.get(), port=int(self.port.get()),
                        priority=self.priority.get(), subject=int(self.subject.get()),
                        number=int(self.number.get()), broadcast=self.broadcast.get(),
                        station=self.station.get(), area=int(self.area.get()),
                        station_no=int(self.station_no.get()),
                        text=self.text.get("1.0", tk.END).rstrip("\n"),
                        interval=float(self.interval.get()))

    def _refresh_info(self):
        self._sync_config()
        try:
            p = self.profile()
            info = ("{} mode / {} kHz / {} / rate {}\n{} OFDM symbols per frame, capacity {} bytes\n"
                    "FFT {} points, guard {} samples, sample rate {} Hz").format(
                p.mode, p.bw_khz, p.modulation, p.rate, nc.NSYM, p.payload_bytes,
                p.nfft, p.cp, nc.FS)
        except Exception as e:
            info = str(e)
        self.info_var.set(info)

    def profile(self) -> nc.Profile:
        return nc.Profile(self.cfg["mode"], self.cfg["bw"], self.cfg["mod"], self.cfg["rate"])

    # -------------------------------------------------------------- actions
    def _message(self) -> nc.Message:
        return nc.Message(
            text=self.cfg["text"],
            priority=self.cfg["priority"],
            subject=self.cfg["subject"],
            number=self.cfg["number"],
            broadcast=self.cfg["broadcast"],
            station=self.cfg["station"],
        )

    def _make_frame(self):
        p = self.profile()
        frame = nc.modulate_frame(p, self._message(), self.cfg["gain"],
                                  self.cfg["station"], self.cfg["area"], self.cfg["station_no"])
        self.last_frame = frame
        self.root.after(0, self._plot, frame, p)
        return frame

    def send_once(self):
        self._sync_config()
        try:
            frame = self._make_frame()
            self._send(frame)
            self.frame_no += 1
            self._log("Sent frame {} ({} samples / {} bytes)".format(
                self.frame_no, len(frame), self.profile().payload_bytes))
        except Exception as e:
            messagebox.showerror("Send failed", str(e))

    def toggle_continuous(self):
        self._sync_config()
        if self.running:
            self.stop_event.set()
            self.running = False
            self.start_btn.config(text="Start Continuous TX")
            self._log("Continuous TX stopped")
        else:
            self.stop_event.clear()
            self.running = True
            self.start_btn.config(text="Stop Continuous TX")
            self.worker = threading.Thread(target=self._run_continuous, daemon=True)
            self.worker.start()
            self._log("Continuous TX started")

    def _run_continuous(self):
        while not self.stop_event.is_set():
            try:
                frame = self._make_frame()
                self._send(frame)
                self.frame_no += 1
                self.q.put(("log", "Sent frame {}".format(self.frame_no)))
            except Exception as e:
                self.q.put(("log", "TX error: {}".format(e)))
                break
            self.stop_event.wait(max(0.05, self.cfg["interval"]))

    def _send(self, frame: np.ndarray):
        payload = np.asarray(frame, dtype=np.complex64).tobytes()
        step = nc.UDP_CHUNK * 8
        target = (self.cfg["ip"], self.cfg["port"])
        for pos in range(0, len(payload), step):
            chunk = payload[pos:pos + step]
            packet = nc.UDP_HEADER.pack(b"NDAT", self.seq, len(chunk) // 8, time.time_ns()) + chunk
            self.sock.sendto(packet, target)
            self.seq = (self.seq + 1) & 0xFFFFFFFF
            if pos + step < len(payload):
                time.sleep(step / 8 / nc.FS)  # pace at the real baseband sample rate

    def load_text(self):
        path = filedialog.askopenfilename(filetypes=[("Text files", "*.txt;*.md"), ("All files", "*.*")])
        if path:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                self.text.delete("1.0", tk.END)
                self.text.insert("1.0", f.read())

    def save_iq(self):
        if self.last_frame is None:
            messagebox.showinfo("Info", "Send a frame first to generate baseband data")
            return
        path = filedialog.asksaveasfilename(defaultextension=".npy", filetypes=[("NumPy array", "*.npy")])
        if path:
            np.save(path, self.last_frame.astype(np.complex64))
            self._log("Baseband IQ saved: " + path)

    # ----------------------------------------------------------- plotting
    def _plot(self, frame, p):
        # The first OFDM symbol is the fixed sync head, so plotting the start of
        # the frame shows no change when modulation/text changes. Show a data
        # symbol instead, plus the actual DS constellation.
        sym_len = p.nfft + p.cp
        start = 5 * sym_len
        seg = frame[start:start + sym_len]
        t = np.arange(len(seg)) / float(nc.FS) * 1000
        self.ax_wave.clear()
        self.ax_wave.plot(t, seg.real, lw=0.7, label="I")
        self.ax_wave.plot(t, seg.imag, lw=0.7, alpha=0.6, label="Q")
        self.ax_wave.set_title("Baseband waveform - data symbol 5 (I/Q)", fontsize=9)
        self.ax_wave.set_xlabel("ms")
        self.ax_wave.legend(loc="upper right", fontsize=8)
        self.ax_wave.grid(alpha=0.3)

        self.ax_spec.clear()
        spec = np.fft.fftshift(np.fft.fft(frame))
        freqs = np.fft.fftshift(np.fft.fftfreq(len(frame), 1 / nc.FS)) / 1000
        band = np.abs(freqs) <= max(6, p.bw_khz * 0.7)
        self.ax_spec.plot(freqs[band], 20 * np.log10(np.abs(spec[band]) + 1e-6), lw=0.8)
        self.ax_spec.set_title("Baseband spectrum (whole frame)", fontsize=9)
        self.ax_spec.set_xlabel("kHz")
        self.ax_spec.set_ylabel("dB")
        self.ax_spec.grid(alpha=0.3)

        self.ax_const.clear()
        cells = []
        pilot_mag = []
        for s in range(1, nc.NSYM):
            offset = s * sym_len + p.cp
            spectrum = np.fft.fft(frame[offset:offset + p.nfft]) / p.nfft
            for k in p.pilot_carriers(s):
                pilot_mag.append(abs(spectrum[int(k) % p.nfft]))
            for k in p.data_carriers(s):
                cells.append(spectrum[int(k) % p.nfft])
        if cells:
            c = np.asarray(cells)
            # The transmitted frame is scaled to the TX level (RMS = tx gain);
            # restore the unit-average-power constellation using the pilots,
            # whose transmitted magnitude is known (sqrt(2)).
            scale = (float(np.mean(pilot_mag)) / np.sqrt(2.0)
                     if pilot_mag else float(np.sqrt(np.mean(np.abs(c) ** 2))))
            if scale > 1e-12:
                c = c / scale
            self.ax_const.scatter(c.real, c.imag, s=6, alpha=0.65)
        self.ax_const.axhline(0, color="gray", lw=0.5)
        self.ax_const.axvline(0, color="gray", lw=0.5)
        self.ax_const.set_title("DS constellation ({})".format(p.modulation), fontsize=9)
        self.ax_const.set_xlim(-1.4, 1.4)
        self.ax_const.set_ylim(-1.4, 1.4)
        self.ax_const.set_aspect("equal")
        self.ax_const.tick_params(labelsize=8)
        self.ax_const.grid(alpha=0.3)
        self.fig.tight_layout()
        self.canvas.draw()

    # ---------------------------------------------------------------- misc
    def _log(self, msg: str):
        self.q.put(("log", msg))

    def _poll(self):
        self._sync_config()
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "log":
                    stamp = time.strftime("%H:%M:%S")
                    self.logw.insert(tk.END, f"[{stamp}] {payload}\n")
                    self.logw.see(tk.END)
        except queue.Empty:
            pass
        self.root.after(120, self._poll)

    def on_close(self):
        self.stop_event.set()
        self.sock.close()
        self.root.destroy()


def main():
    root = tk.Tk()
    app = TxApp(root)
    root.protocol("WM_DELETE_WINDOW", app.on_close)
    root.mainloop()


if __name__ == "__main__":
    main()
