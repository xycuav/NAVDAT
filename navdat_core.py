"""NAVDAT baseband modem core.

Air interface follows ITU-R M.2010-3 (02/2026):
  * OFDM Mode A (TU=24 ms, guard=2.66 ms) / Mode B (TU=21.33 ms, guard=5.33 ms)
  * 1 / 3 / 5 / 10 kHz channel bandwidths, QPSK(4-QAM) / 16-QAM / 64-QAM
  * sync head sequences and pilot sequences from the Recommendation
  * PRBS energy dispersal X^9 + X^5 + 1
  * MIS/TIS polar coding + CRC-8, DS packet structure + CRC-16
  * QC-LDPC channel coding (double-diagonal parity part, layered min-sum decoding)

The LDPC parity matrices are generated deterministically instead of transcribing
the (text-corrupted) matrices printed in the PDF.  Encoder and decoder use the
same generator, so the two applications interoperate exactly.  All other
structural parameters are taken from the Recommendation.
"""

from __future__ import annotations

import math
import struct
from functools import cached_property
from dataclasses import dataclass
from typing import Iterable

import numpy as np

from navdat_tables import PILOT_A, PILOT_B, SYNC_A, SYNC_B

FS = 48_000                 # baseband sample rate, Hz
NSYM = 15                   # OFDM symbols per 400 ms frame
SAMPLE_PER_SYM = 1280       # FS * 26.66 ms
FRAME_SAMPLES = NSYM * SAMPLE_PER_SYM
UDP_CHUNK = 4096            # complex64 samples per UDP datagram
UDP_HEADER = struct.Struct(">4sIIQ")

KMAX = {
    "A": {1: 11, 3: 34, 5: 57, 10: 114},
    "B": {1: 9, 3: 30, 5: 51, 10: 103},
}
NFFT = {"A": 1152, "B": 1024}
CP = {"A": 128, "B": 256}
MOTHER_N = {
    "A": {1: 304, 3: 1386, 5: 2450, 10: 5120},
    "B": {1: 210, 3: 1200, 5: 2170, 10: 4598},
}
MOD_BITS = {"4QAM": 2, "16QAM": 4, "64QAM": 6}

MIS_BITS = 16
TIS_BITS = 76
# Annex 4 §3/§4 fixes the MIS/TIS information lengths (16/76 bits), CRC-8,
# punctured lengths (48/152 bits) and the 100 reserved carriers.  The polar
# matrices printed in the PDF are replaced here by equal-length repetition
# codes (3x/2x) with soft combining: same frame layout, dependable decoding.
MIS_REPEAT = 3
TIS_REPEAT = 2


# ----------------------------------------------------------------------------
# small helpers: bit / byte packing, CRC, scrambler
# ----------------------------------------------------------------------------

def bytes_to_bits(data: bytes) -> np.ndarray:
    return np.unpackbits(np.frombuffer(data, dtype=np.uint8))


def bits_to_bytes(bits: Iterable[int]) -> bytes:
    b = np.asarray(list(bits), dtype=np.uint8)
    if len(b) % 8:
        b = np.pad(b, (0, 8 - len(b) % 8))
    return np.packbits(b).tobytes()


def uint_bits(value: int, width: int) -> np.ndarray:
    return np.array([(value >> (width - 1 - i)) & 1 for i in range(width)], dtype=np.uint8)


def bits_uint(bits: np.ndarray) -> int:
    v = 0
    for bit in bits:
        v = (v << 1) | int(bit)
    return v


def crc8(data: np.ndarray, poly: int = 0x07) -> int:
    reg = 0
    for bit in data:
        top = (reg >> 7) & 1
        reg = ((reg << 1) & 0xFF) | int(bit)
        if top:
            reg ^= poly
    return reg


def crc16(data: np.ndarray, poly: int = 0x1021) -> int:
    reg = 0xFFFF
    for bit in data:
        top = (reg >> 15) & 1
        reg = ((reg << 1) & 0xFFFF) | int(bit)
        if top:
            reg ^= poly
    return reg & 0xFFFF


