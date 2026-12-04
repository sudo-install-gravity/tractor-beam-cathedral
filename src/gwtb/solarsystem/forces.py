"""Accelerations in the solar-system field: EIH point masses, zonal harmonics,
solar frame dragging, and the Newtonian gravity-gradient tensor.

One kernel, two uses. ``_eih_on`` computes the Einstein-Infeld-Hoffmann
acceleration of body ``i`` among ``N``. A test particle is simply a body with
``mu = 0``, so the code that moves the array and the target is *the same code*
that, run on the planets themselves, is checked against DE440
(``tests/benchmarks/test_solarsystem.py``).

Modelled: Newtonian + full EIH 1PN (beta = gamma = 1) from the Sun, Mercury to
Neptune, Pluto and the Moon; Newtonian from 16 asteroids; solar J2; Earth J2-J4
on an ICRF-aligned pole; solar Lense-Thirring. **Not** modelled: Earth tesserals
and pole precession, figures of the Moon and other planets, tides, the remaining
DE440 asteroids, Kuiper-belt masses, solar radiation pressure, outgassing,
Yarkovsky. Each has a row in the ``docs/INDEX.md`` assumption ledger.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from numba import njit
from numpy.typing import ArrayLike, NDArray

from gwtb.core.constants import c
from gwtb.core.validation import as_float64
from gwtb.solarsystem.ephemeris import (
    J2_EARTH,
    J2_SUN,
    J3_EARTH,
    J4_EARTH,
    N_MAJOR,
    R_EARTH,
    R_SUN,
    SUN_POLAR_MOMENT_FACTOR,
    SUN_POLE_DEC_DEG,
    SUN_POLE_RA_DEG,
    SUN_ROTATION_DEG_PER_DAY,
    Ephemeris,
)

_C2 = c * c


def _unit(ra_deg: float, dec_deg: float) -> NDArray[np.float64]:
    ra, dec = np.radians(ra_deg), np.radians(dec_deg)
    return np.array(
        [np.cos(dec) * np.cos(ra), np.cos(dec) * np.sin(ra), np.sin(dec)], dtype=np.float64
    )


#: Solar spin axis in ICRF.
SUN_POLE: NDArray[np.float64] = _unit(SUN_POLE_RA_DEG, SUN_POLE_DEC_DEG)
#: Earth pole, frozen at the ICRF z-axis (precession neglected; see INDEX.md §3).
EARTH_POLE: NDArray[np.float64] = np.array([0.0, 0.0, 1.0])
#: Solar rotation rate, rad/s.
_OMEGA_SUN = float(np.radians(SUN_ROTATION_DEG_PER_DAY)) / 86400.0


@njit(cache=True)
def _newtonian_all(x, mu, out):  # type: ignore[no-untyped-def]  # pragma: no cover - compiled
    n = x.shape[0]
    for i in range(n):
        ax = ay = az = 0.0
        for j in range(n):
            if j == i or mu[j] == 0.0:
                continue
            dx = x[j, 0] - x[i, 0]
            dy = x[j, 1] - x[i, 1]
            dz = x[j, 2] - x[i, 2]
            r2 = dx * dx + dy * dy + dz * dz
            f = mu[j] / (r2 * np.sqrt(r2))
            ax += f * dx
            ay += f * dy
            az += f * dz
        out[i, 0] = ax
        out[i, 1] = ay
        out[i, 2] = az


@njit(cache=True)
def _eih_on(  # type: ignore[no-untyped-def]
    i, x, v, mu, a, newt, pn, pn_sun_only
):  # pragma: no cover - compiled
    """EIH on body ``i`` from all others (beta = gamma = 1).

    ``pn_sun_only`` restricts the *outer* 1/c^2 sum to body 0, as JPL Horizons does.

    ``newt``: Newtonian sum. ``pn``: the 1/c^2 part, accumulated separately.
    """
    n = x.shape[0]
    for d in range(3):
        newt[d] = 0.0
        pn[d] = 0.0
    vi2 = v[i, 0] ** 2 + v[i, 1] ** 2 + v[i, 2] ** 2
    pot_i = 0.0
    for m in range(n):
        if m != i and mu[m] != 0.0:
            dx = x[m, 0] - x[i, 0]
            dy = x[m, 1] - x[i, 1]
            dz = x[m, 2] - x[i, 2]
            pot_i += mu[m] / np.sqrt(dx * dx + dy * dy + dz * dz)
    for j in range(n):
        if j == i or mu[j] == 0.0:
            continue
        pot_j = 0.0
        for k in range(n):
            if k != j and mu[k] != 0.0:
                dx = x[k, 0] - x[j, 0]
                dy = x[k, 1] - x[j, 1]
                dz = x[k, 2] - x[j, 2]
                pot_j += mu[k] / np.sqrt(dx * dx + dy * dy + dz * dz)
        r0 = x[j, 0] - x[i, 0]
        r1 = x[j, 1] - x[i, 1]
        r2 = x[j, 2] - x[i, 2]
        rsq = r0 * r0 + r1 * r1 + r2 * r2
        r = np.sqrt(rsq)
        f = mu[j] / (rsq * r)
        vj2 = v[j, 0] ** 2 + v[j, 1] ** 2 + v[j, 2] ** 2
        vivj = v[i, 0] * v[j, 0] + v[i, 1] * v[j, 1] + v[i, 2] * v[j, 2]
        rv = -(r0 * v[j, 0] + r1 * v[j, 1] + r2 * v[j, 2]) / r  # (r_i - r_j).v_j / r
        ra = r0 * a[j, 0] + r1 * a[j, 1] + r2 * a[j, 2]  # (r_j - r_i).a_j
        br = -4.0 * pot_i - pot_j + vi2 + 2.0 * vj2 - 4.0 * vivj - 1.5 * rv * rv + 0.5 * ra
        w = -(
            r0 * (4.0 * v[i, 0] - 3.0 * v[j, 0])
            + r1 * (4.0 * v[i, 1] - 3.0 * v[j, 1])
            + r2 * (4.0 * v[i, 2] - 3.0 * v[j, 2])
        )
        rr = (r0, r1, r2)
        for d in range(3):
            newt[d] += f * rr[d]
        if pn_sun_only and j != 0:
            continue
        for d in range(3):
            pn[d] += (
                f * rr[d] * br + f * w * (v[i, d] - v[j, d]) + 3.5 * mu[j] * a[j, d] / r
            ) / _C2


@njit(cache=True)
def _zonal(  # type: ignore[no-untyped-def]
    dx, dy, dz, gm, radius, pole, j2, j3, j4, out
):  # pragma: no cover - compiled
    """Add the zonal acceleration of a point at (dx, dy, dz) from the body centre."""
    r2 = dx * dx + dy * dy + dz * dz
    r = np.sqrt(r2)
    s = (dx * pole[0] + dy * pole[1] + dz * pole[2]) / r
    q = radius / r
    p2 = 0.5 * (3.0 * s * s - 1.0)
    d2 = 3.0 * s
    p3 = 0.5 * s * (5.0 * s * s - 3.0)
    d3 = 0.5 * (15.0 * s * s - 3.0)
    p4 = 0.125 * (35.0 * s**4 - 30.0 * s * s + 3.0)
    d4 = 0.125 * (140.0 * s**3 - 60.0 * s)
    rad = 3.0 * j2 * q**2 * p2 + 4.0 * j3 * q**3 * p3 + 5.0 * j4 * q**4 * p4
    nor = j2 * q**2 * d2 + j3 * q**3 * d3 + j4 * q**4 * d4
    g = gm / r2
    h = (dx / r, dy / r, dz / r)
    for d in range(3):
        # cos(phi) * zeta_hat = pole - sin(phi) * r_hat, so no polar singularity.
        out[d] += g * (rad * h[d] - nor * (pole[d] - s * h[d]))


@njit(cache=True)
def _lense_thirring(  # type: ignore[no-untyped-def]
    dx, dv, gm, radius, pole, cmr2, omega, out
):  # pragma: no cover - compiled
    r2 = dx[0] ** 2 + dx[1] ** 2 + dx[2] ** 2
    r = np.sqrt(r2)
    gj = cmr2 * gm * radius * radius * omega  # G * J
    jr = gj * (pole[0] * dx[0] + pole[1] * dx[1] + pole[2] * dx[2])
    k = 1.0 / (_C2 * r2 * r)  # (1 + gamma) / 2 = 1
    w0 = k * (-gj * pole[0] + 3.0 * jr * dx[0] / r2)
    w1 = k * (-gj * pole[1] + 3.0 * jr * dx[1] / r2)
    w2 = k * (-gj * pole[2] + 3.0 * jr * dx[2] / r2)
    out[0] += 2.0 * (w1 * dv[2] - w2 * dv[1])
    out[1] += 2.0 * (w2 * dv[0] - w0 * dv[2])
    out[2] += 2.0 * (w0 * dv[1] - w1 * dv[0])


@njit(cache=True)
def _particle_accel(  # type: ignore[no-untyped-def]
    xp, vp, xb, vb, mu, n_major, sun_pole, earth_pole, flags, out, grad
):  # pragma: no cover - compiled
    """Test-particle acceleration; also the Newtonian gradient if ``grad`` is 3x3.

    ``flags``: relativity, sun J2, earth zonals, Lense-Thirring, Horizons-compatible PN.
    """
    n = n_major
    x = np.empty((n + 1, 3))
    v = np.empty((n + 1, 3))
    m = np.empty(n + 1)
    for j in range(n):
        m[j] = mu[j]
        for d in range(3):
            x[j, d] = xb[j, d]
            v[j, d] = vb[j, d]
    m[n] = 0.0
    for d in range(3):
        x[n, d] = xp[d]
        v[n, d] = vp[d]
    newt = np.empty(3)
    pn = np.empty(3)
    a = np.zeros((n + 1, 3))
    if flags[0]:
        _newtonian_all(x, m, a)
    _eih_on(n, x, v, m, a, newt, pn, flags[4])
    extra = np.zeros(3)
    if flags[1]:
        _zonal(
            xp[0] - xb[0, 0],
            xp[1] - xb[0, 1],
            xp[2] - xb[0, 2],
            mu[0],
            R_SUN,
            sun_pole,
            J2_SUN,
            0.0,
            0.0,
            extra,
        )
    if flags[2]:
        _zonal(
            xp[0] - xb[3, 0],
            xp[1] - xb[3, 1],
            xp[2] - xb[3, 2],
            mu[3],
            R_EARTH,
            earth_pole,
            J2_EARTH,
            J3_EARTH,
            J4_EARTH,
            extra,
        )
    if flags[3]:
        _lense_thirring(
            xp - xb[0],
            vp - vb[0],
            mu[0],
            R_SUN,
            sun_pole,
            SUN_POLAR_MOMENT_FACTOR,
            _OMEGA_SUN,
            extra,
        )
    for j in range(n_major, xb.shape[0]):  # asteroids: Newtonian only
        d0 = xb[j, 0] - xp[0]
        d1 = xb[j, 1] - xp[1]
        d2 = xb[j, 2] - xp[2]
        r2 = d0 * d0 + d1 * d1 + d2 * d2
        f = mu[j] / (r2 * np.sqrt(r2))
        extra[0] += f * d0
        extra[1] += f * d1
        extra[2] += f * d2
    for d in range(3):
        out[d] = newt[d] + (extra[d] + (pn[d] if flags[0] else 0.0))
    if grad.shape[0] == 3:
        for p in range(3):
            for q in range(3):
                grad[p, q] = 0.0
        for j in range(xb.shape[0]):
            dd = (xb[j, 0] - xp[0], xb[j, 1] - xp[1], xb[j, 2] - xp[2])
            r2 = dd[0] ** 2 + dd[1] ** 2 + dd[2] ** 2
            f = mu[j] / (r2 * np.sqrt(r2))
            for p in range(3):
                for q in range(3):
                    grad[p, q] += 3.0 * f * dd[p] * dd[q] / r2
                grad[p, p] -= f


@njit(cache=True)
def _sun_accel(xb, vb, mu, n_major, flags, out):  # type: ignore[no-untyped-def]  # pragma: no cover
    """Acceleration of the Sun from exactly the bodies this model includes.

    Subtracted from a particle's acceleration to form the heliocentric-relative
    equation of motion, so that masses DE440 has and this model lacks (Kuiper
    belt, minor asteroids) do not move the Sun without also moving the particle.
    """
    x = xb[:n_major].copy()
    v = vb[:n_major].copy()
    m = mu[:n_major].copy()
    a = np.empty((n_major, 3))
    _newtonian_all(x, m, a)
    newt = np.empty(3)
    pn = np.empty(3)
    _eih_on(0, x, v, m, a, newt, pn, False)
    use_pn = flags[0] and not flags[4]
    for d in range(3):
        out[d] = newt[d] + (pn[d] if use_pn else 0.0)
    for j in range(n_major, xb.shape[0]):
        d0 = xb[j, 0] - xb[0, 0]
        d1 = xb[j, 1] - xb[0, 1]
        d2 = xb[j, 2] - xb[0, 2]
        r2 = d0 * d0 + d1 * d1 + d2 * d2
        f = mu[j] / (r2 * np.sqrt(r2))
        out[0] += f * d0
        out[1] += f * d1
        out[2] += f * d2


@njit(cache=True)
def _nbody_accel(x, v, mu, out, relativity):  # type: ignore[no-untyped-def]  # pragma: no cover
    n = x.shape[0]
    a = np.empty((n, 3))
    _newtonian_all(x, mu, a)
    newt = np.empty(3)
    pn = np.empty(3)
    for i in range(n):
        _eih_on(i, x, v, mu, a, newt, pn, False)
        for d in range(3):
            out[i, d] = newt[d] + (pn[d] if relativity else 0.0)


@dataclass(frozen=True)
class ForceModel:
    """Which terms of the solar-system force model are switched on.

    Source: force list of JPL DE440, Park et al., AJ 161:105 (2021), eq. 27 (EIH), eq. 28
    (harmonics), eqs. 37-39 (frame dragging)

    Attributes
    ----------
    horizons_compat
        **Validation only.** Reproduces three simplifications of JPL Horizons'
        small-body integrator: 1PN terms sourced by the Sun alone (stated by
        Holman et al. 2023, arXiv:2303.16246, below eq. 2), a Newtonian
        acceleration for the Sun, and no oblateness (the last two inferred here by
        experiment, docs/INDEX.md section 4; use with ``sun_j2`` and
        ``earth_zonals`` off, as :data:`HORIZONS_COMPAT` does).
        *Less* complete physics than the default; its purpose is to show that our
        residual against Horizons is Horizons' approximation and not a bug.
    """

    relativity: bool = True
    sun_j2: bool = True
    earth_zonals: bool = True
    lense_thirring: bool = True
    horizons_compat: bool = False

    @property
    def _flags(self) -> NDArray[np.bool_]:
        return np.array(
            [
                self.relativity,
                self.sun_j2,
                self.earth_zonals,
                self.lense_thirring,
                self.horizons_compat,
            ],
            dtype=np.bool_,
        )


NEWTONIAN = ForceModel(False, False, False, False)
#: See :class:`ForceModel`. Validation only.
HORIZONS_COMPAT = ForceModel(True, False, False, False, horizons_compat=True)


def acceleration(
    eph: Ephemeris,
    t: float,
    position: ArrayLike,
    velocity: ArrayLike,
    model: ForceModel | None = None,
) -> NDArray[np.float64]:
    """Barycentric coordinate acceleration of a test particle.

    Source: Folkner et al., IPN PR 42-196 (2014), eq. 27 (EIH, beta = gamma = 1) and eq. 28
    (zonal part); Park et al., AJ 161:105 (2021), eqs. 37-39 (Lense-Thirring)

    The EIH form was read at source in two places that agree term by term:
    Folkner eq. 27 and the LaTeX of Holman et al. (2023), arXiv:2303.16246, eq. 2
    (Park eq. 27 is the same equation). Source accelerations on the right-hand
    side are Newtonian, which Folkner states is accurate to O(c^-2).

    Eq. 28 gives the acceleration of the *extended* body; the particle's is that
    times ``-M_ext/M_particle`` (Newton's third law), applied here.

    Parameters
    ----------
    t
        TDB seconds past J2000.
    position, velocity
        Shape ``(3,)``, barycentric ICRF, m and m/s.

    Returns
    -------
    ndarray
        Shape ``(3,)``, m/s^2 (coordinate acceleration, d^2x/dTDB^2).
    """
    x, v = as_float64(position, "position"), as_float64(velocity, "velocity")
    if x.shape != (3,) or v.shape != (3,):
        raise ValueError("position and velocity must have shape (3,)")
    s = eph.states(t)
    out, grad = np.empty(3), np.empty((0, 0))
    flags = (model or ForceModel())._flags
    _particle_accel(
        x, v, s.position, s.velocity, s.gm, N_MAJOR, SUN_POLE, EARTH_POLE, flags, out, grad
    )
    return out


def gravity_gradient(eph: Ephemeris, t: float, position: ArrayLike) -> NDArray[np.float64]:
    """Newtonian gravity-gradient tensor ``d a_i / d x_j`` from every body.

    Sign convention: ``+d_i d_j U`` with ``U = +GM/r > 0``, so the eigenvalue
    along the line to a mass is ``+2GM/r^3`` (stretching) and the two transverse
    ones are ``-GM/r^3``. Trace-free in vacuum, which is tested.

    Source: Rein & Tamayo, MNRAS 459:2275 (2016), arXiv:1603.03424, eq. 23 (i = j case)

    Returns
    -------
    ndarray
        Shape ``(3, 3)``, s^-2.
    """
    x = as_float64(position, "position")
    if x.shape != (3,):
        raise ValueError("position must have shape (3,)")
    s = eph.states(t)
    out, grad = np.empty(3), np.empty((3, 3))
    _particle_accel(
        x,
        np.zeros(3),
        s.position,
        s.velocity,
        s.gm,
        N_MAJOR,
        SUN_POLE,
        EARTH_POLE,
        NEWTONIAN._flags,
        out,
        grad,
    )
    return grad


def nbody_acceleration(
    position: ArrayLike, velocity: ArrayLike, gm: ArrayLike, relativity: bool = True
) -> NDArray[np.float64]:
    """Mutual EIH accelerations of N massive point bodies.

    Source: Folkner et al., IPN PR 42-196 (2014), eq. 27 (beta = gamma = 1)

    Parameters
    ----------
    position, velocity
        Shape ``(N, 3)``, m and m/s, barycentric.
    gm
        Shape ``(N,)``, m^3/s^2.
    """
    x, v = as_float64(position, "position"), as_float64(velocity, "velocity")
    mu = as_float64(gm, "gm")
    if x.ndim != 2 or x.shape[1] != 3 or v.shape != x.shape or mu.shape != (x.shape[0],):
        raise ValueError("position, velocity, gm must have shapes (N, 3), (N, 3), (N,)")
    out = np.empty_like(x)
    _nbody_accel(x, v, mu, out, relativity)
    return out


__all__ = [
    "EARTH_POLE",
    "HORIZONS_COMPAT",
    "NEWTONIAN",
    "SUN_POLE",
    "ForceModel",
    "acceleration",
    "gravity_gradient",
    "nbody_acceleration",
]
