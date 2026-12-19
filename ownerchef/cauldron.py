"""Indexed pixel sprite derived from the approved cauldron artwork. No runtime image library."""

PALETTE = {'o': (45, 25, 66), 'd': (73, 49, 122), 'f': (128, 74, 171), 'h': (157, 99, 203), 'm': (95, 116, 37), 'g': (150, 194, 56), 'l': (190, 231, 39), 'w': (214, 249, 177), 's': (134, 218, 163), 't': (84, 158, 135)}
BODY = (
    '.......ooodfffftfffomodoo.......',
    '.....odffddomootoooddddffdo.....',
    '....dfdoooowsgooooooooooodfd....',
    '...ofdoommgsgggggggmgmmmoodfd...',
    '...offdmglggggllgglggglgmmdfo...',
    '....offhtllllllggggllllttffd....',
    '.....odfffffggggggggfffffdoo....',
    '....dddododdfffffffdddooooodo...',
    '...ddfhffdooooooooooooooooodd...',
    '..odfhhhhffddddddddddddddooodo..',
    '..dfhhhhffddddddddddddddddoodd..',
    '.odfhhfdddddddddddddddddddooodo.',
    '.odhhfdddddddddddddddddddddoodo.',
    '.odfhdddddddddddddddddddddooodo.',
    '.oddddddddddddddddddddddddooooo.',
    '..dddddddddddddddddddddddooood..',
    '..odddddddddddddddddddddoooood..',
    '...oddddddddddddddddddooooood...',
    '...ooodddddddddddddoooooooooo...',
    '....ooooddddddddddooooooooodo...',
    '.....ooooooooooooooooooooodo....',
    '......dooooooooooooooooodo......',
    '......ffdoooooooooooooodfo......',
    '.....offdo..oooooooo..odff......',
    '.....ofdo..............ofd......',
    '......oo...............ooo......',
)

WIDTH = 32
HEIGHT = 34
FRAMES = 12
FRAME_SECONDS = .09

def pixels(phase):
    """Keep the pot stationary; move steam and popping droplets above its rim."""
    grid = [list("." * WIDTH) for _ in range(8)] + [list(row) for row in BODY]

    def dot(x, y, ink):
        if 0 <= x < WIDTH and 0 <= y < HEIGHT and (y < 8 or grid[y][x] in ".sglw"):
            grid[y][x] = ink

    # An S-shaped steam strand which drifts and rises from the center of the brew.
    curl = (0, 1, 1, 0, -1, -2, -1, 0, 2, 3, 2, 1)
    for y in range(10):
        x = 16 + curl[(9 - y - phase // 2) % len(curl)]
        if y <= 1 and (phase + y) % 3 == 0:
            continue
        dot(x, y, "t" if y <= 3 else "s")
        if y >= 2:
            dot(x + 1, y, "t" if y <= 3 else "s")

    # Offset phases give a small swell, a rising bubble, a two-pixel pop, then air.
    for x, offset in ((9, 0), (23, 6)):
        age = (phase + offset) % FRAMES
        if age < 8:
            y = 10 - age
            dot(x, y, "g")
            dot(x + 1, y, "l")
            dot(x, y - 1, "w")
            if age < 5:
                dot(x + 1, y + 1, "g")
        elif age < 10:
            dot(x - 1, 2, "l")
            dot(x + 2, 1, "s")
    return tuple("".join(row) for row in grid)

COMPACT_ROWS = (0, 2, 4, 6, 8, 10, 12, 14, 16, 18, 20, 22, 24, 26, 28, 30, 33)
LARGE_ROWS = (0, 2, 4, 5, 7, 8, 10, 12, 13, 14, 16, 18, 20, 22, 24, 26, 28, 30, 32, 33)

def terminal_rows(phase, large=False):
    """Paint full cell backgrounds, with no font glyphs between color regions."""
    grid = pixels(phase)
    scanlines, width = (LARGE_ROWS, 40) if large else (COMPACT_ROWS, 34)
    rows = []
    for y in scanlines:
        parts = []
        active = None
        for x in range(width):
            ink = grid[y][(x * WIDTH + WIDTH // 2) // width]
            if ink != active:
                if ink == ".":
                    parts.append("\x1b[49m")
                else:
                    r, g, b = PALETTE[ink]
                    parts.append(f"\x1b[48;2;{r};{g};{b}m")
                active = ink
            parts.append(" ")
        rows.append("".join(parts) + "\x1b[0m")
    return rows
