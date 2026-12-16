"""NAVDAT baseband loopback tests (no hardware required).

Run: python test_basic.py (add --full for all 48 parameter combinations)
Covers bits/CRC/scrambling, QAM, LDPC, packets, modulation/demodulation
loopback and the UDP baseband link.
"""

from __future__ import annotations

import socket
import threading
import time

import numpy as np

import navdat_core as nc


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + ("  " + detail if detail else ""))
    return bool(ok)


def test_helpers():
    ok = True
    data = b"NAVDAT \xe4\xb8\xad\xe6\x96\x87\xe6\xb5\x8b\xe8\xaf\x95"
    bits = nc.bytes_to_bits(data)
    ok &= check("bits/bytes roundtrip", nc.bits_to_bytes(bits) == data)
    ok &= check("crc8 detects error", nc.crc8(bits) != nc.crc8(np.r_[bits[:-1], 1 - bits[-1]]))
    ok &= check("crc16 detects error", nc.crc16(bits) != nc.crc16(np.r_[bits[:-1], 1 - bits[-1]]))
    p = nc.prbs_bits(1000)
    ok &= check("prbs deterministic", np.array_equal(p, nc.prbs_bits(1000)))
    ok &= check("prbs not constant", p.mean() > 0.35 and p.mean() < 0.65)
    return ok


def test_qam():
    ok = True
    rng = np.random.default_rng(7)
    for mod in nc.MOD_BITS:
        bits = rng.integers(0, 2, 900, dtype=np.uint8)
        cells = nc.qam_map(bits, mod)
        hard = (nc.qam_demap(cells, mod, 1.0) < 0).astype(np.uint8)
        ok &= check("QAM roundtrip " + mod, np.array_equal(bits, hard),
                    "mean power {:.3f}".format(np.mean(np.abs(cells) ** 2)))
    return ok


def test_ldpc():
    ok = True
    rng = np.random.default_rng(11)
    for n, rate in [(5120, 0.5), (5120, 0.75), (2450, 0.5), (1200, 0.75), (288, 0.75)]:
        codec = nc.QCLDPC(n, rate)
        bits = rng.integers(0, 2, codec.k, dtype=np.uint8)
        decoded = codec.decode(np.where(codec.encode(bits) > 0, -4.0, 4.0))
        ok &= check("LDPC clean ({},{})".format(n, codec.k), np.array_equal(bits, decoded))
    return ok


