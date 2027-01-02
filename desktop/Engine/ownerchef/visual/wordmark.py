"""BLUE SILENCE wordmark made of solid terminal background cells."""
GLYPHS = {
    'B': ('11111', '10001', '11111', '10001', '11111'),
    'L': ('10000', '10000', '10000', '10000', '11111'),
    'U': ('10001', '10001', '10001', '10001', '11111'),
    'E': ('11111', '10000', '11110', '10000', '11111'),
    'S': ('11111', '10000', '11111', '00001', '11111'),
    'I': ('11111', '00100', '00100', '00100', '11111'),
    'N': ('10001', '11001', '11101', '10111', '10001'),
    'C': ('11111', '10000', '10000', '10000', '11111'),
}
PALETTE = ((183, 232, 255), (143, 210, 250), (111, 185, 243),
           (78, 153, 226), (58, 127, 211))
SHADOW = ((49, 94, 163), (39, 78, 146), (32, 68, 132),
          (27, 55, 111), (22, 46, 91))


def _matrix(label):
    rows = [''] * 5
    for i, word in enumerate(label.split()):
        if i:
            rows = [r + '000' for r in rows]
        for j, ch in enumerate(word):
            rows = [r + ('00' if j else '') + g for r, g in zip(rows, GLYPHS[ch])]
    return rows


def render(max_width, *, compact=False):
    matrix = _matrix('BLUE SILENCE')
    if len(matrix[0])+1 > max_width:
        matrix = _matrix('BLUSIL')
    if len(matrix[0])+1 > max_width:
        return ()
    # The face remains connected. A shallow, strictly horizontal extrusion
    # adds depth in adjacent background cells; it cannot cut the face apart.
    out = []
    for y,row in enumerate(matrix):
        line = []
        for x,bit in enumerate(row+'0'):
            if bit == '1':
                r,g,b=PALETTE[y]
                # Narrow edge highlight: brighter left edge, slightly cooler
                # right-facing stroke, bounded to keep contrast continuous.
                left=x==0 or row[x-1]=='0'
                right=x==len(row)-1 or row[x+1]=='0'
                gleam=12 if left else -8 if right else 0
                color=(min(255,max(0,r+gleam)),min(255,max(0,g+gleam)),b)
            elif x and row[x-1]=='1':
                color=SHADOW[y]
            else:
                line.append(' ')
                continue
            line.append(f'\x1b[48;2;{color[0]};{color[1]};{color[2]}m \x1b[0m')
        out.append(''.join(line))
    return tuple(out)

# Compact dimensional lettering approved for the dense home. Unlike the legacy
# five-cell wordmark, this is a contiguous square-pixel raster, three rows tall.
DENSE_GLYPHS = {
    "B": ("110", "101", "110", "101", "110"),
    "L": ("100", "100", "100", "100", "111"),
    "U": ("101", "101", "101", "101", "111"),
    "E": ("111", "100", "110", "100", "111"),
    "S": ("111", "100", "111", "001", "111"),
    "I": ("111", "010", "010", "010", "111"),
    "N": ("1001", "1101", "1011", "1001", "1001"),
    "C": ("111", "100", "100", "100", "111"),
}


def _dense_matrix(label):
    rows = [""] * 5
    for ch in label:
        if ch == " ":
            rows = [r + "00" for r in rows]
            continue
        rows = [r + ("00" if r else "") + g
                for r,g in zip(rows, DENSE_GLYPHS[ch])]
    return rows


def dense_render(max_width):
    """Return three terminal rows, or no art if even BLUSIL cannot fit."""
    from .mascot import raster_rows
    source = _dense_matrix("BLUE SILENCE")
    if len(source[0]) + 1 > max_width:
        source = _dense_matrix("BLUSIL")
    if len(source[0]) + 1 > max_width:
        return ()
    palette = {".": None}
    palette.update({str(y): rgb for y,rgb in enumerate(PALETTE)})
    palette.update({chr(65+y): rgb for y,rgb in enumerate(SHADOW)})
    rows = ["." * (len(source[0])+1)]
    for y,row in enumerate(source):
        rows.append("".join(str(y) if bit=="1" else chr(65+y) if x and row[x-1]=="1" else "."
                            for x,bit in enumerate(row+"0")))
    return raster_rows(tuple(rows), palette)