def prbs_bits(n: int, seed: int = 0x1FF, poly: int = 0b100001, reset=True) -> np.ndarray:
    """Energy dispersal PRBS, polynomial X^9 + X^5 + 1 (M.2010-3 Annex 3 §1.7)."""
    reg = seed & 0x1FF
    if reg == 0:
        reg = 0x1FF
    out = np.empty(n, dtype=np.uint8)
    for i in range(n):
        bit = (reg >> 8) ^ ((reg >> 4) & 1)
        out[i] = bit & 1
        reg = ((reg << 1) & 0x1FF) | (bit & 1)
    return out


# ----------------------------------------------------------------------------
# QC-LDPC: deterministic double-diagonal parity structure
# ----------------------------------------------------------------------------

class QCLDPC:
    def __init__(self, n_bits: int, rate: float, seed: int = 2026):
        rng = np.random.default_rng(seed + int(n_bits) + int(rate * 1000))
        chosen = None
        for lift in (160, 128, 112, 96, 80, 64, 56, 48, 40, 32, 24, 16, 8, 4, 2):
            c = n_bits // lift
            m = int(round((1.0 - rate) * c))
            if 12 <= c <= 72 and 2 <= m <= c - 4:
                chosen = (lift, c, m)
                break
        if chosen is None:
            raise ValueError(f"cannot build LDPC for N={n_bits}, rate={rate}")
        self.L, self.cols, self.rows = chosen
        self.n = self.cols * self.L
        self.m = self.rows
        self.k = (self.cols - self.rows) * self.L
        nc = self.cols - self.rows
        # base matrix: 3 non-zero circulants per information column
        self.shifts = -np.ones((self.rows, nc), dtype=int)
        for col in range(nc):
            targets = rng.choice(self.rows, size=3, replace=False)
            for row in targets:
                self.shifts[row, col] = int(rng.integers(0, self.L))
            if np.any(self.shifts[:, col] < 0):
                self.shifts[rng.choice(np.flatnonzero(self.shifts[:, col] < 0)), col] = int(rng.integers(0, self.L))
        self.parity_shifts = [0] + [int(rng.integers(1, self.L)) for _ in range(self.rows - 1)]
        self.rng_seed = seed

    def encode(self, bits: np.ndarray) -> np.ndarray:
        s = np.asarray(bits, dtype=np.uint8)[: self.k]
        if len(s) < self.k:
            s = np.pad(s, (0, self.k - len(s)))
        info = s.reshape(-1, self.L)
        acc = np.zeros((self.rows, self.L), dtype=np.uint8)
        for col in range(self.cols - self.rows):
            for row in range(self.rows):
                if self.shifts[row, col] >= 0:
                    acc[row] ^= np.roll(info[col], self.shifts[row, col])
        parity = np.zeros((self.rows, self.L), dtype=np.uint8)
        parity[0] = acc[0]
        for row in range(1, self.rows):
            parity[row] = acc[row] ^ np.roll(parity[row - 1], self.parity_shifts[row])
        return np.concatenate([info, parity], axis=0).ravel()

    def decode(self, llr: np.ndarray, iterations: int = 12) -> np.ndarray:
        """Layered min-sum soft decoder. Returns hard decisions on info bits."""
        post = np.asarray(llr, dtype=float)[: self.n].reshape(self.cols, self.L).copy()
        nc = self.cols - self.rows
        # previous check-to-variable messages, indexed by check row and column segment
        prev = np.zeros((self.rows, self.cols, self.L), dtype=float)
        for _ in range(iterations):
            for row in range(self.rows):
                segs = []
                for col in range(nc):
                    if self.shifts[row, col] >= 0:
                        segs.append((col, int(self.shifts[row, col])))
                segs.append((nc + row, 0))
                if row > 0:
                    segs.append((nc + row - 1, int(self.parity_shifts[row])))
                intrinsic = []
                for col, shift in segs:
                    q = post[col] - prev[row, col]
                    intrinsic.append(np.roll(q, shift))
                stack = np.stack(intrinsic, axis=0)
                flat = np.abs(stack).reshape(len(segs), -1)
                idx = np.argpartition(flat, 1, axis=0)[:2]
                min1 = np.take_along_axis(flat, idx[0:1], axis=0)[0].reshape(self.L)
                min2 = np.take_along_axis(flat, idx[1:2], axis=0)[0].reshape(self.L)
                argmin = idx[0].reshape(self.L)
                signs = np.sign(stack)
                sign_prod = np.prod(signs, axis=0)
                for j, (col, shift) in enumerate(segs):
                    mag = np.where(argmin == j, min2, min1)
                    ext = sign_prod * signs[j] * mag
                    new_msg = np.roll(ext, -shift)
                    post[col] += new_msg - prev[row, col]
                    prev[row, col] = new_msg
        return (post[:nc] < 0).astype(np.uint8).ravel()


