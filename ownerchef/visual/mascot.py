"""Original Blue Silence mascot. Static, dependency-free terminal renderer.

Preview with: python3 -m ownerchef.visual.mascot --state idle
No default startup or job state changes are made by this module.
"""
from __future__ import annotations
import argparse
import os
import sys

WIDTH, HEIGHT = 22, 18
STATES = ("idle", "working", "verified")
PALETTE = {
    ".": None,
    "o": (35, 77, 145),
    "r": (54, 125, 203),
    "b": (91, 170, 233),
    "l": (133, 207, 248),
    "h": (185, 235, 255),
    "e": (18, 46, 85),
    "s": (245, 253, 255),
    "g": (173, 251, 220),
    "a": (255, 230, 166),
}

def pixels(state: str = "idle", phase: int = 0) -> tuple[str, ...]:
    """Indexed sprite. Half-block renderer uses two square pixels per cell."""
    if state not in STATES:
        raise ValueError("unknown mascot state")
    g = [list("." * WIDTH) for _ in range(HEIGHT)]
    # Rounded, solid blue seal with a softly stepped ring edge and tiny feet.
    for y in range(1, 16):
        for x in range(2, 20):
            q = ((x - 10.5) / 9.0) ** 2 + ((y - 8.5) / 7.6) ** 2
            if q <= 1:
                if q > .82: ink = "o"
                elif q > .63: ink = "r"
                elif y <= 5 and x <= 10: ink = "h"
                elif y >= 12: ink = "b"
                else: ink = "l"
                g[y][x] = ink
    for x in (7, 8, 13, 14):
        g[16][x] = "r"
    # Eye pairs are small, rounded and friendly; highlights point upward.
    for eye in (7, 14):
        for x, y in ((eye, 8), (eye, 9), (eye, 10), (eye+1, 9)):
            g[y][x] = "e"
        g[8][eye] = "s"
    # A tiny curved smile leaves the centre open, not a target/crosshair.
    for x,y in ((9,11),(10,12),(11,12),(12,11)):
        g[y][x] = "e"
    # Center glimmer between the eyes and above, softly changing by state.
    glow = "g" if state == "verified" else "a" if state == "working" else "s"
    coords = [(10, 5), (11, 5), (10, 6), (11, 6)]
    if state == "working" and phase % 2:
        coords = [(11,4),(10,5),(11,5),(12,5),(11,6)]
    if state == "verified":
        coords = [(10,4),(9,5),(10,5),(11,5),(10,6)]
    for x,y in coords: g[y][x] = glow
    if state == "verified":
        for x,y in ((6,8),(7,9),(8,8),(13,8),(14,9),(15,8)):
            g[y][x] = "e"
    return tuple("".join(row) for row in g)

COMPACT_WIDTH, COMPACT_HEIGHT = 12, 10

def compact_pixels(state: str = "idle", phase: int = 0) -> tuple[str, ...]:
    """Small mascot for the live header: 12 columns and 5 terminal rows."""
    if state not in STATES:
        raise ValueError("unknown mascot state")
    grid = [list("." * COMPACT_WIDTH) for _ in range(COMPACT_HEIGHT)]
    for y in range(9):
        for x in range(COMPACT_WIDTH):
            q = ((x - 5.5) / 5.4) ** 2 + ((y - 4.1) / 4.25) ** 2
            if q <= 1:
                if q > .81:
                    ink = "o"
                elif q > .60:
                    ink = "r"
                elif y <= 2 and x < 5:
                    ink = "h"
                elif y >= 7:
                    ink = "b"
                else:
                    ink = "l"
                grid[y][x] = ink
    for x in (3, 8):
        grid[4][x] = "e"
        grid[5][x] = "e"
    grid[6][5] = grid[6][6] = "e"
    grid[7][5] = grid[7][6] = "b"
    grid[9][3] = grid[9][8] = "r"
    glow = {"idle": "s", "working": "a", "verified": "g"}[state]
    grid[2][5] = grid[2][6] = glow
    if state == "working" and phase % 2:
        grid[1][5] = glow
        grid[3][5] = glow
    if state == "verified":
        for x in (3, 8):
            grid[4][x] = "s"
    return tuple("".join(row) for row in grid)

TINY_WIDTH, TINY_HEIGHT = 8, 6

