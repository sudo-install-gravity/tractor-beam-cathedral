"""JPL DE440 planetary ephemeris and DE441 asteroid perturbers, in SI.

Positions come from JPL's numerically integrated, observation-fitted DE440,
read from SPK type-2 (Chebyshev) kernels. Nothing here is an analytic
approximation to planetary motion: this module is a *reader*, and its oracle is
NAIF's own CSPICE toolkit evaluated on the same kernel
(``tools/solarsystem_oracles.py``).

Conventions, binding on all of ``gwtb.solarsystem``:

- **Frame:** ICRF axes, origin at the solar-system barycentre.
- **Time:** TDB seconds past J2000.0 (JD 2451545.0 TDB).
- **Units:** SI. Kernels store km and km/s; conversion happens here and nowhere else.

⚠️ **FP64 quantises TDB seconds at 1.2e-7 s at these dates** (``np.spacing(9e8)``).
At Earth's 30 km/s that is 3.6 mm of position, harmless for orbits; at a 1 MHz
drive it is **0.12 of a wave cycle**. Absolute epochs from this module must
therefore never be differenced to form a wave phase: use the differential path
lengths of :mod:`gwtb.solarsystem.engagement`.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from numba import njit
from numpy.typing import NDArray

#: Seconds per day, exact.
DAY_S = 86400.0
#: JD of the J2000.0 epoch, TDB.
J2000_JD = 2451545.0

#: Massive bodies in storage order: (name, NAIF id whose GM applies, SPK chain).
#: For Mars and beyond the GM and position are those of the *system barycentre*.
MAJOR_BODIES: tuple[tuple[str, int, tuple[tuple[int, int], ...]], ...] = (
    ("sun", 10, ((0, 10),)),
    ("mercury", 1, ((0, 1),)),
    ("venus", 2, ((0, 2),)),
    ("earth", 399, ((0, 3), (3, 399))),
    ("moon", 301, ((0, 3), (3, 301))),
    ("mars", 4, ((0, 4),)),
    ("jupiter", 5, ((0, 5),)),
    ("saturn", 6, ((0, 6),)),
    ("uranus", 7, ((0, 7),)),
    ("neptune", 8, ((0, 8),)),
    ("pluto", 9, ((0, 9),)),
)

#: The 16 perturbing asteroids of JPL's SB441-N16 set (NAIF ids).
ASTEROID_IDS: tuple[int, ...] = tuple(
    2000000 + n for n in (1, 2, 3, 4, 7, 10, 15, 16, 31, 52, 65, 87, 88, 107, 511, 704)
)

N_MAJOR = len(MAJOR_BODIES)

# --- Extended-body constants, transcribed from the DE440 kernel's own header ---
# (comment area of de440s.bsp, "ASTRO-VALUES"; read 2026-11-23 with jplephem).
#: Sun: reference radius (ASUN), m, and J2 (J2SUN).
R_SUN = 6.96e8
J2_SUN = 2.1961391516529825e-07
#: Earth: reference radius (RE), m, and zonal harmonics J2E, J3E, J4E.
R_EARTH = 6.3781366e6
J2_EARTH = 1.08262539e-03
J3_EARTH = -2.53241e-06
J4_EARTH = -1.619898e-06
#: Solar spin pole (RA, dec), degrees, rotation rate (deg/day) and polar moment
#: factor C/(M R^2): Park et al., AJ 161:105 (2021), text at eqs. 37-39.
#: NOT Folkner et al. (2014) Table 9, whose printed RA is wrong: docs/ERRATA.md ERR-003.
SUN_POLE_RA_DEG = 286.13
SUN_POLE_DEC_DEG = 63.87
SUN_ROTATION_DEG_PER_DAY = 14.1844
SUN_POLAR_MOMENT_FACTOR = 0.06884

_KERNEL_DIR = Path(__file__).resolve().parents[3] / "data" / "kernels"


class EphemerisRangeError(ValueError):
    """A requested epoch lies outside the loaded kernels.

    Source: this project's own guard, eq. n/a (a governance class, not a physics result)
    """


def kernel_dir() -> Path:
    """Directory holding the JPL kernels (``GWTB_KERNEL_DIR`` overrides).

    Source: this project's own path convention, eq. n/a (plumbing)
    """
    return Path(os.environ.get("GWTB_KERNEL_DIR", str(_KERNEL_DIR)))


def jd_tdb_to_seconds(jd: float) -> float:
    """TDB Julian date to TDB seconds past J2000.

    Source: definition of J2000.0 = JD 2451545.0 TDB, eq. n/a (unit conversion)
    """
    return (jd - J2000_JD) * DAY_S


def seconds_to_jd_tdb(t: float) -> float:
    """TDB seconds past J2000 to TDB Julian date.

    Source: definition of J2000.0 = JD 2451545.0 TDB, eq. n/a (unit conversion)
    """
    return t / DAY_S + J2000_JD


def read_gm_table(path: Path) -> dict[int, float]:
    """Parse a NAIF GM text kernel into ``{naif_id: GM [m^3/s^2]}``.

    Source: NAIF gm_de440.tpc (sources: DE440 NAVIO file, SB441-N16), eq. n/a (data table)
    """
    out: dict[int, float] = {}
    pattern = r"BODY(\d+)_GM\s*=\s*\(\s*([0-9.EeDd+-]+)\s*\)"
    for m in re.finditer(pattern, path.read_text("utf-8")):
        out[int(m.group(1))] = float(m.group(2).replace("D", "E").replace("d", "e")) * 1.0e9
    if not out:
        raise ValueError(f"no GM values parsed from {path}")
    return out


@njit(cache=True)
def _eval_segments(  # type: ignore[no-untyped-def]
    t, buf, offs, nrecs, rsizes, inits, intlens, chain, pos, vel, acc
):  # pragma: no cover - compiled
    """Fill pos/vel/acc (n_body, 3) in m, m/s, m/s^2. Returns 0, or 1 if out of range."""
    nb = chain.shape[0]
    for i in range(nb):
        for d in range(3):
            pos[i, d] = 0.0
            vel[i, d] = 0.0
            acc[i, d] = 0.0
        for leg in range(chain.shape[1]):
            s = chain[i, leg]
            if s < 0:
                continue
            x = (t - inits[s]) / intlens[s]
            k = int(np.floor(x))
            if k == nrecs[s] and x == float(nrecs[s]):
                k -= 1
            if k < 0 or k >= nrecs[s]:
                return 1
            base = offs[s] + k * rsizes[s]
            mid = buf[base]
            rad = buf[base + 1]
            u = (t - mid) / rad
            nc = (rsizes[s] - 2) // 3
            for d in range(3):
                # Forward Chebyshev recurrences for T, T', T''.
                cb = base + 2 + d * nc
                t0, t1 = 1.0, u
                d0, d1 = 0.0, 1.0
                e0, e1 = 0.0, 0.0
                p = buf[cb] + (buf[cb + 1] * u if nc > 1 else 0.0)
                v = buf[cb + 1] if nc > 1 else 0.0
                a = 0.0
                for n in range(2, nc):
                    t2 = 2.0 * u * t1 - t0
                    d2 = 2.0 * t1 + 2.0 * u * d1 - d0
                    e2 = 4.0 * d1 + 2.0 * u * e1 - e0
                    c = buf[cb + n]
                    p += c * t2
                    v += c * d2
                    a += c * e2
                    t0, t1, d0, d1, e0, e1 = t1, t2, d1, d2, e1, e2
                pos[i, d] += p * 1.0e3
                vel[i, d] += v / rad * 1.0e3
                acc[i, d] += a / (rad * rad) * 1.0e3
    return 0


@dataclass(frozen=True)
class BodyStates:
    """Barycentric states of every modelled body at one epoch.

    Source: JPL DE440 (Park et al., AJ 161:105, 2021) and SB441-N16 kernels, eq. n/a (data)

    Attributes
    ----------
    position, velocity
        Shape ``(N, 3)``, m and m/s. Major bodies first, then asteroids.
    gm
        Shape ``(N,)``, m^3/s^2.
    names
        Body names in the same order.
    """

    position: NDArray[np.float64]
    velocity: NDArray[np.float64]
    gm: NDArray[np.float64]
    names: tuple[str, ...]


class Ephemeris:
    """DE440 + SB441-N16 reader.

    Source: JPL DE440, Park et al., AJ 161:105 (2021), eq. 1 (barycentre definition); SPK type 2

    Parameters
    ----------
    planets, asteroids
        Kernel paths. Defaults: the committed 2029-2060 excerpts.
    include_asteroids
        ``False`` omits the 16 perturbers.
    """

    def __init__(
        self,
        planets: Path | None = None,
        asteroids: Path | None = None,
        gm_kernel: Path | None = None,
        include_asteroids: bool = True,
    ) -> None:
        from jplephem.spk import SPK

        root = kernel_dir()
        planets = planets or root / "de440_2029_2060.bsp"
        asteroids = asteroids or root / "sb441n16_2029_2060.bsp"
        gm_table = read_gm_table(gm_kernel or root / "gm_de440.tpc")

        buf: list[NDArray[np.float64]] = []
        offs: list[int] = []
        nrecs: list[int] = []
        rsizes: list[int] = []
        inits: list[float] = []
        intlens: list[float] = []
        lo, hi = -np.inf, np.inf
        index: dict[tuple[int, int], int] = {}
        total = 0

        def _load(path: Path) -> None:
            nonlocal total, lo, hi
            with SPK.open(str(path)) as kernel:
                for seg in kernel.segments:
                    if seg.target in (199, 299):  # zero-offset planet centres
                        continue
                    if seg.data_type != 2:
                        raise ValueError(f"{path}: {seg} is SPK type {seg.data_type}, not 2")
                    if (seg.center, seg.target) in index:
                        raise ValueError(f"{path}: duplicate segment {seg.center}->{seg.target}")
                    arr = np.array(seg.daf.read_array(seg.start_i, seg.end_i), dtype=np.float64)
                    init, intlen, rsize, n = (float(q) for q in arr[-4:])
                    index[(seg.center, seg.target)] = len(offs)
                    offs.append(total)
                    nrecs.append(int(n))
                    rsizes.append(int(rsize))
                    inits.append(init)
                    intlens.append(intlen)
                    buf.append(arr[:-4])
                    total += arr.size - 4
                    lo = max(lo, (seg.start_jd - J2000_JD) * DAY_S, init)
                    hi = min(hi, (seg.end_jd - J2000_JD) * DAY_S, init + intlen * n)

        _load(planets)
        names = [b[0] for b in MAJOR_BODIES]
        gm = [gm_table[b[1]] for b in MAJOR_BODIES]
        chain = [[index[leg] for leg in b[2]] for b in MAJOR_BODIES]
        if include_asteroids:
            _load(asteroids)
            for a in ASTEROID_IDS:
                names.append(f"asteroid_{a - 2000000}")
                gm.append(gm_table[a])
                chain.append([index[(0, 10)], index[(10, a)]])

        self.names: tuple[str, ...] = tuple(names)
        self.gm: NDArray[np.float64] = np.array(gm, dtype=np.float64)
        self._chain = np.array([(ch + [-1, -1])[:2] for ch in chain], dtype=np.int64)
        self._buf = np.concatenate(buf)
        self._offs = np.array(offs, dtype=np.int64)
        self._nrecs = np.array(nrecs, dtype=np.int64)
        self._rsizes = np.array(rsizes, dtype=np.int64)
        self._inits = np.array(inits, dtype=np.float64)
        self._intlens = np.array(intlens, dtype=np.float64)
        #: Valid TDB-second range shared by every loaded segment.
        self.t_min, self.t_max = float(lo), float(hi)

    def index(self, name: str) -> int:
        """Row of a body in every state array.

        Source: this project's own storage order, eq. n/a (plumbing)
        """
        return self.names.index(name)

    def states(self, t: float) -> BodyStates:
        """Barycentric position and velocity of every body at TDB second ``t``.

        Source: SPK type-2 Chebyshev evaluation of JPL DE440 (Park et al. 2021), eq. n/a (data)

        Raises
        ------
        EphemerisRangeError
            Outside the kernels. Never extrapolates.
        """
        n = len(self.names)
        p, v, a = np.empty((n, 3)), np.empty((n, 3)), np.empty((n, 3))
        self._check(t)
        self._fill(t, p, v, a)
        return BodyStates(p, v, self.gm, self.names)

    def _check(self, t: float) -> None:
        if not (self.t_min <= t <= self.t_max):
            raise EphemerisRangeError(
                f"t = {t!r} s (JD {seconds_to_jd_tdb(t):.5f}) is outside the kernels' "
                f"[JD {seconds_to_jd_tdb(self.t_min):.5f}, {seconds_to_jd_tdb(self.t_max):.5f}]"
            )

    def _fill(
        self,
        t: float,
        p: NDArray[np.float64],
        v: NDArray[np.float64],
        a: NDArray[np.float64],
    ) -> None:
        rc = _eval_segments(
            t,
            self._buf,
            self._offs,
            self._nrecs,
            self._rsizes,
            self._inits,
            self._intlens,
            self._chain,
            p,
            v,
            a,
        )
        if rc != 0:
            raise EphemerisRangeError(f"t = {t!r} s fell outside a kernel record")


__all__ = [
    "ASTEROID_IDS",
    "DAY_S",
    "J2000_JD",
    "J2_EARTH",
    "J2_SUN",
    "J3_EARTH",
    "J4_EARTH",
    "MAJOR_BODIES",
    "N_MAJOR",
    "R_EARTH",
    "R_SUN",
    "BodyStates",
    "Ephemeris",
    "EphemerisRangeError",
    "jd_tdb_to_seconds",
    "kernel_dir",
    "read_gm_table",
    "seconds_to_jd_tdb",
]
