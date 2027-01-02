"""A QR code as an SVG picture, for the address of the phone page. Small on purpose: text up to 106 bytes, level L."""
from __future__ import annotations

import functools

# version: (data bytes, error correction bytes, centre of the small square)
VERSIONS = {1: (19, 7, None), 2: (34, 10, 18), 3: (55, 15, 22), 4: (80, 20, 26), 5: (108, 26, 30)}
MASKS = (lambda r, c: (r + c) % 2 == 0, lambda r, c: r % 2 == 0, lambda r, c: c % 3 == 0, lambda r, c: (r + c) % 3 == 0,
         lambda r, c: (r // 2 + c // 3) % 2 == 0, lambda r, c: r * c % 2 + r * c % 3 == 0,
         lambda r, c: (r * c % 2 + r * c % 3) % 2 == 0, lambda r, c: ((r + c) % 2 + r * c % 3) % 2 == 0)

_EXP, _LOG = [0] * 512, [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i] = _EXP[_i + 255] = _x
    _LOG[_x] = _i
    _x = _x << 1 ^ (0x11D if _x & 0x80 else 0)


def error_bytes(data: list[int], n: int) -> list[int]:
    gen = [1]
    for i in range(n):
        gen = [(gen[j] if j < len(gen) else 0) ^ (_EXP[_LOG[gen[j - 1]] + i] if j else 0) for j in range(len(gen) + 1)]
    rest = list(data) + [0] * n
    for i in range(len(data)):
        k = rest[i]
        if k:
            for j, g in enumerate(gen):
                rest[i + j] ^= _EXP[_LOG[g] + _LOG[k]]
    return rest[-n:]


def format_bits(mask: int) -> int:
    v = 0b01 << 3 | mask                      # 01 = level L
    rem = v << 10
    for i in range(14, 9, -1):
        if rem >> i & 1:
            rem ^= 0x537 << (i - 10)
    return (v << 10 | rem) ^ 0x5412


def codewords(text: str) -> tuple[int, list[int]]:
    raw = text.encode("utf-8")
    ver = next((v for v, (n, _, _) in VERSIONS.items() if len(raw) + 2 <= n), None)
    if ver is None:
        raise ValueError("text too long for this QR code")
    size, ec, _ = VERSIONS[ver]
    bits = f"0100{len(raw):08b}" + "".join(f"{b:08b}" for b in raw) + "0000"
    data = [int(bits[i:i + 8].ljust(8, "0"), 2) for i in range(0, len(bits), 8)][:size]
    data += [(0xEC, 0x11)[i % 2] for i in range(size - len(data))]
    return ver, data + error_bytes(data, ec)


def _penalty(m: list[list[int]]) -> int:
    n, score = len(m), 0
    for lines in (m, [list(c) for c in zip(*m)]):
        for row in lines:
            run = 1
            for i in range(1, n + 1):
                if i < n and row[i] == row[i - 1]:
                    run += 1
                else:
                    score += run - 2 if run >= 5 else 0
                    run = 1
            s = "".join(map(str, row))
            score += 40 * sum(s[i:i + 11] in ("10111010000", "00001011101") for i in range(n - 10))
    score += 3 * sum(m[r][c] == m[r][c + 1] == m[r + 1][c] == m[r + 1][c + 1] for r in range(n - 1) for c in range(n - 1))
    return score + 10 * int(abs(sum(map(sum, m)) * 100 / n / n - 50) // 5)


def matrix(text: str, mask: int | None = None) -> list[list[int]]:
    ver, words = codewords(text)
    n, centre = 17 + 4 * ver, VERSIONS[ver][2]
    m: list[list[int | None]] = [[None] * n for _ in range(n)]
    for r0, c0 in ((0, 0), (0, n - 7), (n - 7, 0)):
        for r in range(r0 - 1, r0 + 8):
            for c in range(c0 - 1, c0 + 8):
                if 0 <= r < n and 0 <= c < n:
                    d = max(abs(r - r0 - 3), abs(c - c0 - 3))
                    m[r][c] = int(d in (0, 1, 3))
    if centre:
        for r in range(centre - 2, centre + 3):
            for c in range(centre - 2, centre + 3):
                m[r][c] = int(max(abs(r - centre), abs(c - centre)) != 1)
    for i in range(8, n - 8):
        m[6][i] = m[i][6] = 1 - i % 2
    spots = [[(8, c) for c in (0, 1, 2, 3, 4, 5, 7, 8)] + [(r, 8) for r in (7, 5, 4, 3, 2, 1, 0)],
             [(r, 8) for r in range(n - 1, n - 8, -1)] + [(8, c) for c in range(n - 8, n)]]
    for r, c in spots[0] + spots[1]:
        m[r][c] = 0
    m[n - 8][8] = 1
    bits = "".join(f"{w:08b}" for w in words)
    free, col, up = [], n - 1, True
    while col > 0:
        col -= col == 6
        for r in (range(n - 1, -1, -1) if up else range(n)):
            free += [(r, c) for c in (col, col - 1) if m[r][c] is None]
        col, up = col - 2, not up

    def drawn(k: int) -> list[list[int]]:
        out = [list(row) for row in m]
        for i, (r, c) in enumerate(free):
            out[r][c] = (int(bits[i]) if i < len(bits) else 0) ^ MASKS[k](r, c)
        f = format_bits(k)
        for side in spots:
            for i, (r, c) in enumerate(side):
                out[r][c] = f >> (14 - i) & 1
        return out
    return drawn(mask) if mask is not None else min(map(drawn, range(8)), key=_penalty)


@functools.lru_cache(maxsize=8)             # the window asks for the same few codes every three seconds
def svg(text: str) -> str:
    m = matrix(text)
    n = len(m) + 8
    path = "".join(f"M{c + 4} {r + 4}h1v1h-1z" for r, row in enumerate(m) for c, v in enumerate(row) if v)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {n} {n}" shape-rendering="crispEdges">'
            f'<path fill="#fff" d="M0 0h{n}v{n}H0z"/><path fill="#000" d="{path}"/></svg>')
