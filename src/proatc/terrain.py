"""The ground under the traffic map: heights from X-Plane's own scenery, drawn as a shaded picture.

Every one-degree tile of X-Plane's global scenery (`Global Scenery/X-Plane 12 Global Scenery/Earth nav data/
+50-010/+53-002.dsf`) holds, besides the mesh the sim draws, a raster of heights: 1201 by 1201 posts, three
arc-seconds apart, as 16-bit metres, the first row the southern edge. The tile is a 7z archive of one DSF file;
in the DSF the atom DEMS holds the rasters (DEMI: its shape, DEMD: its data), named in order by DEMN in DEFN.

Unpacking a tile takes a quarter of a second and 30 MB, so the heights are kept, at half the resolution, in the
data folder (`data/terrain/`): each tile is unpacked once. Nothing is downloaded and nothing is sent anywhere.
Where the scenery is not installed there is no picture.
"""

from __future__ import annotations

import struct
import threading
import zlib
from collections import OrderedDict
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np

from . import sevenzip
from .config import PROJECT_DIR

if TYPE_CHECKING:
    from collections.abc import Iterator

CACHE = PROJECT_DIR / "data" / "terrain"
KEPT = 601  # posts along each side of a tile as kept: every other one of the scenery's 1201
SIZES = (64, 128, 256, 512)  # pixels along each side of a tile's picture
IN_MEMORY = 48  # tiles whose heights are kept in memory
MOST_KEPT = 1000  # tiles whose heights are kept on disk, 300 to 500 KB each over land: the oldest go first
M_PER_DEGREE = 111_320.0
FORMAT = b"PATH1"  # the kept file: this, the stamp's length and the stamp, then the heights deflated

# Land by height in metres, dark so that the aircraft and their labels stay the brightest things on the map.
RAMP = (
    (-500, (34, 46, 42)),
    (0, (40, 55, 47)),
    (150, (47, 61, 48)),
    (400, (58, 63, 46)),
    (800, (74, 66, 48)),
    (1500, (94, 80, 62)),
    (2500, (116, 104, 92)),
    (4000, (146, 140, 134)),
    (6000, (176, 174, 172)),
)
LIGHT = (-0.5, 0.5, 0.7071)  # where the light comes from: the north-west, half way up the sky (east, north, up)


def tile_name(lat: int, lon: int) -> str:
    return f"{lat:+03d}{lon:+04d}"


