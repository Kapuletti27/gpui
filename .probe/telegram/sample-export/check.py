"""Validate a combined offline sample, write only two private field crops."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import struct
import sys
import tempfile
import zlib

STAMP = b"\x89PNG\r\n\x1a\n"
SIZES = {(256, 18), (192, 18), (128, 18)}
H = 18
IN = {"A.json", "B.json", "A-1.png", "A-2.png", "B-1.png", "B-2.png"}
OUT = {"A.png", "B.png"}


def require(ok):
    if not ok:
        raise ValueError("inconclusive evidence")


def chunk(tag, data):
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))


def frame(data):
    # Exact format of run_variant in the combined overlay. No palette, profile or trailer.
    require(len(data) <= 66000 and data.startswith(STAMP))
    offset = len(STAMP)
    for tag in (b"IHDR", b"IDAT", b"IEND"):
        n = int.from_bytes(data[offset:offset+4], "big")
        piece = data[offset+8:offset+8+n]
        require(data[offset:offset+12+n] == chunk(tag, piece))
        offset += 12 + n
        if tag == b"IHDR":
            require(n == 13 and piece[8:] == bytes([8, 2, 0, 0, 0]))
            w, h = struct.unpack(">II", piece[:8])
            require(140 <= w <= 320 and H+2 <= h <= 68)
        elif tag == b"IDAT":
            stride = 1 + 3*w
            dec = zlib.decompressobj()
            raw = dec.decompress(piece, stride*h + 1)
            require(len(raw) == stride*h and dec.eof and not dec.unused_data and not dec.unconsumed_tail)
            require(not any(raw[::stride]))
        else:
            require(n == 0 and offset == len(data))
    y = (h-H)//2
    rows = [raw[j+1:j+stride] for j in range(y*stride, (y+H)*stride, stride)]
    return w, h, rows


def strokes(rows, left, width):
    # Only for validation. None of this mask is written to the output.
    ink, coloured = set(), set()
    for y, row in enumerate(rows):
        for i in range(max(0, left-8), min(len(row)//3, left+width+8)):
            rgb = row[3*i:3*i+3]
            x = i-left
            if max(rgb)-min(rgb) > 40:
                if 0 <= x < width:
                    require(rgb[0] < rgb[1] <= rgb[2])
                    coloured.add(x)
            elif max(rgb) < 162:
                ink.add((x, y))
            elif y in (0, H-1) and 0 <= x < width:
                require(min(rgb) >= 176)
    require(not coloured or max(coloured)-min(coloured) <= 2)
    require(20 <= len(ink) <= width*H//2)
    parts = []
    while ink:
        todo = [ink.pop()]
        lines = {}
        while todo:
            x, y = todo.pop()
            lines.setdefault(y, []).append(x)
            for i in range(x-1, x+2):
                for j in range(y-1, y+2):
                    if (i, j) in ink:
                        ink.remove((i, j))
                        todo.append((i, j))
        xs = [x for line in lines.values() for x in line]
        if min(xs) >= width or max(xs) < 0:
            continue
        require(0 < min(lines) <= max(lines) < H-1 and 7 <= len(lines) <= H-2)
        centers = []
        for _, xs in sorted(lines.items()):
            require(max(xs)-min(xs)+1 == len(xs) <= 3)
            centers.append(min(xs)+max(xs))
        require(4 <= centers[-1]-centers[0] <= 14)
        require(all(0 <= b-a <= 2 for a, b in zip(centers, centers[1:])))
        parts.append((centers[0], min(lines), max(lines)))
    parts.sort()
    require(len(parts) >= 3 and -12 <= parts[0][0] <= 18)
    require(all(abs(t-parts[0][1]) <= 1 and abs(b-parts[0][2]) <= 1 for _, t, b in parts))
    steps = [b[0]-a[0] for a, b in zip(parts, parts[1:])]
    require(6 <= min(steps) <= max(steps) <= 18 and max(steps)-min(steps) <= 3)
    return len(parts), parts[0][0], parts[-1][0]


def png(rows):
    width = len(rows[0])//3
    require((width, len(rows)) in SIZES and all(len(row) == width*3 for row in rows))
    raw = b"".join(b"\0" + row for row in rows)
    header = struct.pack(">IIBBBBB", width, H, 8, 2, 0, 0, 0)
    return STAMP + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def crops(frames):
    require(len(frames) == 4 and len({(w, h) for w, h, _ in frames}) == 1)
    w = frames[0][0]
    for left in range(2, min(56, w-130)+1):
        width = max(n for n, _ in SIZES if n <= w-left-2)
        try:
            a1, a2, b1, b2 = [strokes(rows, left, width) for _, _, rows in frames]
            require(b1 == b2 and 3 <= b2[0] <= 8 and b2[1] >= 2)
            require(min(a1[0], a2[0]) >= b2[0]+8)
            require(min(a1[2], a2[2]) >= b2[2]+100)
        except ValueError:
            continue
        # Same pixel rectangle at the second instant. Preserve every RGB byte.
        return {name: png([row[3*left:3*(left+width)] for row in frames[index][2]])
                for name, index in (("A.png", 1), ("B.png", 3))}
    raise ValueError("inconclusive pixels")


def private_file(folder, name):
    path = folder / name
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and 0 < info.st_size <= 66000)
    if os.name == "posix":
        require(info.st_uid == os.getuid() and not info.st_mode & 0o077)
    with path.open("rb") as f:
        require(os.path.samestat(info, os.fstat(f.fileno())))
        data = f.read(66001)
    require(len(data) == info.st_size)
    return data


def metrics(data, mode, image, telegram, gpui):
    obj = json.loads(data)
    require(json.dumps(obj, sort_keys=True).encode() == data)
    require(set(obj) == {"image", "telegram", "gpui", "hz", "samples"})
    require((obj["image"], obj["telegram"], obj["gpui"]) == (image, telegram, gpui))
    hz = obj["hz"]
    require(type(hz) is int and 0 < hz <= 10000 and set(obj["samples"]) == {"ordinary", "switched"})
    for kind, sample in obj["samples"].items():
        require(set(sample) == {"ticks", "ns", "growth", "cpu_one_core_pct"})
        ticks, ns, growth = (sample[k] for k in ("ticks", "ns", "growth"))
        require(all(type(x) is int for x in (ticks, ns, growth)))
        require(0 <= ticks <= 64*hz and 8_000_000_000 <= ns <= 8_500_000_000)
        require(type(sample["cpu_one_core_pct"]) is float and sample["cpu_one_core_pct"] == round(1e11*ticks/(hz*ns), 3))
        require(2 <= growth < 256 if mode == "A" and kind == "switched" else growth == 0)
    return hz


def verify(temp, image, telegram, a, b):
    require(re.fullmatch("sha256:[a-f0-9]{64}", image))
    require(a != b and all(re.fullmatch("[a-f0-9]{64}", s) for s in (telegram, a, b)))
    src, dst = temp / "tg3576-evidence", temp / "tg3576-verified"
    require(src.resolve(strict=True) == src and not os.path.lexists(dst))
    if os.name == "posix":
        require(src.stat().st_uid == os.getuid() and not src.stat().st_mode & 0o077)
    require({p.name for p in src.iterdir()} == IN)
    require(metrics(private_file(src, "A.json"), "A", image, telegram, a)
            == metrics(private_file(src, "B.json"), "B", image, telegram, b))
    outputs = crops([frame(private_file(src, name)) for name in sorted(IN) if name.endswith(".png")])
    require(outputs.keys() == OUT)
    with tempfile.TemporaryDirectory(dir=temp) as work:
        stage = Path(work) / "pair"
        stage.mkdir(mode=0o700)
        for name, data in outputs.items():
            require(0 < len(data) <= 14000)
            with (stage / name).open("xb") as f:
                f.write(data)
            (stage / name).chmod(0o600)
        require({p.name for p in stage.iterdir()} == OUT and not os.path.lexists(dst))
        stage.rename(dst)
    return {name: sha256(data).hexdigest() for name, data in outputs.items()}


if __name__ == "__main__":
    try:
        require(sys.platform == "linux" and sys.flags.isolated and os.getuid() == os.geteuid() != 0)
        require(os.environ["GITHUB_ACTIONS"] == "true" and os.environ["RUNNER_ENVIRONMENT"] == "github-hosted")
        require(os.environ["GITHUB_REPOSITORY"] == "Kapuletti27/gpui" and os.environ["GITHUB_ACTOR"] == "Kapuletti27")
        require(os.environ["REPOSITORY_PRIVATE"] == "false" and len(sys.argv) == 5)
        os.umask(0o077)
        print(json.dumps(verify(Path(os.environ["RUNNER_TEMP"]), *sys.argv[1:]), sort_keys=True))
    except Exception:
        sys.exit("No verified field images. Do not use the source directory as a fallback.")
