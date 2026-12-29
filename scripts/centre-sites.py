"""Write src/proatc/centresites.py from the FAA's list of its centres' radio sites.

    python scripts/centre-sites.py AFF.zip

AFF.zip ("ARTCC Facilities") is in the 28 Day NASR Subscription on faa.gov, data of the United States government and free
to use. A centre's frequencies change a few times a year: read a new edition before a release now and then.
"""

import collections
import re
import sys
import zipfile
from pathlib import Path

LEVELS = {"LOW": "L", "HIGH": "H", "LOW/HIGH": "LH", "ULTRA-HIGH": "U"}
GUARD = 121500
HEAD = '''"""Where the radio sites of the United States' centres are, the frequencies of each, and the airspace they are for.

Written by scripts/centre-sites.py from the FAA's NASR subscription, edition of {edition}. Do not edit.
One site a line: centre, latitude, longitude, and its frequencies in kHz with L (low airspace), H (high) or U (ultra high).
"""

SITES = """
{rows}
"""
'''


def degrees(text: str) -> float:
    value, minutes, seconds, side = re.fullmatch(r"(\d+)-(\d+)-([\d.]+)([NSEW])", text).groups()
    return round((int(value) + int(minutes) / 60 + float(seconds) / 3600) * (-1 if side in "SW" else 1), 2)


def main() -> None:
    lines = zipfile.ZipFile(sys.argv[1]).read("AFF.txt").decode("latin1").splitlines()
    places, edition = {}, ""
    icao = {line[4:8]: line.rstrip()[-4:] for line in lines if line.startswith("AFF1") and line.rstrip()[-4:].isalpha()}
    for line in lines:
        at = re.findall(r"\d+-\d+-[\d.]+[NSEW]", line)
        if line.startswith("AFF1") and len(at) == 2 and line[4:8] in icao:
            places[line[4:8], line[48:78], line[128:133]] = (icao[line[4:8]], degrees(at[0]), degrees(at[1]))
            edition = line[133:143]
    found = collections.defaultdict(set)
    for line in lines:
        place = places.get((line[4:8], line[8:38], line[38:43])) if line.startswith("AFF3") else None
        khz = round(float(line[43:51]) * 1000) if place else 0
        khz += 5 if khz % 50 == 20 else 0  # "135.32" is 135.325
        if 118000 <= khz < 137000 and khz != GUARD:
            found[place].add(f"{khz}{LEVELS[line[51:61].strip()]}")
    rows = [f"{facility} {lat} {lon} {' '.join(sorted(khz))}" for (facility, lat, lon), khz in sorted(found.items())]
    out = Path(__file__).parents[1] / "src" / "proatc" / "centresites.py"
    out.write_text(HEAD.format(edition=edition, rows="\n".join(rows)), encoding="utf-8", newline="\n")
    print(f"{len(rows)} sites, {sum(len(khz) for khz in found.values())} frequencies, edition of {edition}")


if __name__ == "__main__":
    main()