def tile_folder(lat: int, lon: int) -> str:
    return tile_name(lat // 10 * 10, lon // 10 * 10)


def dsf_heights(data: bytes) -> np.ndarray:
    """The raster of heights in an unpacked DSF, in metres, the first row the southern edge."""
    if data[:8] != b"XPLNEDSF":
        raise ValueError("not a DSF file")
    names: list[bytes] = []
    rasters: list[tuple[tuple, int, int]] = []  # (shape, where its data is, how long)

    def atoms(start: int, stop: int) -> Iterator:
        at = start
        while at + 8 <= stop:
            ident, size = struct.unpack_from("<4sI", data, at)
            if size < 8 or at + size > stop:
                raise ValueError("an atom that does not fit the file")
            yield ident[::-1], at + 8, at + size
            at += size

    shape = None
    for ident, start, stop in atoms(12, len(data) - 16):
        if ident == b"DEFN":
            for inner, inner_start, inner_stop in atoms(start, stop):
                if inner == b"DEMN":
                    names = data[inner_start:inner_stop].split(b"\0")
        elif ident == b"DEMS":
            for inner, inner_start, inner_stop in atoms(start, stop):
                if inner == b"DEMI":
                    shape = struct.unpack_from("<BBHIIff", data, inner_start)
                elif inner == b"DEMD" and shape is not None:
                    rasters.append((shape, inner_start, inner_stop - inner_start))
                    shape = None
    wanted = names.index(b"elevation") if b"elevation" in names else 0
    if wanted >= len(rasters):
        raise ValueError("no raster of heights")
    (_, bytes_each, flags, width, height, scale, offset), where, length = rasters[wanted]
    kinds = {(0, 4): "<f4", (1, 1): "i1", (1, 2): "<i2", (1, 4): "<i4", (2, 1): "u1", (2, 2): "<u2", (2, 4): "<u4"}
    kind = kinds.get((flags & 3, bytes_each))
    if kind is None or width < 2 or height < 2 or width * height * bytes_each > length:
        raise ValueError("a raster of heights in a shape that is not known")
    grid = np.frombuffer(data, dtype=kind, count=width * height, offset=where).reshape(height, width)
    if scale not in (0.0, 1.0) or offset != 0.0:
        grid = grid.astype(np.float32) * (scale or 1.0) + offset
    return grid


def reduced(grid: np.ndarray, posts: int = KEPT) -> np.ndarray:
    """The heights at `posts` evenly spaced posts along each side, as 16-bit metres."""
    rows = np.round(np.linspace(0, grid.shape[0] - 1, posts)).astype(int)
    columns = np.round(np.linspace(0, grid.shape[1] - 1, posts)).astype(int)
    return np.clip(np.round(grid[np.ix_(rows, columns)]), -32000, 32000).astype("<i2")


def filled(rings: list[list[tuple[float, float]]], size: int) -> np.ndarray:
    """Which of the size by size pixels of a picture of a tile are inside the rings: each of (north, east), from 0
    at the south-west corner of the tile to 1 at its north-east. A pixel inside an even number of rings is
    outside (a ring inside another is an island). The first row of the picture is the northern edge."""
    starts, ends, from_x, to_x = [], [], [], []
    for ring in rings:
        if len(ring) < 3:
            continue
        points = np.asarray(ring, dtype=np.float64)
        ys = (1.0 - points[:, 0]) * size  # down from the northern edge, in pixels
        xs = points[:, 1] * size
        starts.append(ys)
        ends.append(np.roll(ys, -1))
        from_x.append(xs)
        to_x.append(np.roll(xs, -1))
    if not starts:
        return np.zeros((size, size), dtype=bool)
    a, b, xa, xb = (np.concatenate(parts) for parts in (starts, ends, from_x, to_x))
    sloped = a != b
    a, b, xa, xb = a[sloped], b[sloped], xa[sloped], xb[sloped]
    # Every edge, at every row whose middle it crosses, flips the pixels to the east of the crossing.
    first = np.clip(np.ceil(np.minimum(a, b) - 0.5), 0, size).astype(np.int64)
    last = np.clip(np.ceil(np.maximum(a, b) - 0.5), 0, size).astype(np.int64)
    count = np.maximum(last - first, 0)
    total = int(count.sum())
    edge = np.repeat(np.arange(len(a)), count)
    rows = first[edge] + np.arange(total) - (np.cumsum(count) - count)[edge]
    crossing = xa[edge] + (rows + 0.5 - a[edge]) * (xb[edge] - xa[edge]) / (b[edge] - a[edge])
    columns = np.clip(np.ceil(crossing - 0.5), 0, size).astype(np.int64)
    flips = np.bincount(rows * (size + 1) + columns, minlength=size * (size + 1)).reshape(size, size + 1)
    return (np.cumsum(flips, axis=1)[:, :size] % 2).astype(bool)


def shaded(grid: np.ndarray, lat: float, size: int, water: np.ndarray | None = None) -> np.ndarray:
    """The picture of one tile, size by size pixels of red, green, blue and opacity, the first row the northern
    edge: the land coloured by height and lit from the north-west, water left clear."""
    posts = grid.shape[0]
    at = (np.arange(size) + 0.5) / size * (posts - 1)
    low = np.clip(np.floor(at).astype(int), 0, posts - 2)
    part = (at - low).astype(np.float32)
    heights = grid.astype(np.float32)
    along = heights[:, low] * (1 - part) + heights[:, low + 1] * part  # between the posts, west to east
    rows = low[::-1]  # the picture's first row is the north
    parts = part[::-1][:, None]
    high = along[rows] * (1 - parts) + along[rows + 1] * parts

    # The slope of the ground, from one pixel to the next. A pixel is wider than the ground is steep when the
    # map is far out, so the heights are stretched for the light: more, the more ground a pixel covers.
    east_m = M_PER_DEGREE * max(np.cos(np.radians(lat)), 0.05) / size
    north_m = M_PER_DEGREE / size
    stretch = float(np.clip(north_m / 45.0, 2.0, 14.0))
    d_north, d_east = np.gradient(high)  # along the rows (southwards), along the columns (eastwards)
    slope_east = d_east / east_m * stretch
    slope_north = -d_north / north_m * stretch
    length = np.sqrt(slope_east**2 + slope_north**2 + 1.0)
    light = (-slope_east * LIGHT[0] - slope_north * LIGHT[1] + LIGHT[2]) / length
    lit = np.clip(0.42 + 0.82 * light, 0.35, 1.5)[..., None]  # level ground is 1.0

    steps = np.array([step for step, _ in RAMP], dtype=np.float32)
    colours = np.array([colour for _, colour in RAMP], dtype=np.float32)
    colour = np.stack([np.interp(high, steps, colours[:, channel]) for channel in range(3)], axis=-1)
    picture = np.empty((size, size, 4), dtype=np.uint8)
    picture[..., :3] = np.clip(colour * lit, 0, 255).astype(np.uint8)
    picture[..., 3] = 255
    if water is not None:
        picture[water] = 0
    return picture


def png(picture: np.ndarray) -> bytes:
    """A picture of red, green, blue and opacity as a PNG file."""
    height, width = picture.shape[:2]
    rows = np.zeros((height, width * 4 + 1), dtype=np.uint8)  # each row starts with its filter: none
    rows[:, 1:] = picture.reshape(height, width * 4)

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(rows.tobytes(), 6)) + chunk(b"IEND", b"")