def tiny_pixels(state: str = "idle", phase: int = 0) -> tuple[str, ...]:
    """Three-row header mascot. Small enough to sit next to the wordmark."""
    if state not in STATES:
        raise ValueError("unknown mascot state")
    glow = {"idle": "s", "working": "a", "verified": "g"}[state]
    g = [list(row) for row in (
        "..orro..",
        ".orlsro.",
        "orllllro",
        "orellero",
        ".orbbro.",
        "..orro..",
    )]
    g[1][4] = glow
    g[4][3] = g[4][4] = "e"
    if state == "working" and phase % 2:
        g[2][4] = glow
    if state == "verified":
        g[3][2] = g[3][5] = "s"
    return tuple("".join(row) for row in g)

STARLIGHT_WIDTH, STARLIGHT_HEIGHT = 10, 8


def starlight_pixels(state: str = "idle", phase: int = 0) -> tuple[str, ...]:
    """Approved round starlight mascot: fixed silhouette, state-bound glimmer."""
    if state not in STATES:
        raise ValueError("unknown mascot state")
    grid = [list(row) for row in (
        "..orrrro..",
        ".orhhllro.",
        "orllllllro",
        "rlllllllbr",
        "rlllllllbr",
        "rlllllllbr",
        ".orbbbbro.",
        "..orrroo..",
    )]
    glow = {"idle": "s", "working": "a", "verified": "g"}[state]
    for x,y in ((4,2),(5,2),(5,1),(5,3)):
        grid[y][x] = glow if state != "idle" or (x,y)==(5,2) else "h"
    for x in (3,6):
        grid[4][x] = "e"
    for x in (4,5):
        grid[5][x] = "o"
    for x in (2,7):
        grid[5][x] = "h"
    if state == "working" and phase % 2:
        grid[2][6] = "h"
    return tuple("".join(row) for row in grid)


def raster_rows(raster, palette):
    """Pack two square pixels in a terminal cell without spacing between pixels."""
    height, width = len(raster), len(raster[0])
    rows = []
    for y in range(0, height, 2):
        line = []
        for x in range(width):
            top, bottom = palette[raster[y][x]], palette[raster[y+1][x]]
            if top is None and bottom is None: line.append(" ")
            elif top is None:
                line.append(f"\x1b[38;2;{bottom[0]};{bottom[1]};{bottom[2]}m▄\x1b[0m")
            elif bottom is None:
                line.append(f"\x1b[38;2;{top[0]};{top[1]};{top[2]}m▀\x1b[0m")
            else:
                line.append(f"\x1b[38;2;{top[0]};{top[1]};{top[2]};48;2;{bottom[0]};{bottom[1]};{bottom[2]}m▀\x1b[0m")
        rows.append("".join(line) + "\x1b[0m")
    return tuple(rows)

def starlight_rows(state: str = "idle", phase: int = 0) -> tuple[str, ...]:
    return raster_rows(starlight_pixels(state, phase), PALETTE)


def terminal_rows(state: str = "idle", phase: int = 0, *, color: bool = True, compact: bool = False, tiny: bool = False) -> tuple[str, ...]:
    raster = tiny_pixels(state, phase) if tiny and compact else compact_pixels(state, phase) if compact else pixels(state, phase)
    if not color:
        return {"idle": ("( . . )",), "working": ("( o o )",), "verified": ("( ^ ^ )",)}[state]
    return raster_rows(raster, PALETTE)

def main() -> None:
    p=argparse.ArgumentParser(description="Blue Silence original mascot preview")
    p.add_argument("--state", choices=STATES, default="idle")
    p.add_argument("--color", action="store_true", help="force colors")
    sizes=p.add_mutually_exclusive_group()
    sizes.add_argument("--large", action="store_true", help="use the larger illustration")
    sizes.add_argument("--compact", action="store_true", help="use the medium-sized illustration")
    sizes.add_argument("--tiny", action="store_true", help="use the smallest illustration")
    a=p.parse_args()
    color="NO_COLOR" not in os.environ and (sys.stdout.isatty() or a.color)
    for row in terminal_rows(a.state, color=color, compact=a.compact or a.tiny, tiny=a.tiny): print("  "+row)
    print("  BLUE SILENCE / " + a.state.upper())

if __name__ == "__main__": main()
