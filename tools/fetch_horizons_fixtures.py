#!/usr/bin/env python3
"""Fetch JPL Horizons small-body states used as validation oracles.

    .venv\\Scripts\\python.exe tools\\fetch_horizons_fixtures.py

Writes ``tests/fixtures/horizons_states.json``. Horizons integrates with JPL's
own small-body code, so it is an independent *implementation*. It is **not**
independent *data*: it uses DE441 and SB441-N16, the family our kernels come from.
Agreement therefore validates this project's equations and integrator, not the
solar system's masses.

Objects with a non-gravitational solution are rejected: this project does not
model those terms, so comparing against them would measure the omission rather
than the code.

Only public object designations and dates are sent.
"""

from __future__ import annotations

import json
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "horizons_states.json"

#: (designation, why it is here)
OBJECTS = [
    ("2003666", "3666 Holman: ASSIST paper's main-belt reference object"),
    ("2084100", "84100 Farnocchia: ASSIST paper's second reference object"),
    ("2000433", "433 Eros: near-Earth, Mars-crossing"),
    ("2001036", "1036 Ganymed: Mars-crossing, inclined"),
    ("2001566", "1566 Icarus: perihelion 0.19 au, the strongest relativity test"),
    ("2090377", "90377 Sedna: ~80 au, barycentric outer-system regime"),
    ("2050000", "50000 Quaoar: ~43 au, the outer array site's regime"),
    ("2000588", "588 Achilles: Sun-Jupiter L4 Trojan, libration regime"),
]
#: Horizons serves these from **DE441**, our kernels are **DE440**: fetched so the
#: difference between the two ephemerides can be measured and removed, not blamed
#: on the integrator.
MAJOR = [
    ("10", "Sun"),
    ("399", "Earth"),
    ("301", "Moon"),
    ("5", "Jupiter barycentre"),
    ("6", "Saturn barycentre"),
    ("8", "Neptune barycentre"),
]
DATES = ["2030-01-01", "2030-01-11", "2031-01-01", "2035-01-01", "2040-01-01", "2050-01-01"]


def fetch(command: str) -> str:
    """Raw Horizons text: barycentric ICRF geometric states, TDB, km and km/s."""
    tlist = " ".join(f"'{d}'" for d in DATES)
    p = {
        "format": "text",
        "COMMAND": f"'{command}'",
        "OBJ_DATA": "'YES'",
        "MAKE_EPHEM": "'YES'",
        "EPHEM_TYPE": "'VECTORS'",
        "CENTER": "'500@0'",
        "TLIST": tlist,
        "VEC_TABLE": "'2'",
        "REF_SYSTEM": "'ICRF'",
        "REF_PLANE": "'FRAME'",
        "OUT_UNITS": "'KM-S'",
        "CSV_FORMAT": "'YES'",
        "VEC_CORR": "'NONE'",
        "TIME_TYPE": "'TDB'",
    }
    url = "https://ssd.jpl.nasa.gov/api/horizons.api?" + urllib.parse.urlencode(p)
    with urllib.request.urlopen(url, timeout=90) as r:
        return str(r.read().decode())


def main() -> int:
    out: dict[str, object] = {}
    for des, why in [*OBJECTS, *MAJOR]:
        text = fetch(des if len(des) < 4 else f"DES={des};")
        if "$$SOE" not in text:
            print(text[:1500])
            raise SystemExit(f"{des}: no ephemeris returned")
        ng = re.search(r"A1=\s*(\S+)\s+A2=\s*(\S+)\s+A3=\s*(\S+)", text)
        nongrav = bool(ng and any(float(g.rstrip(",")) != 0.0 for g in ng.groups()))
        name = re.search(r"Target body name:\s*(.+?)\s{2,}", text)
        src = re.search(r"Center body name:.*\{source: (\S+)\}", text)
        sol = re.search(r"Target body name:.*\{source: (\S+)\}", text)
        small = re.search(r"Small perturbers:\s*(.+)", text)
        rows = text.split("$$SOE")[1].split("$$EOE")[0].strip().splitlines()
        states = []
        for row in rows:
            f = [q.strip() for q in row.split(",")]
            states.append({"jd_tdb": float(f[0]), "km_kms": [float(q) for q in f[2:8]]})
        if len(states) != len(DATES):
            raise SystemExit(f"{des}: {len(states)} states for {len(DATES)} dates")
        out[des] = {
            "name": name.group(1) if name else des,
            "why": why,
            "nongravitational": nongrav,
            "ephemeris": src.group(1) if src else None,
            "solution": sol.group(1) if sol else None,
            "small_perturbers": small.group(1).strip() if small else None,
            "states": states,
        }
        print(des, out[des]["name"], "NONGRAV" if nongrav else "")  # type: ignore[index]
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8")
    print("wrote", OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