class Terrain:
    """The heights of the tiles of this X-Plane, read when first asked for and kept."""

    def __init__(self, xplane_root: Path | None, cache: Path = CACHE) -> None:
        self.root, self.cache = xplane_root, cache
        self._grids: OrderedDict[tuple[int, int], np.ndarray | None] = OrderedDict()
        self._lock = threading.Lock()
        self._folders: list[Path] | None = None
        self._written = 0

    def folders(self) -> list[Path]:
        """The scenery packs that hold the ground: the global scenery first, then any other with tiles."""
        if self._folders is None:
            found = []
            base = self.root / "Global Scenery" if self.root else None
            if base is not None and base.is_dir():
                packs = [pack for pack in sorted(base.iterdir()) if (pack / "Earth nav data").is_dir()]
                packs = [pack for pack in packs if "airports" not in pack.name.lower()]  # those hold no ground
                found = sorted(packs, key=lambda pack: "global scenery" not in pack.name.lower())
            self._folders = [pack / "Earth nav data" for pack in found]
        return self._folders

    def source(self, lat: int, lon: int) -> Path | None:
        for folder in self.folders():
            path = folder / tile_folder(lat, lon) / f"{tile_name(lat, lon)}.dsf"
            if path.is_file():
                return path
        return None

    def grid(self, lat: int, lon: int) -> np.ndarray | None:
        """The heights of one tile, or None where the scenery has none (the open sea, or not installed)."""
        key = (lat, lon)
        with self._lock:
            if key in self._grids:
                self._grids.move_to_end(key)
                return self._grids[key]
        grid = self._read(lat, lon)
        with self._lock:
            self._grids[key] = grid
            while len(self._grids) > IN_MEMORY:
                self._grids.popitem(last=False)
        return grid

    def _read(self, lat: int, lon: int) -> np.ndarray | None:
        path = self.source(lat, lon)
        if path is None:
            return None
        try:
            about = path.stat()
            stamp = f"{path}:{about.st_size}:{int(about.st_mtime)}".encode()
        except OSError:
            return None
        kept = self.cache / f"{tile_name(lat, lon)}.bin"
        try:
            saved = kept.read_bytes()
            length = struct.unpack_from("<H", saved, len(FORMAT))[0]
            start = len(FORMAT) + 2
            if saved[: len(FORMAT)] == FORMAT and saved[start : start + length] == stamp:
                grid = np.frombuffer(zlib.decompress(saved[start + length :]), dtype="<i2")
                if grid.size == KEPT * KEPT:
                    return grid.reshape(KEPT, KEPT)
        except (OSError, struct.error, zlib.error, ValueError):
            pass  # not kept yet, or kept by another version, or for a tile that has since changed
        try:
            grid = reduced(dsf_heights(sevenzip.unpack(path)))
        except (OSError, ValueError, struct.error, IndexError, MemoryError):
            return None  # a tile this cannot read: no picture there, and the map goes on without
        try:
            self.cache.mkdir(parents=True, exist_ok=True)
            # allowed(write): one cut short is read as none, and made again
            kept.write_bytes(FORMAT + struct.pack("<H", len(stamp)) + stamp + zlib.compress(grid.tobytes(), 6))
            self._written += 1
            if self._written % 50 == 1:
                self._tidy()
        except OSError:
            pass  # kept in memory all the same
        return grid

    def _tidy(self) -> None:
        """The kept files are for speed, and a flight round the world would leave thousands: only the newest stay."""
        files = sorted(self.cache.glob("*.bin"), key=lambda path: path.stat().st_mtime)
        for path in files[: max(len(files) - MOST_KEPT, 0)]:
            path.unlink(missing_ok=True)

    def picture(self, lat: int, lon: int, size: int, water: list | None = None) -> bytes | None:
        """One tile's picture as a PNG, `size` pixels a side, or None where there are no heights. `water`: the
        polygons of water in the tile, each a list of rings of (lat, lon); those pixels are left clear."""
        grid = self.grid(lat, lon)
        if grid is None:
            return None
        size = min(SIZES, key=lambda one: (one < size, abs(one - size)))  # the next size up, or the largest
        mask = None
        if water:  # all of it in one go: the map draws it as one shape too
            mask = filled([[(a - lat, b - lon) for a, b in ring] for rings in water for ring in rings], size)
        return png(shaded(grid, lat + 0.5, size, mask))
