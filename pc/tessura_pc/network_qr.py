"""LAN IPv4 discovery, pairing token generation, and pure-Python QR matrix encoder.

Includes a compact zero-dependency ISO/IEC 18004 QR Code Version 1..10 Byte-Mode (ECC Level L)
generator so Tessura PC renders crisp flat QR codes on any Windows/Linux machine even before
optional third-party packages (`qrcode`) are installed. If `qrcode` is installed, it uses it seamlessly.
"""

from __future__ import annotations

import json
import secrets
import socket
from dataclasses import dataclass
from typing import List


@dataclass(frozen=True)
class PairingInfo:
    host: str
    port: int
    pc_name: str
    token: str

    def to_json(self) -> str:
        return json.dumps(
            {
                "app": "tessura",
                "version": 1,
                "host": self.host,
                "port": self.port,
                "pc_name": self.pc_name,
                "token": self.token,
            },
            separators=(",", ":"),
        )


def detect_lan_ipv4() -> str:
    """Detect the primary LAN IPv4 address used for local network routing."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            # Does not send any packets; asks OS routing table for preferred outbound interface
            s.connect(("192.168.1.1", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass

    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127.") and not ip.startswith("169.254."):
                return ip
    except OSError:
        pass

    return "127.0.0.1"


def generate_pairing_token() -> str:
    return secrets.token_hex(16)


def build_pairing_info(port: int = 54820, token: str | None = None) -> PairingInfo:
    return PairingInfo(
        host=detect_lan_ipv4(),
        port=port,
        pc_name=socket.gethostname() or "TESSURA-PC",
        token=token or generate_pairing_token(),
    )


# ---------------------------------------------------------------------------
# QR Code Boolean Matrix Generator (uses `qrcode` if available, else pure-Python ISO 18004)
# ---------------------------------------------------------------------------

def encode_qr_matrix(payload: str) -> List[List[bool]]:
    """Return a 2D boolean matrix (`True` = dark module, `False` = light module) with 2-module quiet zone."""
    try:
        import qrcode  # type: ignore

        qr = qrcode.QRCode(
            error_correction=qrcode.constants.ERROR_CORRECT_L,
            box_size=1,
            border=2,
        )
        qr.add_data(payload)
        qr.make(fit=True)
        return [[bool(cell) for cell in row] for row in qr.get_matrix()]
    except ImportError:
        return _pure_python_qr_matrix(payload.encode("utf-8"), border=2)


# Pure-Python QR Code encoder (Byte mode, ECC Level L, Versions 1..10, up to 271 UTF-8 bytes)
# Pairing JSON is ~125 bytes -> fits cleanly in Version 6 or 7.

_VERSION_SPECS_L: dict[int, tuple[int, int, int, List[int]]] = {
    # version: (total_data_codewords, ec_codewords_per_block, num_blocks, alignment_centers)
    1: (19, 7, 1, []),
    2: (34, 10, 1, [6, 18]),
    3: (55, 15, 1, [6, 22]),
    4: (80, 20, 1, [6, 26]),
    5: (108, 26, 1, [6, 30]),
    6: (136, 18, 2, [6, 34]),
    7: (156, 20, 2, [6, 22, 38]),
    8: (194, 24, 2, [6, 24, 42]),
    9: (232, 30, 2, [6, 26, 46]),
    10: (274, 18, 4, [6, 28, 50]),
}

# Precomputed Version Information 18-bit strings for versions 7..10
_VERSION_INFO_BITS: dict[int, int] = {
    7: 0x07C94,
    8: 0x085BC,
    9: 0x09A99,
    10: 0x0A4D3,
}


def _gf_tables() -> tuple[List[int], List[int]]:
    exp = [0] * 512
    log = [0] * 256
    x = 1
    for i in range(255):
        exp[i] = x
        log[x] = i
        x <<= 1
        if x & 0x100:
            x ^= 0x11D
    for i in range(255, 512):
        exp[i] = exp[i - 255]
    return exp, log


_GF_EXP, _GF_LOG = _gf_tables()


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator_poly(degree: int) -> List[int]:
    poly = [1]
    for i in range(degree):
        next_poly = [0] * (len(poly) + 1)
        factor = _GF_EXP[i]
        for j, coeff in enumerate(poly):
            next_poly[j] ^= coeff
            next_poly[j + 1] ^= _gf_mul(coeff, factor)
        poly = next_poly
    return poly


def _rs_encode(data: List[int], ec_len: int) -> List[int]:
    gen = _rs_generator_poly(ec_len)
    reg = [0] * ec_len
    for byte in data:
        factor = byte ^ reg[0]
        reg = reg[1:] + [0]
        if factor != 0:
            for i in range(ec_len):
                reg[i] ^= _gf_mul(gen[i + 1], factor)
    return reg


def _select_version(byte_len: int) -> int:
    for ver, (total_dc, _, _, _) in _VERSION_SPECS_L.items():
        len_bits = 8 if ver <= 9 else 16
        avail_bits = total_dc * 8 - 4 - len_bits
        if byte_len * 8 <= avail_bits:
            return ver
    raise ValueError(f"QR payload too long ({byte_len} bytes; max 271 bytes).")


def _encode_codewords(data: bytes, ver: int) -> List[int]:
    total_dc, ec_per_block, num_blocks, _ = _VERSION_SPECS_L[ver]
    bits: List[int] = []

    def push_bits(val: int, count: int) -> None:
        for i in range(count - 1, -1, -1):
            bits.append((val >> i) & 1)

    push_bits(0b0100, 4)  # Byte mode indicator
    push_bits(len(data), 8 if ver <= 9 else 16)
    for b in data:
        push_bits(b, 8)

    capacity_bits = total_dc * 8
    terminator = min(4, capacity_bits - len(bits))
    push_bits(0, terminator)
    while len(bits) % 8 != 0:
        bits.append(0)

    codewords = [
        sum(bits[i + k] << (7 - k) for k in range(8))
        for i in range(0, len(bits), 8)
    ]
    pad_bytes = (0xEC, 0x11)
    idx = 0
    while len(codewords) < total_dc:
        codewords.append(pad_bytes[idx % 2])
        idx += 1

    # Split into equal or near-equal blocks (for v1..10 L, total_dc is always divisible by num_blocks except v10: 274 = 2*68 + 2*69)
    base_block_len = total_dc // num_blocks
    extra = total_dc % num_blocks
    blocks_data: List[List[int]] = []
    blocks_ec: List[List[int]] = []
    pos = 0
    for b_idx in range(num_blocks):
        blen = base_block_len + (1 if b_idx >= num_blocks - extra else 0)
        chunk = codewords[pos : pos + blen]
        pos += blen
        blocks_data.append(chunk)
        blocks_ec.append(_rs_encode(chunk, ec_per_block))

    interleaved: List[int] = []
    max_dlen = max(len(b) for b in blocks_data)
    for col in range(max_dlen):
        for b in blocks_data:
            if col < len(b):
                interleaved.append(b[col])
    for col in range(ec_per_block):
        for ec in blocks_ec:
            interleaved.append(ec[col])

    return interleaved


def _format_info_bits(mask: int) -> int:
    # ECC Level L = 01
    data = (0b01 << 3) | mask
    rem = data << 10
    for i in range(4, -1, -1):
        if rem & (1 << (i + 10)):
            rem ^= 0x537 << i
    return ((data << 10) | rem) ^ 0x5412


def _pure_python_qr_matrix(payload: bytes, border: int = 2) -> List[List[bool]]:
    ver = _select_version(len(payload))
    size = 17 + 4 * ver
    codewords = _encode_codewords(payload, ver)
    _, _, _, align_centers = _VERSION_SPECS_L[ver]

    modules: List[List[bool]] = [[False] * size for _ in range(size)]
    is_func: List[List[bool]] = [[False] * size for _ in range(size)]

    def set_func(r: int, c: int, dark: bool) -> None:
        if 0 <= r < size and 0 <= c < size:
            modules[r][c] = dark
            is_func[r][c] = True

    def place_finder(top: int, left: int) -> None:
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                rr, cc = top + dr, left + dc
                if 0 <= rr < size and 0 <= cc < size:
                    in_outer = 0 <= dr <= 6 and 0 <= dc <= 6
                    on_ring = dr in (0, 6) or dc in (0, 6)
                    in_core = 2 <= dr <= 4 and 2 <= dc <= 4
                    set_func(rr, cc, in_outer and (on_ring or in_core))

    place_finder(0, 0)
    place_finder(0, size - 7)
    place_finder(size - 7, 0)

    # Timing patterns
    for i in range(8, size - 8):
        set_func(6, i, i % 2 == 0)
        set_func(i, 6, i % 2 == 0)

    # Alignment patterns
    for r in align_centers:
        for c in align_centers:
            if (r == 6 and c == 6) or (r == 6 and c == size - 7) or (r == size - 7 and c == 6):
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    dist = max(abs(dr), abs(dc))
                    set_func(r + dr, c + dc, dist != 1)

    # Reserve format info & dark module
    for i in range(9):
        if i != 6:
            set_func(8, i, False)
            set_func(i, 8, False)
    for i in range(8):
        set_func(8, size - 1 - i, False)
        set_func(size - 1 - i, 8, False)
    set_func(size - 8, 8, True)

    # Version info for v >= 7
    if ver >= 7:
        vbits = _VERSION_INFO_BITS[ver]
        for i in range(18):
            bit = bool((vbits >> i) & 1)
            a = size - 11 + (i % 3)
            b = i // 3
            set_func(a, b, bit)
            set_func(b, a, bit)

    # Data bit stream
    data_bits: List[bool] = []
    for cw in codewords:
        for i in range(7, -1, -1):
            data_bits.append(bool((cw >> i) & 1))

    bit_idx = 0
    right = size - 1
    upward = True
    while right >= 1:
        if right == 6:
            right -= 1
        row_iter = range(size - 1, -1, -1) if upward else range(size)
        for r in row_iter:
            for c in (right, right - 1):
                if not is_func[r][c]:
                    dark = data_bits[bit_idx] if bit_idx < len(data_bits) else False
                    bit_idx += 1
                    # Apply mask 0: (r + c) % 2 == 0
                    if (r + c) % 2 == 0:
                        dark = not dark
                    modules[r][c] = dark
        upward = not upward
        right -= 2

    # Write format info for mask 0
    fbits = _format_info_bits(0)
    for i in range(6):
        set_func(8, i, bool((fbits >> i) & 1))
    set_func(8, 7, bool((fbits >> 6) & 1))
    set_func(8, 8, bool((fbits >> 7) & 1))
    set_func(7, 8, bool((fbits >> 8) & 1))
    for i in range(9, 15):
        set_func(14 - i, 8, bool((fbits >> i) & 1))

    for i in range(8):
        set_func(size - 1 - i, 8, bool((fbits >> i) & 1))
    for i in range(8, 15):
        set_func(8, size - 15 + i, bool((fbits >> i) & 1))
    set_func(size - 8, 8, True)

    # Add quiet zone border
    total = size + border * 2
    framed = [[False] * total for _ in range(total)]
    for r in range(size):
        for c in range(size):
            framed[r + border][c + border] = modules[r][c]
    return framed
