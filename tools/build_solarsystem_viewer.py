#!/usr/bin/env python3
"""Build the interactive viewer for the two solar-system array models.

    .venv\\Scripts\\python.exe tools\\build_solarsystem_viewer.py

Needs ``docs/solarsystem/results.json`` (run ``run_solarsystem_model.py`` first).
Writes one self-contained HTML file with no external dependencies. Every number
on screen comes from results.json or from paths propagated here by the same code;
the page's JavaScript interpolates and draws, it computes no physics beyond the
inverse-square scaling of the tabulated flux with range.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np
from run_solarsystem_model import OUTDIR, SPACING, site_path, threat_path

from gwtb.core.constants import AU
from gwtb.solarsystem.ephemeris import DAY_S, Ephemeris
from gwtb.solarsystem.sites import OBLIQUITY_J2000

BODIES = ["mercury", "venus", "earth", "mars", "jupiter", "saturn", "uranus", "neptune", "pluto"]
STEP_DAYS = 5.0


def to_ecliptic(v: np.ndarray) -> np.ndarray:
    ce, se = math.cos(OBLIQUITY_J2000), math.sin(OBLIQUITY_J2000)
    return np.array([v[0], ce * v[1] + se * v[2], -se * v[1] + ce * v[2]])


def main() -> int:
    res = json.loads((OUTDIR / "results.json").read_text(encoding="utf-8"))
    eph = Ephemeris()
    target, threat = threat_path(eph)
    paths = {s: site_path(eph, s, threat, None)[0] for s in ("l4", "outer")}
    t0, t1 = threat["t_start"], threat["t_impact"]
    n = int((t1 - t0) / (STEP_DAYS * DAY_S)) + 1
    ts = np.linspace(t0, t1, n)
    tracks: dict[str, list[float]] = {k: [] for k in [*BODIES, "target", "l4", "outer"]}
    for t in ts:
        s = eph.states(float(t))
        sun = s.position[0]
        for b in BODIES:
            tracks[b] += [
                round(float(q), 5) for q in to_ecliptic((s.position[eph.index(b)] - sun) / AU)
            ]
        for k, p in (("target", target), ("l4", paths["l4"]), ("outer", paths["outer"])):
            tracks[k] += [
                round(float(q), 5) for q in to_ecliptic((p.position(float(t)) - sun) / AU)
            ]
    slim = {
        "n": n,
        "stepDays": (t1 - t0) / DAY_S / (n - 1),
        "jd0": threat["start_jd_tdb"],
        "jd1": threat["impact_jd_tdb"],
        "tracks": tracks,
        "spacing": SPACING,
        "threat": {
            k: threat[k] for k in ("v_infinity_m_s", "required_miss_m", "start_heliocentric_au")
        },
        "gw": res["solar_system_gw_luminosity_W"],
        "sites": {
            s: {
                k: res[s][k]
                for k in ("site", "drives", "formation", "gravity_tractor_at_range", "range_au")
            }
            | {"startRange": res[s]["range_au"]["start"]}
            for s in ("l4", "outer")
        },
    }
    html = (Path(__file__).parent / "solarsystem_viewer.html").read_text(encoding="utf-8")
    if html.count("/*DATA*/null") != 1:
        raise SystemExit("template must contain exactly one /*DATA*/null placeholder")
    out = OUTDIR / "viewer.html"
    out.write_text(
        html.replace("/*DATA*/null", json.dumps(slim, separators=(",", ":"))), encoding="utf-8"
    )
    print(f"wrote {out} ({out.stat().st_size / 1e3:.0f} kB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