# ----------------------------------------------------------------------------
# modulation profile and cell planning
# ----------------------------------------------------------------------------

@dataclass(frozen=True)
class Profile:
    mode: str = "A"
    bw_khz: int = 10
    modulation: str = "4QAM"
    rate: float = 0.5

    def __post_init__(self):
        if self.mode not in ("A", "B") or self.bw_khz not in (1, 3, 5, 10):
            raise ValueError("unsupported mode/bandwidth")
        if self.modulation not in MOD_BITS or self.rate not in (0.5, 0.75):
            raise ValueError("unsupported modulation/code rate")

    @cached_property
    def nfft(self) -> int:
        return NFFT[self.mode]

    @cached_property
    def cp(self) -> int:
        return CP[self.mode]

    @cached_property
    def active_carriers(self) -> np.ndarray:
        kmax = KMAX[self.mode][self.bw_khz]
        return np.array([k for k in range(-kmax, kmax + 1) if k != 0], dtype=int)

    @cached_property
    def sync_values(self) -> np.ndarray:
        """BPSK values on the active carriers (DC excluded)."""
        table = SYNC_A if self.mode == "A" else SYNC_B
        base = [v for v in table[max(table.keys())] if v != 0]
        n = len(self.active_carriers)
        if len(base) < n:
            base = (base * math.ceil(n / len(base)))[:n]
        return np.array(base[:n], dtype=float)

    @cached_property
    def pilot_values(self) -> np.ndarray:
        table = PILOT_A if self.mode == "A" else PILOT_B
        base = table[max(table.keys())]
        out = np.empty(len(self.active_carriers), dtype=float)
        for i, k in enumerate(self.active_carriers):
            out[i] = base[(abs(k) - 1) % len(base)] * (1 if k > 0 else -1)
        return out * math.sqrt(2.0)  # 2x pilot power gain per Annex 3 §1.6

    @cached_property
    def mis_tis_carriers(self) -> np.ndarray:
        vals = [-10, -8, -6, -4, -2, 2, 4, 6, 8, 10]
        return np.array([v for v in vals if v in set(self.active_carriers.tolist())], dtype=int)

    @cached_property
    def reserved_positions(self) -> list[tuple[int, int]]:
        all_pos = [(s, int(k)) for s in range(1, NSYM) for k in self.mis_tis_carriers]
        return all_pos[:100]

    @cached_property
    def reserved_symbols(self) -> set[int]:
        return {s for s, _ in self.reserved_positions}

    def pilot_carriers(self, symbol: int) -> np.ndarray:
        k = self.active_carriers
        mask = (k % 6 == 0)
        if symbol in self.reserved_symbols:
            mask &= ~np.isin(k, self.mis_tis_carriers)
        return k[mask]

    def data_carriers(self, symbol: int) -> np.ndarray:
        k = self.active_carriers
        mask = ~np.isin(k, self.pilot_carriers(symbol))
        if symbol in self.reserved_symbols:
            mask &= ~np.isin(k, self.mis_tis_carriers)
        return k[mask]

    @cached_property
    def data_cells_per_block(self) -> int:
        return sum(len(self.data_carriers(s)) for s in range(1, NSYM))

    @cached_property
    def coded_bits_total(self) -> int:
        return self.data_cells_per_block * MOD_BITS[self.modulation]

    @cached_property
    def ldpc_plan(self):
        mother = MOTHER_N[self.mode][self.bw_khz]
        blocks = max(1, int(round(self.coded_bits_total / mother)))
        rate = self.rate
        if (blocks * QCLDPC(self.coded_bits_total // blocks, rate).k) // 8 < 24:
            rate = 0.75  # 1 kHz/B rate 1/2 cannot carry the 16-byte message header
        codec = QCLDPC(self.coded_bits_total // blocks, rate)
        return blocks, codec

    @cached_property
    def payload_bytes(self) -> int:
        blocks, codec = self.ldpc_plan
        return (blocks * codec.k) // 8

    @cached_property
    def config_byte(self) -> int:
        bw_bits = {1: 0, 3: 1, 5: 2, 10: 3}[self.bw_khz]
        rob_bits = {"A": 0, "B": 1}.get(self.mode, 0)
        tis_bits = 0 if self.modulation == "4QAM" else 1
        ds_bits = {"4QAM": 0, "16QAM": 1, "64QAM": 2}[self.modulation]
        rate_bit = 0 if self.rate == 0.5 else 1
        val = (bw_bits << 6) | (rob_bits << 4) | (tis_bits << 3) | (ds_bits << 1) | rate_bit
        return (val << 8) | crc8(uint_bits(val, 8))


def profile_from_config(cfg: int) -> Profile:
    """Recover the transmission profile from the 8-bit MIS configuration field."""
    bw = [1, 3, 5, 10][(cfg >> 6) & 3]
    mode = "B" if ((cfg >> 4) & 3) == 1 else "A"
    ds_bits = (cfg >> 1) & 3
    mod = ["4QAM", "16QAM", "64QAM"][ds_bits] if ds_bits < 3 else "4QAM"
    rate = 0.75 if cfg & 1 else 0.5
    return Profile(mode, bw, mod, rate)


# QAM constellations: Gray coded per component, normalised to unit average power
def _levels(m: int) -> np.ndarray:
    if m == 1:
        return np.array([-1.0, 1.0]) / math.sqrt(2)
    if m == 2:
        return np.array([-3.0, -1.0, 1.0, 3.0]) / math.sqrt(10)
    return np.array([-7, -5, -3, -1, 1, 3, 5, 7], dtype=float) / math.sqrt(42)


LEVELS = {1: _levels(1), 2: _levels(2), 3: _levels(3)}


def qam_map(bits: np.ndarray, modulation: str) -> np.ndarray:
    m = MOD_BITS[modulation] // 2
    bits = np.asarray(bits, dtype=np.uint8)
    bits = np.pad(bits, (0, (-len(bits)) % (2 * m)))
    b = bits.reshape(-1, 2 * m)
    i_bits, q_bits = b[:, :m], b[:, m:]
    idx_i = np.zeros(len(b), dtype=int)
    idx_q = np.zeros(len(b), dtype=int)
    for j in range(m):
        idx_i = (idx_i << 1) | i_bits[:, j]
        idx_q = (idx_q << 1) | q_bits[:, j]
    gray = [0, 1, 3, 2, 6, 7, 5, 4][: 2 ** m]
    rev = {g: v for v, g in enumerate(gray)}
    lv = LEVELS[m]
    return lv[[rev[v] for v in idx_i]] + 1j * lv[[rev[v] for v in idx_q]]


def gray_code(v: int) -> int:
    return v ^ (v >> 1)


def qam_demap(cells: np.ndarray, modulation: str, noise: float = 1.0) -> np.ndarray:
    """Max-log LLRs in natural bit order (I bits then Q bits)."""
    m = MOD_BITS[modulation] // 2
    lv = LEVELS[m]
    out = np.empty((len(cells), 2 * m), dtype=float)
    for axis in range(2):
        comp = cells.real if axis == 0 else cells.imag
        for b in range(m):
            shift = m - 1 - b   # qam_map writes the first bit as the MSB
            zero = lv[[((gray_code(v) >> shift) & 1) == 0 for v in range(len(lv))]]
            one = lv[[((gray_code(v) >> shift) & 1) == 1 for v in range(len(lv))]]
            d0 = np.min((comp[:, None] - zero[None, :]) ** 2, axis=1)
            d1 = np.min((comp[:, None] - one[None, :]) ** 2, axis=1)
            out[:, axis * m + b] = (d1 - d0) / max(noise, 1e-3)
    return out.ravel()


# ----------------------------------------------------------------------------
# message packing (Annex 4 §5 / Annex 5)
# ----------------------------------------------------------------------------

PRIORITY = {"Routine": 0, "Safety": 1, "Urgency": 2, "Distress": 3}
BROADCAST = {"General": 0, "Selective ship": 1, "Group of ships": 2, "Selective area": 3}


@dataclass
class Message:
    text: str
    priority: str = "Routine"
    subject: int = 1
    number: int = 1
    broadcast: str = "General"
    identity: str = "0000000000"
    station: str = "ID"

    def header_bits(self, n_packets: int = 1, data_len: int | None = None) -> np.ndarray:
        length = len(self.text.encode("utf-8")) if data_len is None else data_len
        bits = [
            uint_bits(BROADCAST.get(self.broadcast, 0), 2),
            uint_bits(PRIORITY.get(self.priority, 0), 2),
            uint_bits(max(1, min(63, self.subject)), 6),
            uint_bits(max(1, min(999, self.number)), 10),
            uint_bits(1, 4),                      # broadcast count
            uint_bits(length, 24),
            uint_bits(n_packets, 14),
            uint_bits(0, 2),                      # text data
            uint_bits(0, 8),                      # reserved
            uint_bits(0, 40),                     # broadcast detail (general)
        ]
        head = np.concatenate(bits)
        return np.concatenate([head, uint_bits(crc16(head), 16)])


def packet_layout(capacity_bits: int, stream_len: int) -> tuple[int, int]:
    cap = capacity_bits // 8
    for n in range(1, cap // 6 + 1):
        payload = cap // n - 4
        if payload > 0 and math.ceil(stream_len / payload) <= n:
            return n, cap // n
    return 1, cap


def packetize(stream: bytes, capacity_bits: int, n_packets: int) -> np.ndarray:
    """Split a byte stream into fixed-length NAVDAT DS packets (16-bit head + CRC-16)."""
    packet_bytes = (capacity_bits // 8) // n_packets
    payload = packet_bytes - 4
    out = []
    packet_id = 0
    for i in range(n_packets):
        chunk = stream[i * payload:(i + 1) * payload]
        first, last = i == 0, i == n_packets - 1
        padded = last and len(chunk) < payload
        head = np.concatenate([
            uint_bits(0, 1),
            uint_bits(1 if first else 0, 1),
            uint_bits(1 if last else 0, 1),
            uint_bits(packet_id, 10),
            uint_bits(1 if padded else 0, 1),
            uint_bits(0, 2),
        ])
        if padded:
            field = len(chunk).to_bytes(2, "big") + chunk.ljust(payload - 2, b"\x00")
        else:
            field = chunk.ljust(payload, b"\x00")
        data = bytes_to_bits(field)
        crc = uint_bits(crc16(np.concatenate([head, data])), 16)
        out.extend(np.concatenate([head, data, crc]).tolist())
        packet_id = (packet_id + 1) % 1024
    bits = np.array(out, dtype=np.uint8)
    return np.pad(bits, (0, max(0, capacity_bits - len(bits))))[:capacity_bits]


def depacketize(bits: np.ndarray, capacity_bits: int) -> bytes | None:
    cap = capacity_bits // 8
    if len(bits) < 16 * 8:
        return None
    first_data = bits_to_bytes(bits[16:-16])
    offset = 2 if int(bits[13]) else 0   # padded field starts with a 2-byte count
    n_packets = int.from_bytes(first_data[offset + 6:offset + 8], "big") >> 2
    n_packets = max(1, min(n_packets, cap // 6))
    packet_bytes = cap // n_packets
    result = bytearray()
    for i in range(n_packets):
        chunk = bits[i * packet_bytes * 8:(i + 1) * packet_bytes * 8]
        if len(chunk) < packet_bytes * 8:
            return None
        if crc16(chunk[:-16]) != bits_uint(chunk[-16:]):
            return None
        field = bits_to_bytes(chunk[16:-16])
        if int(chunk[13]):
            count = int.from_bytes(field[:2], "big")
            field = field[2:2 + count]
        result.extend(field)
    return bytes(result)


def extract_message(payload: bytes, max_length: int = 1 << 20) -> Message | None:
    if len(payload) < 16:
        return None
    hb = np.unpackbits(np.frombuffer(payload[:16], dtype=np.uint8))
    if crc16(hb[:112]) != bits_uint(hb[112:128]):
        return None
    length = int(bits_uint(hb[24:48]))
    if length > max_length or len(payload) < 16 + length:
        return None
    body = payload[16:16 + length]
    text = body.decode("utf-8", errors="replace")
    return Message(
        text=text,
        priority=["Routine", "Safety", "Urgency", "Distress"][int(bits_uint(hb[2:4]))],
        subject=int(bits_uint(hb[4:10])),
        number=int(bits_uint(hb[10:20])),
        broadcast=["General", "Selective ship", "Group of ships", "Selective area"][int(bits_uint(hb[0:2]))],
    )


# ----------------------------------------------------------------------------
# MIS / TIS
# ----------------------------------------------------------------------------

def build_mis(profile: Profile) -> np.ndarray:
    info = uint_bits(profile.config_byte, 8)
    info = np.concatenate([info, uint_bits(crc8(info), 8)])
    return np.repeat(info, MIS_REPEAT)  # 16 x 3 = 48 bits -> 24 4-QAM cells


def read_mis(llr: np.ndarray) -> tuple[int, int] | None:
    llr = np.asarray(llr, dtype=float)
    if len(llr) < MIS_BITS * MIS_REPEAT:
        return None
    soft = llr[: MIS_BITS * MIS_REPEAT].reshape(MIS_BITS, MIS_REPEAT).sum(axis=1)
    info = (soft < 0).astype(np.uint8)
    if crc8(info[:8]) != bits_uint(info[8:16]):
        return None
    return bits_uint(info[:8]), bits_uint(info[8:16])


def build_tis(station: str, area: int, station_no: int, hour: int, minute: int, duration: int) -> np.ndarray:
    ident = np.concatenate([
        bytes_to_bits(station[:2].ljust(2, " ").encode("ascii", errors="replace")),
        uint_bits(area & 31, 5), uint_bits(station_no & 2047, 11),
    ])
    time_bits = np.concatenate([uint_bits(hour & 31, 5), uint_bits(minute & 63, 6), uint_bits(duration & 63, 6)])
    info = np.concatenate([ident, time_bits, np.zeros(19, dtype=np.uint8)])
    info = np.concatenate([info, uint_bits(crc8(info), 8)])
    return np.repeat(info, TIS_REPEAT)  # 76 x 2 = 152 bits -> 76 4-QAM cells


def read_tis(llr: np.ndarray) -> dict | None:
    llr = np.asarray(llr, dtype=float)
    if len(llr) < TIS_BITS * TIS_REPEAT:
        return None
    soft = llr[: TIS_BITS * TIS_REPEAT].reshape(TIS_BITS, TIS_REPEAT).sum(axis=1)
    info = (soft < 0).astype(np.uint8)
    if crc8(info[:68]) != bits_uint(info[68:76]):
        return None
    ident = info[:32]
    return {
        "station": bits_to_bytes(ident[:16]).decode("ascii", errors="replace").strip(),
        "area": int(bits_uint(ident[16:21])),
        "station_no": int(bits_uint(ident[21:32])),
        "hour": int(bits_uint(info[32:37])),
        "minute": int(bits_uint(info[37:43])),
        "duration": int(bits_uint(info[43:49])),
    }


# ----------------------------------------------------------------------------
# OFDM modulation / demodulation
# ----------------------------------------------------------------------------

def time_sync_waveform(profile: Profile) -> np.ndarray:
    x = np.zeros(profile.nfft, dtype=complex)
    for k, v in zip(profile.active_carriers, profile.sync_values):
        x[k % profile.nfft] = v
    wave = np.fft.ifft(x) * profile.nfft
    return np.concatenate([wave[-profile.cp:], wave])


def mis_tis_positions(profile: Profile) -> list[tuple[int, int]]:
    """100 reserved cells carrying MIS (24) then TIS (76), each 4-QAM."""
    return profile.reserved_positions


def _put_carrier(x: np.ndarray, k: int, value: complex, nfft: int):
    x[k % nfft] = value


def modulate_frame(profile: Profile, message: Message, tx_gain: float = 0.6,
                   station: str = "ID", area: int = 3, station_no: int = 85) -> np.ndarray:
    blocks, codec = profile.ldpc_plan
    cap_bits = blocks * codec.k
    body = message.text.encode("utf-8")
    if 16 + len(body) > cap_bits // 8 - 4:
        body = body[: max(0, cap_bits // 8 - 20)]  # narrow channels: truncate to one packet
    n_packets, _ = packet_layout(cap_bits, 16 + len(body))
    stream = bits_to_bytes(message.header_bits(n_packets, len(body))) + body
    payload_bits = packetize(stream, cap_bits, n_packets)
    scrambled = payload_bits ^ prbs_bits(len(payload_bits))
    coded = np.concatenate([codec.encode(scrambled[i * codec.k:(i + 1) * codec.k])
                            for i in range(blocks)])
    # The LDPC block length can be slightly shorter than the cell capacity;
    # repeat coded bits into the leftover cells so every data cell carries a
    # valid QAM symbol instead of a zero-padding point at the origin.
    coded = np.resize(coded, profile.coded_bits_total)
    cells = qam_map(coded, profile.modulation)
    cells = cells[:profile.data_cells_per_block]

    mis_cells = qam_map(build_mis(profile), "4QAM")
    import datetime
    now = datetime.datetime.now(datetime.timezone.utc)
    tis_cells = qam_map(build_tis(station, area, station_no, now.hour, now.minute, 1), "4QAM")
    reserved_cells = np.concatenate([mis_cells, tis_cells])
    positions = {pos: i for i, pos in enumerate(mis_tis_positions(profile))}

    frame = np.zeros(NSYM * (profile.nfft + profile.cp), dtype=complex)
    cell_i = 0
    for sym in range(NSYM):
        spectrum = np.zeros(profile.nfft, dtype=complex)
        if sym == 0:
            for k, v in zip(profile.active_carriers, profile.sync_values):
                _put_carrier(spectrum, int(k), v, profile.nfft)
        else:
            for k in profile.pilot_carriers(sym):
                idx = int(np.flatnonzero(profile.active_carriers == k)[0])
                _put_carrier(spectrum, int(k), profile.pilot_values[idx], profile.nfft)
            for k in profile.mis_tis_carriers:
                if (sym, int(k)) in positions:
                    idx = positions[(sym, int(k))]
                    if idx < len(reserved_cells):
                        _put_carrier(spectrum, int(k), reserved_cells[idx], profile.nfft)
            for k in profile.data_carriers(sym):
                _put_carrier(spectrum, int(k), cells[cell_i], profile.nfft)
                cell_i += 1
        wave = np.fft.ifft(spectrum) * profile.nfft
        start = sym * (profile.nfft + profile.cp)
        frame[start:start + profile.nfft + profile.cp] = np.concatenate([wave[-profile.cp:], wave])
    rms = np.sqrt(np.mean(np.abs(frame) ** 2))
    return frame * (tx_gain / max(rms, 1e-9))


@dataclass
class DemodResult:
    ok: bool
    message: Message | None = None
    profile: Profile | None = None
    tis: dict | None = None
    snr_db: float = 0.0
    cfo_hz: float = 0.0
    correlation: float = 0.0
    evm: float = 0.0
    bits: np.ndarray | None = None
    cells: np.ndarray | None = None
    reason: str = ""


class NAVDATReceiver:
    """Frame-synchronising OFDM receiver with pilot phase tracking."""

    def __init__(self, profile: Profile, tolerance: float = 0.06):
        self.profile = profile
        self.ref = time_sync_waveform(profile)
        self.tolerance = tolerance
        self.plan = profile.ldpc_plan
        # FFT correlation search window: 2 frames of history
        self.search_len = 2 * FRAME_SAMPLES + len(self.ref)
        self.fft_len = 1 << int(math.ceil(math.log2(self.search_len + 1)))

    def find_frame(self, samples: np.ndarray) -> tuple[int, float, float]:
        x = np.asarray(samples[: self.search_len], dtype=complex)
        corr = np.fft.ifft(np.fft.fft(x, self.fft_len) *
                           np.conj(np.fft.fft(self.ref, self.fft_len)))[: len(x)]
        m = len(self.ref)
        power = np.concatenate([[0.0], np.cumsum(np.abs(x) ** 2)])
        energy = np.sqrt(np.maximum(power[m:] - power[:-m], 1e-12))
        metric = np.abs(corr[: len(energy)]) / (energy * math.sqrt(np.sum(np.abs(self.ref) ** 2)))
        peak = int(np.argmax(metric))
        value = float(metric[peak])
        # coarse CFO from the cyclic prefix of the detected sync symbol
        cp, n = self.profile.cp, self.profile.nfft
        if peak + n + cp <= len(x):
            a, b = x[peak:peak + cp], x[peak + n:peak + n + cp]
            phase = np.angle(np.vdot(a, b)) if np.vdot(a, a).real > 0 else 0.0
            cfo = phase * FS / (2 * math.pi * n)
        else:
            cfo = 0.0
        return peak, value, float(cfo)

    def demodulate(self, samples: np.ndarray, offset: int, cfo: float = 0.0) -> DemodResult:
        p = self.profile
        sym_len = p.nfft + p.cp
        need = offset + FRAME_SAMPLES
        if need > len(samples):
            return DemodResult(False, reason="incomplete frame")
        seg = np.array(samples[offset:need], dtype=complex)
        n = np.arange(len(seg))
        seg = seg * np.exp(-2j * math.pi * cfo * n / FS)
        # known sync on all carriers -> channel estimate
        syms = []
        for s in range(NSYM):
            part = seg[s * sym_len:(s + 1) * sym_len]
            syms.append(np.fft.fft(part[p.cp:p.cp + p.nfft]) / p.nfft)
        y0 = syms[0][p.active_carriers % p.nfft]
        h = y0 / p.sync_values
        snr, evm = 0.0, 0.0

        # MIS/TIS: 100 reserved 4-QAM cells, MIS first then TIS
        reserved = []
        for s, k in mis_tis_positions(p):
            idx = int(np.flatnonzero(p.active_carriers == k)[0])
            reserved.append(syms[s][k % p.nfft] / (h[idx] + 1e-9))
        reserved_cells = np.array(reserved)
        mis_llr = qam_demap(reserved_cells[:24], "4QAM", noise=0.05)
        tis_llr = qam_demap(reserved_cells[24:100], "4QAM", noise=0.05)
        mis = read_mis(mis_llr)
        tis = read_tis(tis_llr)
        active_profile = profile_from_config(mis[0]) if mis else p

        # DS cells + per-symbol pilot phase correction
        llrs = []
        ds_cells = []
        for s in range(1, NSYM):
            pilot_k = p.pilot_carriers(s)
            pilots = []
            for k in pilot_k:
                idx = int(np.flatnonzero(p.active_carriers == k)[0])
                pilots.append(syms[s][k % p.nfft] / (h[idx] + 1e-9) / p.pilot_values[idx])
            phase = np.angle(np.sum(pilots)) if len(pilots) else 0.0
            rot = np.exp(-1j * phase)
            for k in p.data_carriers(s):
                idx = int(np.flatnonzero(p.active_carriers == k)[0])
                z = syms[s][k % p.nfft] / (h[idx] + 1e-9) * rot
                ds_cells.append(z)
        cells = np.array(ds_cells)
        if len(cells) < p.data_cells_per_block:
            return DemodResult(False, reason="insufficient data cells", snr_db=snr, evm=evm)
        cells = cells[:p.data_cells_per_block]
        # noise / SNR from the distance between equalised cells and the nearest
        # constellation point (the sync-based estimate would be identically zero)
        initial = qam_demap(cells, active_profile.modulation, noise=1.0)
        nearest = qam_map((initial < 0).astype(np.uint8), active_profile.modulation)
        residual = cells - nearest
        sig = max(float(np.mean(np.abs(cells) ** 2)), 1e-12)
        noise = max(float(np.mean(np.abs(residual) ** 2)), 1e-8)
        snr = 10 * math.log10(sig / noise)
        evm = float(np.sqrt(noise / sig))
        llr = qam_demap(cells, active_profile.modulation, noise=noise)

        blocks, codec = active_profile.ldpc_plan if mis else self.plan
        if len(llr) < blocks * codec.n:
            return DemodResult(False, reason="insufficient coded bits", snr_db=snr, evm=evm)
        info = np.concatenate([codec.decode(llr[i * codec.n:(i + 1) * codec.n]) > 0
                               for i in range(blocks)]).astype(np.uint8)
        descr = info ^ prbs_bits(len(info))
        packet = depacketize(descr[: blocks * codec.k], blocks * codec.k)
        if packet is None:
            return DemodResult(False, reason="DS CRC failed", snr_db=snr, evm=evm, cfo_hz=cfo,
                               bits=descr, cells=cells, profile=active_profile, tis=tis)
        msg = extract_message(packet)
        if msg is None:
            return DemodResult(False, reason="message header CRC failed", snr_db=snr, evm=evm,
                               cfo_hz=cfo, bits=descr, profile=active_profile, tis=tis)
        return DemodResult(True, message=msg, profile=active_profile, tis=tis, snr_db=snr,
                           cfo_hz=cfo, evm=evm, bits=descr, cells=cells)