def test_packets():
    ok = True
    rng = np.random.default_rng(13)
    for cap_bytes, length in [(320, 40), (320, 700), (96, 50), (27, 23), (18, 16)]:
        cap = cap_bytes * 8
        # first 16 bytes must be a valid NAVDAT message header (depacketize reads it)
        header = nc.bits_to_bytes(nc.Message("x").header_bits(1, 1))
        payload = bytes(rng.integers(0, 256, max(0, length - 16), dtype=np.uint8))
        stream = header + payload
        n, _ = nc.packet_layout(cap, len(stream))
        if len(stream) > n * (cap_bytes // n - 4):
            continue  # capacity genuinely too small; modem truncates upstream
        bits = nc.packetize(stream, cap, n)
        ok &= check("packet roundtrip cap={} len={}".format(cap_bytes, length),
                    nc.depacketize(bits, cap) == stream)
    return ok


def awgn(sig, snr_db, seed=0):
    rng = np.random.default_rng(seed)
    power = np.mean(np.abs(sig) ** 2)
    var = power / (10 ** (snr_db / 10))
    return sig + np.sqrt(var / 2) * (rng.standard_normal(len(sig)) + 1j * rng.standard_normal(len(sig)))


def loopback(profile, text, snr_db=None):
    tx = nc.Message(text, priority="Safety", subject=9, number=7)
    wave = nc.modulate_frame(profile, tx, 0.6)
    if snr_db is not None:
        wave = awgn(wave, snr_db)
    buf = np.concatenate([np.zeros(4000), wave, np.zeros(4000)])
    rx = nc.NAVDATReceiver(profile)
    off, metric, cfo = rx.find_frame(buf)
    res = rx.demodulate(buf, off, cfo)
    cap = profile.payload_bytes
    expected = tx.text.encode("utf-8")[: max(0, cap - 20)].decode("utf-8", errors="replace")
    got = res.message.text if res.message else None
    return res.ok and got == expected, res, off, metric


def test_loopbacks(full=False):
    ok = True
    combos = [(nc.Profile(m, bw, mod, rate), m, bw, mod, rate)
              for m in ("A", "B") for bw in (1, 3, 5, 10)
              for mod in ("4QAM", "16QAM", "64QAM") for rate in (0.5, 0.75)]
    if not full:
        combos = [c for c in combos if (c[2] in (1, 10)) and c[3] in ("4QAM", "16QAM")]
    for p, m, bw, mod, rate in combos:
        good, res, off, metric = loopback(p, "NAVDAT loopback test Hello 123", None)
        ok &= check("loopback {}/{}kHz/{} rate{}".format(m, bw, mod, rate), good,
                    "sync={:.2f} snr={:.1f} {} {}".format(metric, res.snr_db, res.reason,
                                                          "" if good else repr(res.message.text if res.message else None)))
    return ok


def test_noise():
    ok = True
    for mod, rate, snr in [("4QAM", 0.5, 8), ("16QAM", 0.5, 14), ("64QAM", 0.75, 22)]:
        p = nc.Profile("A", 10, mod, rate)
        good, res, _, _ = loopback(p, "AWGN channel test NAVDAT 12345", snr)
        ok &= check("AWGN {} rate{} @{}dB".format(mod, rate, snr), good,
                    "snr_est {:.1f}dB {}".format(res.snr_db, res.reason))
    return ok


def test_udp():
    p = nc.Profile("A", 10, "4QAM", 0.5)
    msg = nc.Message("UDP baseband link test 12345", priority="Urgency", subject=12)
    wave = nc.modulate_frame(p, msg, 0.6)
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
    udp.bind(("127.0.0.1", 0))
    udp.settimeout(0.3)
    port = udp.getsockname()[1]
    received = []
    seq = 0

    def sender():
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        payload = wave.astype(np.complex64).tobytes()
        step = nc.UDP_CHUNK * 8
        for pos in range(0, len(payload), step):
            chunk = payload[pos:pos + step]
            packet = nc.UDP_HEADER.pack(b"NDAT", seq, len(chunk) // 8, time.time_ns()) + chunk
            s.sendto(packet, ("127.0.0.1", port))
            time.sleep(step / 8 / nc.FS)
        s.close()

    threading.Thread(target=sender, daemon=True).start()
    deadline = time.time() + 4
    while time.time() < deadline and len(received) < len(wave):
        try:
            packet, _ = udp.recvfrom(65535)
        except socket.timeout:
            continue
        magic, _, count, _ = nc.UDP_HEADER.unpack_from(packet)
        if magic == b"NDAT":
            received.extend(np.frombuffer(packet, dtype=np.complex64,
                                          offset=nc.UDP_HEADER.size, count=count))
    udp.close()
    buf = np.array(received, dtype=np.complex64)
    rx = nc.NAVDATReceiver(p)
    off, metric, cfo = rx.find_frame(buf)
    res = rx.demodulate(buf, off, cfo)
    return check("UDP baseband link", res.ok and res.message.text == msg.text,
                 "samples={} sync={:.2f} {}".format(len(buf), metric, res.reason))


def main():
    import sys
    full = "--full" in sys.argv
    ok = True
    ok &= test_helpers()
    ok &= test_qam()
    ok &= test_ldpc()
    ok &= test_packets()
    ok &= test_loopbacks(full)
    ok &= test_noise()
    ok &= test_udp()
    print("\nOverall:", "ALL PASSED" if ok else "FAILURES PRESENT")
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()
