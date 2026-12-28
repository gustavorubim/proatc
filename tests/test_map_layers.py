"""What the traffic map draws under the aircraft: the ground, water, borders and airspace, all from X-Plane's
own files. Every file here is made up in the test: a scenery tile a few posts wide, a shapefile of one lake."""

import base64
import json
import lzma
import os
import struct
import threading
import time
import zlib
from types import SimpleNamespace

import numpy as np
import pytest

from proatc import config as config_module
from proatc import realtraffic, sevenzip, terrain
from proatc.airspace import Airspace, AirspaceIndex
from proatc.config import Config
from proatc.mapdata import (
    MOST_TILES,
    MapData,
    MapWorker,
    flat,
    line_jobs,
    nothing,
    parse_borders,
    shapefile_polygons,
    stretches,
    thinned,
    tile_jobs,
)
from proatc.server import REMOTE_COMMANDS, AppServer, build_state
from tests.test_realism import APRON
from tests.test_traffic_view import a_session, answer, record

from .whole_app import PATIENCE_S

# ---- a 7z archive, as X-Plane packs a scenery tile -------------------------------------------------------------


def number(value: int) -> bytes:
    """A number the long way round in 7z's own writing: a first byte of ones, then eight bytes."""
    return b"\xff" + struct.pack("<Q", value)


def packed(data: bytes) -> tuple[bytes, bytes]:
    """(the data packed with LZMA, the five bytes that say how)."""
    how = {"id": lzma.FILTER_LZMA1, "lc": 3, "lp": 0, "pb": 2, "dict_size": 1 << 16}
    return lzma.compress(data, format=lzma.FORMAT_RAW, filters=[how]), bytes([(2 * 5 + 0) * 9 + 3]) + struct.pack("<I", 1 << 16)


def streams(start: int, stream: bytes, properties: bytes, plain: bytes, method: bytes = sevenzip.LZMA1, count: int = 1) -> bytes:
    """A streams-info block for one stream packed with one coder."""
    return (
        bytes([sevenzip.PACK_INFO]) + number(start) + number(count) + bytes([sevenzip.SIZE]) + number(len(stream))
        + bytes([sevenzip.END, sevenzip.UNPACK_INFO, sevenzip.FOLDER]) + number(1) + b"\0" + number(1)
        + bytes([0x20 | len(method)]) + method + number(len(properties)) + properties
        + bytes([sevenzip.UNPACK_SIZE]) + number(len(plain))
        + bytes([sevenzip.CRC, 1]) + struct.pack("<I", zlib.crc32(plain)) + bytes([sevenzip.END])
    )  # fmt: skip


def archive(plain: bytes, pack_header: bool = False, **how) -> bytes:
    stream, properties = packed(plain)
    header = (
        bytes([sevenzip.HEADER, sevenzip.MAIN_STREAMS]) + streams(0, stream, properties, plain, **how) + bytes([sevenzip.END])
    )
    body = stream
    if pack_header:
        small, small_properties = packed(header)
        body += small
        header = bytes([sevenzip.ENCODED]) + streams(len(stream), small, small_properties, header)
    start = struct.pack("<QQI", len(body), len(header), zlib.crc32(header))
    return sevenzip.MAGIC + b"\0\4" + struct.pack("<I", zlib.crc32(start)) + start + body + header


@pytest.mark.parametrize("pack_header", [False, True])
def test_a_one_file_archive_is_unpacked_whether_or_not_its_header_is_packed_too(tmp_path, pack_header):
    plain = bytes(range(256)) * 300
    path = tmp_path / "tile.dsf"
    path.write_bytes(archive(plain, pack_header))
    assert sevenzip.unpack(path) == plain


def test_an_archive_this_reader_was_not_made_for_is_refused_not_guessed_at(tmp_path):
    plain = b"heights " * 500
    good = archive(plain)
    path = tmp_path / "tile.dsf"
    for bad in (
        b"",
        b"not an archive at all, though long enough to hold a header of one",
        good[:40],  # cut short
        good[:-30],
        archive(plain, method=b"\x21"),  # packed another way (LZMA2)
        archive(plain, count=2),  # more than one stream
        good.replace(struct.pack("<I", zlib.crc32(plain)), b"\0\0\0\0"),  # not what the header says it holds
        good[:32] + bytes(len(good) - 32),
    ):
        path.write_bytes(bad)
        with pytest.raises(sevenzip.Unreadable):
            sevenzip.unpack(path)


# ---- a scenery tile --------------------------------------------------------------------------------------------


def atom(name: bytes, body: bytes) -> bytes:
    return name[::-1] + struct.pack("<I", len(body) + 8) + body


def raster(heights: np.ndarray, kind: str = "<i2", flags: int = 5, scale: float = 1.0, offset: float = 0.0) -> bytes:
    rows, columns = heights.shape
    shape = struct.pack("<BBHIIff", 1, np.dtype(kind).itemsize, flags, columns, rows, scale, offset)
    return atom(b"DEMI", shape) + atom(b"DEMD", heights.astype(kind).tobytes())


