"""Makes photovault/data_geo/ (city list and map outlines) from GeoNames and Natural Earth downloads.

    python tools/make_geo.py <folder with the downloads>

It only parses the downloaded files. Which ones are needed and where they come from is in photovault/data_geo/README.md."""
import gzip
import json
import os
import struct
import sys
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from photovault.core import places  # noqa: E402

NOT_A_TOWN = {"PPLX", "PPLH", "PPLQ", "PPLW", "PPLCH"}  # parts of towns, former and abandoned ones
LABEL_FROM = 30000  # people; smaller towns are found by name but not written on the map
SCALE = 100  # outline points per degree, about 1 km
# Natural Earth has the English name of many big cities (Cologne for Köln), but here it is outdated or wrong.
KEEP_NAME = {"Astana", "Prayagraj", "Gqeberha", "Kariega", "Odesa", "Ahilyanagar", "Suleja", "Winnie Mandela", "Musanze",
             "Qarabalyq", "Rostov Veliky"}


def unzip(folder, name, ext):
    with zipfile.ZipFile(os.path.join(folder, name + ".zip")) as z:
        return z.read(name + ext)


def table(data):
    """Rows of a .dbf file as dicts of text."""
    count, head, width = struct.unpack_from("<IHH", data, 4)
    fields, pos = [], 32
    while data[pos] != 13:
        fields.append((data[pos:pos + 11].split(b"\0")[0].decode("ascii"), data[pos + 16]))
        pos += 32
    for i in range(count):
        pos, row = head + i * width + 1, {}
        for name, size in fields:
            row[name] = data[pos:pos + size].decode("utf-8", "replace").strip(" \0")
            pos += size
        yield row


def shapes(data):
    """The rings of each polygon record in a .shp file."""
    pos = 100
    while pos < len(data):
        size = struct.unpack_from(">I", data, pos + 4)[0] * 2
        rec, rings = pos + 8, []
        if struct.unpack_from("<I", data, rec)[0] == 5:
            parts, points = struct.unpack_from("<II", data, rec + 36)
            starts = [*struct.unpack_from(f"<{parts}I", data, rec + 44), points]
            xy = struct.unpack_from(f"<{points * 2}d", data, rec + 44 + 4 * parts)
            rings = [[(xy[2 * i], xy[2 * i + 1]) for i in range(a, b)] for a, b in zip(starts, starts[1:])]
        yield rings
        pos += 8 + size


def pack(ring):
    """Rounded, without repeated points, each one relative to the one before: [x, y, dx, dy, ...]. Or None if too small."""
    pts = []
    for x, y in ring:
        p = (round(x * SCALE), round(y * SCALE))
        if not pts or p != pts[-1]:
            pts.append(p)
    if len(set(pts)) < 3:
        return None
    out = list(pts[0])
    for a, b in zip(pts, pts[1:]):
        out += (b[0] - a[0], b[1] - a[1])
    return out


def cities(folder):
    """[(name, region, country, lat, lon, people)], biggest first."""
    country, region = {}, {}
    with open(os.path.join(folder, "countryInfo.txt"), encoding="utf-8") as f:
        for line in f:
            p = line.split("\t")
            if not line.startswith("#") and len(p) > 4:
                country[p[0]] = p[4]
    with open(os.path.join(folder, "admin1CodesASCII.txt"), encoding="utf-8") as f:
        for line in f:
            p = line.split("\t")
            region[p[0]] = p[1]
    english = {r["GEONAMESID"].split(".")[0]: r["NAME"] for r in
               table(unzip(folder, "ne_10m_populated_places", ".dbf")) if r["NAME"] == r["NAME_EN"]}
    out = []
    for line in unzip(folder, "cities5000", ".txt").decode("utf-8").splitlines():
        p = line.split("\t")
        if p[7] in NOT_A_TOWN or p[8] not in country:
            continue
        name, other = p[1], english.get(p[0])
        if other and name not in KEEP_NAME and places.fold(other) != places.fold(name) and other in p[3].split(","):
            name = other
        out.append((name, region.get(f"{p[8]}.{p[10]}", ""), country[p[8]], float(p[4]), float(p[5]), int(p[14])))
    out.sort(key=lambda c: (-c[5], c))
    # A place that lies inside a bigger city (Islington in London) never gets its own name.
    grid, kept = places.Cities([]), []
    for c in out:
        reach = places._reach(c[5])
        big = grid.nearest(c[3], c[4])
        if big and places._km(c[3], c[4], big[0], big[1]) - big[2] < -reach:
            continue
        kept.append(c)
        box = (int(c[3] // places.CELL), int(c[4] // places.CELL))
        grid.boxes.setdefault(box, []).append((c[3], c[4], reach))
    return kept, country


def write(path, text):
    with open(path, "wb") as f:
        f.write(gzip.compress(text.encode("utf-8"), 9, mtime=0))  # no time, so the same input gives the same file
    print(f"{path}: {os.path.getsize(path):,} bytes")


def main(folder, out):
    towns, country = cities(folder)
    lines, head = [], None
    for name, region, land, lat, lon, people in sorted(towns, key=lambda c: (c[2], c[1], c[0], c[3])):
        if (region, land) != head:
            head = (region, land)
            lines.append(f"{region}\t{land}")
        lines.append(f"{name}\t{round(lat * 1000)}\t{round(lon * 1000)}\t{max(1, round(people / 1000))}")
    write(os.path.join(out, "cities.tsv.gz"), "\n".join(lines) + "\n")

    rows = list(table(unzip(folder, "ne_50m_admin_0_countries", ".dbf")))
    land = [p for rings in shapes(unzip(folder, "ne_50m_admin_0_countries", ".shp")) for r in rings if (p := pack(r))]
    lakes = [p for rings in shapes(unzip(folder, "ne_50m_lakes", ".shp")) for r in rings if (p := pack(r))]
    names = sorted(([country.get(r["ISO_A2_EH"], r["NAME"]), round(float(r["LABEL_Y"]), 2), round(float(r["LABEL_X"]), 2),
                     float(r["MIN_LABEL"])] for r in rows), key=lambda c: (c[3], c[0]))
    print(f"{len(towns):,} towns, {len(land):,} land and {len(lakes):,} lake rings with "
          f"{sum(map(len, land + lakes)) // 2:,} points")
    write(os.path.join(out, "outline.json.gz"), json.dumps({
        "scale": SCALE, "land": land, "lakes": lakes, "countries": names,
        "cities": [[c[0], round(c[3], 3), round(c[4], 3)] for c in towns if c[5] >= LABEL_FROM]},
        ensure_ascii=False, separators=(",", ":")))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1], places.DATA)
