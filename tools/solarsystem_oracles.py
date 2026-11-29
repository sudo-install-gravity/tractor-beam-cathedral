#!/usr/bin/env python3
"""Cross-check gwtb.solarsystem against NAIF CSPICE and REBOUND/IAS15.

Two steps, because the oracles live in their own environment (``.venv_oracles``)
so that their dependencies cannot move the project's pinned ones:

    .venv\\Scripts\\python.exe tools\\solarsystem_oracles.py dump
    .venv_oracles\\Scripts\\python.exe tools\\solarsystem_oracles.py check

``check`` writes ``docs/solarsystem/oracles.json`` and exits non-zero on any miss.

  CSPICE   same kernel, NAIF's own C evaluator: checks our Chebyshev reader,
           units, body chains, time convention, and the GM table.
  REBOUND  same initial conditions, independent integrator (IAS15, 15th order):
           checks our DOP853 marching and Newtonian N-body sum.

Basilisk was the first choice and is **not** here: Windows Smart App Control
blocks its unsigned DLLs on this host (CodeIntegrity event 3077, 2026-11-23).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
DUMP = ROOT / "data" / "kernels_full" / "oracle_dump.json"
OUT = ROOT / "docs" / "solarsystem" / "oracles.json"
KERNELS = ROOT / "data" / "kernels"


def dump() -> int:
    from gwtb.solarsystem.ephemeris import Ephemeris
    from gwtb.solarsystem.propagation import propagate_nbody

    eph = Ephemeris()
    rng = np.random.default_rng(20261123)
    ts = np.sort(rng.uniform(eph.t_min + 1.0, eph.t_max - 1.0, 400))
    states = [eph.states(float(t)) for t in ts]
    t0 = float(ts[0])
    s = eph.states(t0)
    epochs = t0 + np.array([100.0, 1000.0, 3652.5]) * 86400.0
    p, _ = propagate_nbody(t0, s.position, s.velocity, s.gm, epochs, relativity=False)
    DUMP.parent.mkdir(parents=True, exist_ok=True)
    DUMP.write_text(
        json.dumps(
            {
                "names": eph.names,
                "gm": eph.gm.tolist(),
                "t": ts.tolist(),
                "pos": [q.position.tolist() for q in states],
                "vel": [q.velocity.tolist() for q in states],
                "nbody_epochs": epochs.tolist(),
                "nbody_pos": p.tolist(),
            }
        ),
        encoding="utf-8",
    )
    print("wrote", DUMP)
    return 0


def check() -> int:
    import rebound
    import spiceypy as sp

    d = json.loads(DUMP.read_text(encoding="utf-8"))
    for k in ("de440_2029_2060.bsp", "sb441n16_2029_2060.bsp", "gm_de440.tpc"):
        sp.furnsh(str(KERNELS / k))
    major = {"sun": 10, "mercury": 1, "venus": 2, "earth": 399, "moon": 301, "mars": 4}
    major |= {"jupiter": 5, "saturn": 6, "uranus": 7, "neptune": 8, "pluto": 9}
    ids = [major[n] if n in major else 2000000 + int(n.split("_")[1]) for n in d["names"]]
    pos, vel = np.array(d["pos"]), np.array(d["vel"])
    dp = np.zeros(len(ids))
    dv = np.zeros(len(ids))
    for k, t in enumerate(d["t"]):
        for i, b in enumerate(ids):
            st = np.array(sp.spkgeo(b, t, "J2000", 0)[0]) * 1.0e3
            dp[i] = max(dp[i], float(np.linalg.norm(pos[k, i] - st[:3])))
            dv[i] = max(dv[i], float(np.linalg.norm(vel[k, i] - st[3:])))
    gm = np.array([float(sp.bodvrd(str(b), "GM", 1)[1][0]) * 1e9 for b in ids])
    gm_rel = float(np.max(np.abs(gm / np.array(d["gm"]) - 1.0)))

    sim = rebound.Simulation()
    sim.G = 1.0
    sim.integrator = "ias15"
    # AU / day units: IAS15's adaptive controller is scale-sensitive only through
    # relative accuracy, but FP64 ranges stay comfortable.
    au, day = 1.495978707e11, 86400.0
    t0 = d["t"][0]
    for i in range(len(ids)):
        x, v = pos[0, i] / au, vel[0, i] * day / au
        sim.add(m=d["gm"][i] * day**2 / au**3, x=x[0], y=x[1], z=x[2], vx=v[0], vy=v[1], vz=v[2])
    reb = []
    for te, ours in zip(d["nbody_epochs"], d["nbody_pos"], strict=True):
        sim.integrate((te - t0) / day)
        theirs = np.array([[p.x, p.y, p.z] for p in sim.particles]) * au
        err = np.linalg.norm(theirs - np.array(ours), axis=1)
        i = int(np.argmax(err))
        reb.append(
            {
                "days": (te - t0) / day,
                "max_difference_m": float(err[i]),
                "worst_body": d["names"][i],
                "max_difference_excluding_moon_m": float(
                    np.delete(err, d["names"].index("moon")).max()
                ),
            }
        )
    res = {
        "spice": {
            "toolkit": sp.tkvrsn("TOOLKIT"),
            "epochs": len(d["t"]),
            "bodies": len(ids),
            "max_position_difference_m": float(dp.max()),
            "max_velocity_difference_m_s": float(dv.max()),
            "worst_body": d["names"][int(np.argmax(dp))],
            "max_gm_relative_difference": gm_rel,
        },
        "rebound": {"version": rebound.__version__, "integrator": "ias15", "epochs": reb},
    }
    ok = dp.max() < 5e-3 and gm_rel < 1e-15 and reb[-1]["max_difference_m"] < 100.0
    res["verdict"] = "AGREE" if ok else "DISAGREE"
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(res, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(res, indent=1))
    return 0 if ok else 1


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in ("dump", "check"):
        raise SystemExit("usage: solarsystem_oracles.py dump|check")
    sys.exit(dump() if sys.argv[1] == "dump" else check())