def dsf(rasters: bytes, names: bytes = b"sea_level\0elevation\0") -> bytes:
    return b"XPLNEDSF" + struct.pack("<i", 1) + atom(b"HEAD", b"sim/west\0-2\0") + atom(b"DEFN", atom(b"DEMN", names)) + atom(b"DEMS", rasters) + bytes(16)  # fmt: skip


HILL = np.array([[0, 0, 0, 0, 0], [0, 100, 200, 100, 0], [0, 200, 400, 200, 0], [0, 100, 200, 100, 0], [0, 0, 0, 0, 900]])
SEA = np.zeros((5, 5))


def test_the_heights_are_the_raster_named_elevation_whichever_comes_first():
    assert np.array_equal(terrain.dsf_heights(dsf(raster(SEA) + raster(HILL))), HILL)
    assert np.array_equal(terrain.dsf_heights(dsf(raster(HILL) + raster(SEA), b"elevation\0sea_level\0")), HILL)
    assert np.array_equal(terrain.dsf_heights(dsf(raster(HILL), b"")), HILL)  # unnamed: the first
    scaled = terrain.dsf_heights(dsf(raster(SEA) + raster(HILL // 100, "<u2", flags=2, scale=100.0, offset=5.0)))
    assert scaled[2, 2] == 405.0 and scaled[4, 4] == 905.0  # the raster's own scale and offset
    assert terrain.dsf_heights(dsf(raster(SEA) + raster(HILL, "<f4", flags=0)))[2, 2] == 400.0


def test_a_file_that_is_not_a_tile_with_heights_is_refused():
    for bad in (
        b"XPLNEAPT" + bytes(40),
        dsf(b""),  # no rasters
        dsf(raster(SEA)),  # named, but not there
        dsf(raster(SEA) + raster(HILL, "<i2", flags=3)),  # a kind of number that is not known
        b"XPLNEDSF" + struct.pack("<i", 1) + b"SMED" + struct.pack("<I", 9000) + bytes(40),  # an atom past the end
    ):
        with pytest.raises((ValueError, IndexError)):
            terrain.dsf_heights(bad)


def test_heights_are_kept_at_fewer_posts_and_as_small_numbers():
    kept = terrain.reduced(HILL.astype(np.float32) + 0.4, posts=3)
    assert kept.dtype == np.dtype("<i2") and kept.tolist() == [[0, 0, 0], [0, 400, 0], [0, 0, 900]]
    assert terrain.reduced(np.full((4, 4), 1e9), posts=2).max() == 32000


def test_tiles_are_named_by_their_south_west_corner_and_filed_by_tens():
    assert terrain.tile_name(53, -2) == "+53-002" and terrain.tile_folder(53, -2) == "+50-010"
    assert terrain.tile_name(-34, 151) == "-34+151" and terrain.tile_folder(-34, 151) == "-40+150"
    assert terrain.tile_name(0, 0) == "+00+000" and terrain.tile_folder(-1, -1) == "-10-010"


def test_water_is_marked_pixel_by_pixel_north_at_the_top_and_islands_left_out():
    lake = [(0.25, 0.25), (0.25, 0.75), (0.75, 0.75), (0.75, 0.25)]  # (north, east) of the south-west corner
    mask = terrain.filled([lake], 8)
    assert mask.shape == (8, 8) and mask[2:6, 2:6].all() and mask.sum() == 16
    island = [(0.375, 0.375), (0.375, 0.625), (0.625, 0.625), (0.625, 0.375)]
    assert terrain.filled([lake, island], 8).sum() == 12 and not terrain.filled([lake, island], 8)[3:5, 3:5].any()
    north = terrain.filled([[(0.5, 0.0), (0.5, 1.0), (1.0, 1.0), (1.0, 0.0)]], 8)
    assert north[:4].all() and not north[4:].any()  # the northern half is the first rows
    beyond = terrain.filled([[(-1.0, -1.0), (-1.0, 0.5), (2.0, 0.5), (2.0, -1.0)]], 8)
    assert beyond[:, :4].all() and not beyond[:, 4:].any()  # cut at the edges of the tile
    assert not terrain.filled([], 8).any() and not terrain.filled([[(0.1, 0.1), (0.9, 0.9)]], 8).any()
    two = terrain.filled([lake, [(0.0, 0.875), (0.0, 1.0), (0.125, 1.0), (0.125, 0.875)]], 8)
    assert two.sum() == 17 and two[7, 7]  # two lakes in one go


def test_the_picture_is_coloured_by_height_lit_from_the_north_west_and_clear_over_water():
    level = terrain.shaded(np.zeros((9, 9), dtype="<i2"), 53.5, 64)
    assert level.shape == (64, 64, 4) and level.dtype == np.uint8
    assert (level[..., 3] == 255).all() and len({tuple(pixel) for pixel in level.reshape(-1, 4).tolist()}) == 1
    high = terrain.shaded(np.full((9, 9), 3000, dtype="<i2"), 53.5, 64)
    assert high[0, 0, :3].sum() > level[0, 0, :3].sum()  # high ground is lighter
    rising_east = np.tile(np.arange(9) * 300, (9, 1)).astype("<i2")
    facing_west = terrain.shaded(rising_east, 53.5, 64)
    facing_east = terrain.shaded(rising_east[:, ::-1].copy(), 53.5, 64)
    assert facing_west[32, 8:56, :3].mean() > facing_east[32, 8:56, :3].mean()  # the light comes from the west
    rising_north = rising_east.T.copy()  # the first row of heights is the south
    assert terrain.shaded(rising_north, 53.5, 64)[8:56, 32, :3].mean() < terrain.shaded(rising_north[::-1].copy(), 53.5, 64)[8:56, 32, :3].mean()  # fmt: skip
    water = np.zeros((64, 64), dtype=bool)
    water[:10] = True
    wet = terrain.shaded(np.zeros((9, 9), dtype="<i2"), 53.5, 64, water)
    assert (wet[:10] == 0).all() and (wet[10:, :, 3] == 255).all()


def test_a_picture_is_written_as_a_png_a_browser_can_read():
    picture = np.arange(4 * 3 * 4, dtype=np.uint8).reshape(3, 4, 4)
    data = terrain.png(picture)
    assert data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR" and data[-8:-4] == b"IEND"
    assert struct.unpack(">IIBB", data[16:26]) == (4, 3, 8, 6)  # wide, high, eight bits, with opacity
    length = struct.unpack(">I", data[33:37])[0]
    assert data[37:41] == b"IDAT"
    rows = np.frombuffer(zlib.decompress(data[41 : 41 + length]), dtype=np.uint8).reshape(3, 17)
    assert (rows[:, 0] == 0).all() and np.array_equal(rows[:, 1:].reshape(3, 4, 4), picture)
    for at in (8, 33):  # every chunk carries a checksum of its name and body
        size = struct.unpack(">I", data[at : at + 4])[0]
        assert struct.unpack(">I", data[at + 8 + size : at + 12 + size])[0] == zlib.crc32(data[at + 4 : at + 8 + size])


# ---- a made-up X-Plane with one tile of ground, one of water and a border ------------------------------------


def shapefile(*shapes) -> bytes:
    """An ESRI shapefile: each shape (kind, rings of (lat, lon)); kind 5 is a polygon."""
    out = bytes(100)
    for index, (kind, rings) in enumerate(shapes):
        points = [point for ring in rings for point in ring]
        starts, at = [], 0
        for ring in rings:
            starts.append(at)
            at += len(ring)
        body = struct.pack("<i", kind)
        if kind == 1:
            body += struct.pack("<dd", points[0][1], points[0][0])
        elif kind != 0:
            body += struct.pack("<4d", 0, 0, 0, 0) + struct.pack("<ii", len(rings), len(points))
            body += struct.pack(f"<{len(starts)}i", *starts) + b"".join(struct.pack("<dd", lon, lat) for lat, lon in points)
        out += struct.pack(">ii", index + 1, len(body) // 2) + body
    return out


LAKE = [(53.25, -1.75), (53.25, -1.25), (53.75, -1.25), (53.75, -1.75), (53.25, -1.75)]
ISLAND = [(53.4, -1.6), (53.4, -1.4), (53.6, -1.4), (53.6, -1.6), (53.4, -1.6)]
BORDERS = """
* made up
AC BRDR
AN  North   Land
DP 54:30:00 N 010:00:00 W
DP 54:30:00 N 003:00:00 W
DP 54:30:00 N 001:30:00 W
DP 54:30:00 N 000:15:00 E
DP 54:30:00 N 008:00:00 E
AC BRDR
AN Far Land
DP 10:00:00 S 100:00:00 E
DP 11:00:00 S 101:00:00 E
AC D
AN NOT A BORDER
DP 53:00:00 N 002:00:00 W
DP 53:00:00 N 001:00:00 W
AC BRDR
AN Date Line Land
DP 60:00:00 N 179:00:00 E
DP 60:30:00 N 179:30:00 E
DP 61:00:00 N 179:30:00 W
DP 61:30:00 N 179:00:00 W
AC BRDR
AN One Point
DP 53:00:00 N 002:00:00 W
""".splitlines()


def an_xplane(tmp_path):
    root = tmp_path / "X-Plane"
    ground = root / "Global Scenery" / "X-Plane 12 Global Scenery" / "Earth nav data" / "+50-010"
    ground.mkdir(parents=True)
    (ground / "+53-002.dsf").write_bytes(archive(dsf(raster(SEA) + raster(HILL)), pack_header=True))
    (ground / "+54-002.dsf").write_bytes(b"not a tile")
    (root / "Global Scenery" / "Global Airports" / "Earth nav data").mkdir(parents=True)  # holds no ground
    (root / "Global Scenery" / "A Custom Mesh" / "Earth nav data" / "+50-010").mkdir(parents=True)
    (root / "Global Scenery" / "A Custom Mesh" / "Earth nav data" / "+50-010" / "+55-002.dsf").write_bytes(
        archive(dsf(raster(HILL), b""))
    )
    water = root / "Resources" / "map data" / "water" / "+50-010"
    water.mkdir(parents=True)
    (water / "+53-002.shp").write_bytes(
        shapefile((0, []), (1, [[(53.5, -1.5)]]), (5, [LAKE, ISLAND]), (5, [[(53.1, -1.9), (53.1, -1.8)]]))
    )
    (water / "+54-002.shp").write_bytes(b"cut short")
    (water / "+55-002.shp").write_bytes(shapefile())
    borders = root / "Resources" / "default data" / "airspaces"
    borders.mkdir(parents=True)
    (borders / "borders.txt").write_text("\n".join(BORDERS), encoding="utf-8")
    return root


def zone(name: str, kind: str, lat: float, lon: float, half: float = 0.2) -> Airspace:
    corners = [(lat - half, lon - half), (lat - half, lon + half), (lat + half, lon + half), (lat + half, lon - half)]
    return Airspace(kind, name, 0.0, 2500.0, False, corners)


def test_the_heights_of_a_tile_are_unpacked_once_and_kept(tmp_path, monkeypatch):
    root, kept = an_xplane(tmp_path), tmp_path / "kept"
    ground = terrain.Terrain(root, kept)
    assert [folder.parent.name for folder in ground.folders()] == ["X-Plane 12 Global Scenery", "A Custom Mesh"]
    grid = ground.grid(53, -2)
    assert grid.shape == (terrain.KEPT, terrain.KEPT) and grid.dtype == np.dtype("<i2")
    assert grid[0, 0] == 0 and grid[300, 300] == 400 and grid[-1, -1] == 900  # the first row is the south
    assert (kept / "+53-002.bin").is_file() and ground.grid(55, -2)[300, 300] == 400  # from the other scenery pack
    assert ground.grid(54, -2) is None and ground.grid(10, 10) is None  # not a tile; no scenery there
    assert not (kept / "+54-002.bin").exists()

    def never(path):
        raise AssertionError("unpacked again")

    monkeypatch.setattr(sevenzip, "unpack", never)
    assert ground.grid(53, -2) is grid  # from memory
    again = terrain.Terrain(root, kept)
    assert np.array_equal(again.grid(53, -2), grid)  # from the kept file, by a later run
    source = ground.source(53, -2)
    source.write_bytes(source.read_bytes() + b"\0")  # the scenery was updated: what was kept is of another file
    monkeypatch.setattr(sevenzip, "unpack", lambda path: (_ for _ in ()).throw(sevenzip.Unreadable("changed")))
    assert terrain.Terrain(root, kept).grid(53, -2) is None
    (kept / "+55-002.bin").write_bytes(b"something else")  # not a kept file: read from the scenery again
    monkeypatch.undo()
    assert terrain.Terrain(root, kept).grid(55, -2)[300, 300] == 400


def test_only_so_many_tiles_are_held_in_memory(tmp_path, monkeypatch):
    monkeypatch.setattr(terrain, "IN_MEMORY", 2)
    ground = terrain.Terrain(an_xplane(tmp_path), tmp_path / "kept")
    for lat, lon in ((53, -2), (10, 10), (55, -2), (53, -2)):
        ground.grid(lat, lon)
    assert list(ground._grids) == [(55, -2), (53, -2)]


def test_only_so_many_tiles_are_kept_on_disk_the_newest(tmp_path, monkeypatch):
    monkeypatch.setattr(terrain, "MOST_KEPT", 3)
    kept = tmp_path / "kept"
    kept.mkdir()
    for age, name in enumerate(("+01+001", "+02+002", "+03+003", "+04+004")):
        (kept / f"{name}.bin").write_bytes(b"kept earlier")
        os.utime(kept / f"{name}.bin", (1000 + age, 1000 + age))
    (kept / "notes.txt").write_text("not a tile")
    terrain.Terrain(an_xplane(tmp_path), kept).grid(53, -2)
    assert sorted(path.name for path in kept.iterdir()) == ["+03+003.bin", "+04+004.bin", "+53-002.bin", "notes.txt"]


def test_a_tile_has_a_picture_only_where_there_is_scenery(tmp_path):
    ground = terrain.Terrain(an_xplane(tmp_path), tmp_path / "kept")
    picture = ground.picture(53, -2, 64, [[LAKE, ISLAND]])
    assert picture[:8] == b"\x89PNG\r\n\x1a\n" and struct.unpack(">II", picture[16:24]) == (64, 64)
    assert struct.unpack(">II", ground.picture(53, -2, 100)[16:24]) == (128, 128)  # the next size up
    assert struct.unpack(">II", ground.picture(53, -2, 5000)[16:24]) == (512, 512)  # or the largest
    assert ground.picture(10, 10, 64) is None and ground.picture(54, -2, 64) is None
    nowhere = terrain.Terrain(None, tmp_path / "kept")
    assert nowhere.folders() == [] and nowhere.picture(53, -2, 64) is None
    assert terrain.Terrain(tmp_path / "no such folder", tmp_path / "kept").folders() == []


def test_a_shapefile_gives_its_polygons_and_nothing_else():
    assert shapefile_polygons(shapefile((0, []), (1, [[(53.5, -1.5)]]), (5, [LAKE, ISLAND]), (15, [LAKE]))) == [
        [LAKE, ISLAND],
        [LAKE],
    ]
    assert shapefile_polygons(shapefile()) == [] and shapefile_polygons(b"") == []
    whole = shapefile((5, [LAKE]), (5, [ISLAND]))
    assert shapefile_polygons(whole[:-20]) == [[LAKE]]  # cut short: what is whole
    assert shapefile_polygons(shapefile((5, [LAKE[:2]]))) == []  # two points are no polygon


def test_lines_are_thinned_to_what_a_screen_can_show_and_rounded():
    line = [(0.0, 0.0), (0.001, 0.0), (0.002, 0.0), (0.5, 0.0), (0.5005, 0.0), (1.0, 0.0)]
    assert thinned(line, 0.01) == [(0.0, 0.0), (0.5, 0.0), (1.0, 0.0)]  # the ends are kept
    assert thinned(line, 0) == line and thinned(line[:2], 5) == line[:2]
    ring = [(0.0, 0.0), (0.0, 0.001), (0.001, 0.001), (0.001, 0.0), (0.0, 0.0)]
    assert thinned(ring, 0.5, closed=True) == ring  # never less than a shape
    assert flat([(53.123456, -1.987654), (1.0, 2.0)]) == [53.1235, -1.9877, 1.0, 2.0]


def test_borders_are_read_from_the_file_and_split_at_the_date_line():
    found = parse_borders(BORDERS)
    assert [one.name for one in found] == ["North Land", "Far Land", "Date Line Land", "Date Line Land"]
    assert found[0].points[1] == (54.5, -3.0) and found[0].box == (54.5, 54.5, -10.0, 8.0)
    assert found[1].points == [(-10.0, 100.0), (-11.0, 101.0)]
    assert [len(one.points) for one in found[2:]] == [2, 2]  # not one line drawn round the world


def test_only_the_part_of_a_line_that_reaches_into_the_box_is_sent():
    line = [(0.0, lon) for lon in range(-10, 11)]
    assert stretches(line, -1, 1, -2.5, 2.5) == [[(0.0, lon) for lon in range(-3, 4)]]  # and a point either side
    there_and_back = line + [(5.0, 10.0)] + [(0.5, lon) for lon in range(10, -11, -1)]
    assert [len(run) for run in stretches(there_and_back, -1, 1, -2.5, 2.5)] == [7, 7]
    assert stretches([(0.0, -50.0), (0.0, 50.0)], -1, 1, -2, 2) == [[(0.0, -50.0), (0.0, 50.0)]]  # passes right through
    assert stretches(line, 20, 30, -2, 2) == [] and stretches([(0.0, 0.0)], -1, 1, -1, 1) == []


def test_the_map_is_offered_only_the_layers_this_x_plane_can_supply(tmp_path):
    root = an_xplane(tmp_path)
    spaces = AirspaceIndex([zone("TESTFIELD CTR", "CTR", 53.5, -1.5)])
    assert MapData(root, spaces, terrain.Terrain(root, tmp_path / "kept")).has() == {"terrain": True, "water": True, "borders": True, "airspace": True}  # fmt: skip
    for nothing_there in (None, tmp_path / "empty"):
        bare = MapData(nothing_there, AirspaceIndex(), terrain.Terrain(nothing_there, tmp_path / "kept"))
        assert bare.has() == {"terrain": False, "water": False, "borders": False, "airspace": False}
        assert bare.water(53, -2) == [] and bare.borders() == []
        assert bare.tile(53, -2, 64, True, True) == {"type": "map_tile", "lat": 53, "lon": -2, "size": 64, "terrain": True, "image": None, "water": []}  # fmt: skip
        assert bare.lines(53, -2, 54, -1, True, True)["borders"] == []


def test_a_tile_is_its_picture_of_the_ground_and_its_water(tmp_path):
    root = an_xplane(tmp_path)
    data = MapData(root, None, terrain.Terrain(root, tmp_path / "kept"))
    tile = data.tile(53, -2, 64, True, True)
    assert {key: tile[key] for key in ("type", "lat", "lon", "size", "terrain")} == {"type": "map_tile", "lat": 53, "lon": -2, "size": 64, "terrain": True}  # fmt: skip
    assert tile["image"].startswith("data:image/png;base64,")
    picture = base64.b64decode(tile["image"].split(",")[1])
    assert picture[:8] == b"\x89PNG\r\n\x1a\n" and json.dumps(tile)  # as it is sent
    assert tile["water"] == [[flat(LAKE), flat(ISLAND)]]  # latitudes and longitudes in turn
    assert data.tile(53, -2, 100, True, False)["size"] == 128 and data.tile(53, -2, 64, True, False)["water"] is None
    only_water = data.tile(53, -2, 64, False, True)
    assert only_water["image"] is None and only_water["terrain"] is False and only_water["water"] == tile["water"]
    sea = data.tile(40, -30, 64, True, True)  # no file of water: open sea
    assert sea["water"] == "sea" and sea["image"] is None
    assert data.tile(54, -2, 64, True, True)["water"] == []  # a file that cannot be read: no water, not all water
    assert data.tile(55, -2, 64, True, True)["water"] == [] and data.tile(55, -2, 64, True, True)["image"]
    assert data.tile(90, 0, 64, True, True)["water"] == []  # past the pole: nothing


def test_the_water_is_clear_in_the_picture_of_the_ground(tmp_path):
    root = an_xplane(tmp_path)
    ground = terrain.Terrain(root, tmp_path / "kept")
    picture = ground.picture(53, -2, 64, [[LAKE, ISLAND]])
    length = struct.unpack(">I", picture[33:37])[0]
    pixels = np.frombuffer(zlib.decompress(picture[41 : 41 + length]), dtype=np.uint8).reshape(64, 257)[:, 1:].reshape(64, 64, 4)
    assert pixels[20, 20, 3] == 0 and pixels[32, 32, 3] == 255 and pixels[4, 4, 3] == 255  # lake, island, shore


def test_the_lines_sent_are_those_that_reach_into_the_view(tmp_path):
    root = an_xplane(tmp_path)
    spaces = AirspaceIndex([
        zone("TESTFIELD CTR", "CTR", 53.5, -1.5),
        zone("BIG CITY", "B", 53.6, -1.4, half=0.9),
        zone("DANGER", "Q", 53.5, -1.5),  # not outlined
        zone("ELSEWHERE", "D", 20.0, 20.0),
    ])  # fmt: skip
    data = MapData(root, spaces, terrain.Terrain(root, tmp_path / "kept"))
    lines = data.lines(53.0, -2.0, 55.0, -1.0, True, True)
    assert lines["type"] == "map_lines" and lines["box"] == [53.0, -2.0, 55.0, -1.0] and json.dumps(lines)
    assert lines["borders"] == [
        {"name": "North Land", "points": [54.5, -3.0, 54.5, -1.5, 54.5, 0.25]}
    ]  # with a point either side
    assert [(space["name"], space["kind"]) for space in lines["airspace"]] == [("Big City", "B"), ("Testfield Ctr", "CTR")]
    assert lines["airspace"][1] == {"kind": "CTR", "name": "Testfield Ctr", "floor_ft": 0, "ceiling_ft": 2500, "points": [53.3, -1.7, 53.3, -1.3, 53.7, -1.3, 53.7, -1.7]}  # fmt: skip
    only = data.lines(53.0, -2.0, 55.0, -1.0, False, True)
    assert only["borders"] is None and len(only["airspace"]) == 2
    assert data.lines(53.0, -2.0, 55.0, -1.0, True, False)["airspace"] is None
    assert data.lines(-12.0, 99.0, -9.0, 102.0, True, True) == {"type": "map_lines", "box": [-12.0, 99.0, -9.0, 102.0], "borders": [{"name": "Far Land", "points": [-10.0, 100.0, -11.0, 101.0]}], "airspace": []}  # fmt: skip
    assert data.lines(0.0, 0.0, 1.0, 1.0, True, True)["borders"] == []
    wide = data.lines(-80.0, -170.0, 80.0, 170.0, True, False)  # more than is ever shown: cut down, not refused
    assert wide["box"] == [-80.0, -170.0, -20.0, -110.0]
    assert (
        MapData(root, None, terrain.Terrain(root, tmp_path / "kept")).lines(53.0, -2.0, 55.0, -1.0, False, True)["airspace"]
        is None
    )


def test_what_the_map_asks_for_is_checked_before_any_of_it_is_made():
    asked = {"cmd": "map_tiles", "tiles": [[53, -2], [54, -2]], "size": 256, "terrain": True, "water": False}
    assert tile_jobs(asked) == [("tile", 53, -2, 256, True, False), ("tile", 54, -2, 256, True, False)]
    assert tile_jobs({**asked, "terrain": False}) == []  # neither layer wanted
    assert tile_jobs({**asked, "size": "large"})[0][3] == 256 and tile_jobs({**asked, "size": True})[0][3] == 256
    odd = [[53, -2], [90, 0], [0, 180], [53.5, -2], ["53", "-2"], [53], [53, -2, 1], None, [True, False], [-90, -180]]
    assert tile_jobs({**asked, "tiles": odd}) == [("tile", 53, -2, 256, True, False), ("tile", -90, -180, 256, True, False)]
    assert len(tile_jobs({**asked, "tiles": [[lat, lon] for lat in range(20) for lon in range(20)]})) == MOST_TILES
    assert tile_jobs({**asked, "tiles": None}) == [] and tile_jobs({"cmd": "map_tiles"}) == []
    box = {"cmd": "map_lines", "box": [53, -2.5, 54.5, 0], "borders": True, "airspace": False}
    assert line_jobs(box) == [("lines", 53.0, -2.5, 54.5, 0.0, True, False)]
    assert line_jobs({**box, "borders": False}) == []
    for bad in ([53, -2.5, 54.5], [53, -2.5, 54.5, "0"], [53, -2.5, float("nan"), 0], [53, -2.5, float("inf"), 0],
                [95, -2.5, 96, 0], [53, -400, 54, 0], [True, 0, 1, 1], "53,-2,54,0", None):  # fmt: skip
        assert line_jobs({**box, "box": bad}) == []


def test_a_request_that_cannot_be_made_is_answered_with_nothing_so_it_is_not_asked_for_again():
    assert nothing(("tile", 53, -2, 256, True, True)) == {"type": "map_tile", "lat": 53, "lon": -2, "size": 256, "terrain": True, "image": None, "water": []}  # fmt: skip
    assert nothing(("tile", 53, -2, 256, True, False))["water"] is None
    assert nothing(("lines", 53.0, -2.0, 54.0, -1.0, True, False)) == {"type": "map_lines", "box": [53.0, -2.0, 54.0, -1.0], "borders": [], "airspace": None}  # fmt: skip


# ---- answering the map, away from the radio ------------------------------------------------------------------


class SlowData:
    """Stands for the map's data: makes a tile only when let, and says which it made."""

    def __init__(self):
        self.go, self.started, self.made = threading.Semaphore(0), threading.Semaphore(0), []

    def tile(self, lat, lon, size, terrain, water):
        self.started.release()
        assert self.go.acquire(timeout=5)
        if lat == 13:
            raise RuntimeError("an unlucky tile")
        self.made.append((lat, lon))
        return {"type": "map_tile", "lat": lat, "lon": lon}

    def lines(self, *box):
        self.made.append(box)
        return {"type": "map_lines", "box": list(box[:4])}


def until(done, seconds: float = PATIENCE_S) -> bool:
    limit = time.monotonic() + seconds
    while not done() and time.monotonic() < limit:
        time.sleep(0.005)
    return done()


def jobs(*tiles):
    return [("tile", lat, lon, 64, True, True) for lat, lon in tiles]


def test_a_new_request_from_a_window_replaces_what_it_was_still_waiting_for():
    worker, data, window, got = MapWorker(), SlowData(), object(), []
    worker.ask(window, "map_tiles", jobs((1, 1), (2, 2), (3, 3)), data, got.append)
    assert data.started.acquire(timeout=5)  # the first is being made
    worker.ask(window, "map_tiles", jobs((7, 7), (8, 8)), data, got.append)  # the map has moved on
    for _ in range(3):
        data.go.release()
    assert until(lambda: len(got) == 3 and worker.idle())
    assert [(tile["lat"], tile["lon"]) for tile in got] == [(1, 1), (7, 7), (8, 8)]
    worker.ask(window, "map_tiles", [], data, got.append)  # nothing wanted: nothing waits
    assert worker.idle()


def test_every_window_gets_its_turn_and_tiles_do_not_hold_up_the_lines():
    worker, data, got = MapWorker(), SlowData(), []
    desk, phone = object(), object()
    worker.ask(desk, "map_tiles", jobs((1, 1), (2, 2), (3, 3)), data, lambda tile: got.append(("desk", tile["type"])))
    assert data.started.acquire(timeout=5)
    worker.ask(phone, "map_tiles", jobs((5, 5)), data, lambda tile: got.append(("phone", tile["type"])))
    worker.ask(
        desk, "map_lines", [("lines", 1.0, 1.0, 2.0, 2.0, True, True)], data, lambda lines: got.append(("desk", lines["type"]))
    )
    for _ in range(4):
        data.go.release()
    assert until(lambda: len(got) == 5)
    assert got[:4] == [("desk", "map_tile"), ("desk", "map_tile"), ("phone", "map_tile"), ("desk", "map_lines")]


def test_a_window_that_has_closed_or_stopped_reading_is_owed_nothing():
    worker, data, got = MapWorker(), SlowData(), []
    gone, deaf = object(), object()
    worker.ask(gone, "map_tiles", jobs((1, 1), (2, 2), (3, 3)), data, got.append)
    assert data.started.acquire(timeout=5)
    worker.forget(gone)
    assert worker.idle()
    data.go.release()
    assert until(lambda: len(got) == 1) and data.made == [(1, 1)]  # the one under way, and no more

    def refuse(tile) -> bool:
        got.append(tile)
        return False

    worker.ask(deaf, "map_tiles", jobs((4, 4), (5, 5), (6, 6)), data, refuse)
    data.go.release()
    assert until(lambda: len(got) == 2 and worker.idle())
    assert data.made == [(1, 1), (4, 4)]


def test_a_tile_that_cannot_be_made_does_not_end_the_map():
    worker, data, got = MapWorker(), SlowData(), []

    def broken(tile):
        got.append(tile)
        if tile["lat"] == 2:
            raise OSError("the window went away while it was written to")

    worker.ask(object(), "map_tiles", jobs((13, 0), (1, 1)), data, got.append)
    assert data.started.acquire(timeout=5)  # the unlucky one is under way before the other window asks
    worker.ask(object(), "map_tiles", jobs((2, 2), (3, 3)), data, broken)
    for _ in range(4):
        data.go.release()
    assert until(lambda: len(got) == 3 and worker.idle())
    assert got[0] == nothing(("tile", 13, 0, 64, True, True))  # answered, with nothing in it
    assert [(tile["lat"]) for tile in got] == [13, 1, 2] and worker._thread.is_alive()


# ---- the app ----------------------------------------------------------------------------------------------------


class Window:
    """Stands for a connected window: keeps what it is sent."""

    def __init__(self, app, reads: bool = True):
        self.got, self.reads = [], reads
        with app.lock:
            app.clients.add(self)
            app._outbox[self] = self

    def put(self, text: str) -> bool:
        self.got.append(json.loads(text))
        return self.reads

    def end(self) -> None:
        pass


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "PROJECT_DIR", tmp_path)
    monkeypatch.setattr("proatc.server.PROJECT_DIR", tmp_path)
    root = an_xplane(tmp_path)
    made = AppServer(Config(), 0, "token")
    made.session.db, made.session.engine = SimpleNamespace(xplane_root=root), SimpleNamespace(airspace=AirspaceIndex([zone("TESTFIELD CTR", "CTR", 53.5, -1.5)]))  # fmt: skip
    made.session.map_data = MapData(root, made.session.engine.airspace, terrain.Terrain(root, tmp_path / "kept"))
    return made


TILES = {"cmd": "map_tiles", "tiles": [[53, -2], [40, -30]], "size": 64, "terrain": True, "water": True}
LINES = {"cmd": "map_lines", "box": [53, -2, 55, -1], "borders": True, "airspace": True}


def test_the_map_is_answered_only_in_the_window_that_asked(app):
    desk, other = Window(app), Window(app)
    app._command(TILES, connection=desk)
    assert app._map.idle() and desk.got == []  # not before the sim's data is read
    app.session.ready = True
    app._command(TILES, connection=desk)
    app._command(LINES, connection=desk)
    assert until(lambda: len(desk.got) == 3)
    tiles = [event for event in desk.got if event["type"] == "map_tile"]
    assert [(tile["lat"], tile["lon"]) for tile in tiles] == [(53, -2), (40, -30)]
    assert tiles[0]["image"].startswith("data:image/png;base64,") and tiles[1]["water"] == "sea"
    lines = next(event for event in desk.got if event["type"] == "map_lines")
    assert lines["borders"][0]["name"] == "North Land" and lines["airspace"][0]["name"] == "Testfield Ctr"
    assert other.got == []  # megabytes of pictures: to the map that wants them, and nobody else
    assert not [event for event in app.backlog if str(event.get("type", "")).startswith("map_")]  # nor to a window opened later


def test_a_map_command_nobody_can_be_answered_is_dropped(app):
    app.session.ready = True
    app._command(TILES)  # from no window
    app._command({"cmd": "map_tiles", "tiles": "everything"}, connection=Window(app))
    app._command({"cmd": "map_lines", "box": [0, 0]}, connection=Window(app))
    assert app._map.idle()


def test_a_window_that_closes_is_owed_no_more_tiles(app):
    app.session.ready = True
    held = threading.Event()
    real = app.session.map_data.tile
    app.session.map_data.tile = lambda *asked: held.wait(5) and real(*asked)
    desk = Window(app)
    app._command({**TILES, "tiles": [[53, -2], [55, -2], [40, -30]]}, connection=desk)
    assert until(lambda: len(app._map._waiting.get((desk, "map_tiles"), ([None] * 3,))[0]) == 2)  # the first under way
    with app.lock:
        app._unregister(desk)
    assert app._map.idle()
    held.set()
    assert not until(lambda: len(desk.got) > 0, 0.3)  # and the one under way has nowhere to go


def test_a_paired_device_may_ask_for_the_map_too(app, monkeypatch):
    assert {"map_tiles", "map_lines"} <= REMOTE_COMMANDS
    app.session.ready = True
    phone = Window(app)
    with app.lock:
        app.remote_clients.add(phone)
        app._device_of[phone], app._expires[phone] = "device-a", time.time() + 3600
    monkeypatch.setattr(app, "_still_paired", lambda connection: True)
    app._command(LINES, remote=True, connection=phone)
    assert until(lambda: len(phone.got) == 1) and phone.got[0]["type"] == "map_lines"


def test_the_traffic_map_is_told_which_layers_there_are(tmp_path, monkeypatch):
    feed = realtraffic.RealTraffic(fetch=lambda *_: answer(record("abc001", APRON[0] + 0.05, APRON[1] + 0.1)), clock=lambda: 0.0)
    session, db, _ = a_session(tmp_path, monkeypatch, feed)
    assert build_state(session, db)["traffic"]["layers"] == {
        "terrain": False,
        "water": False,
        "borders": False,
        "airspace": False,
        "route": False,  # no flight plan: tests/test_route_map.py
    }
    root = an_xplane(tmp_path)
    session.map_data = MapData(
        root, AirspaceIndex([zone("TESTFIELD CTR", "CTR", 53.5, -1.5)]), terrain.Terrain(root, tmp_path / "kept")
    )
    files = {"terrain": True, "water": True, "borders": True, "airspace": True}
    assert build_state(session, db)["traffic"]["layers"] == {**files, "route": False}
    assert json.dumps(build_state(session, db)["traffic"]["layers"])
