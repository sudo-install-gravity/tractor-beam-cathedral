"""The solar system as a gravitational-wave source in its own right.

The planets radiate too, and quantifying it does two jobs: it checks the source
physics against a system nobody designed, and it puts the array's output on a
scale with the natural one.
"""

from __future__ import annotations

import numpy as np
from numpy.typing import ArrayLike, NDArray

from gwtb.bodies.multipole import quadrupole_third_derivative
from gwtb.core.constants import G_OVER_C5, G
from gwtb.core.validation import as_float64
from gwtb.solarsystem.ephemeris import N_MAJOR, Ephemeris
from gwtb.solarsystem.forces import nbody_acceleration
from gwtb.source.quadrupole import luminosity


def newtonian_jerks(position: ArrayLike, velocity: ArrayLike, gm: ArrayLike) -> NDArray[np.float64]:
    """Analytic time derivative of mutual Newtonian accelerations, m/s^3.

    .. code-block:: text

        j_i = sum_j mu_j [ v_ij / r^3 - 3 (r_ij . v_ij) r_ij / r^5 ],  r_ij = r_j - r_i

    Source: Rein & Tamayo, MNRAS 459:2275 (2016), arXiv:1603.03424, eq. 23 (gradient contracted
    with the relative velocity)
    """
    x, v, mu = (
        as_float64(position, "position"),
        as_float64(velocity, "velocity"),
        as_float64(gm, "gm"),
    )
    d = x[None] - x[:, None]
    w = v[None] - v[:, None]
    r2 = np.einsum("abi,abi->ab", d, d)
    np.fill_diagonal(r2, np.inf)
    rv = np.einsum("abi,abi->ab", d, w)
    term = w * (r2**-1.5)[..., None] - 3.0 * d * (rv * r2**-2.5)[..., None]
    out: NDArray[np.float64] = np.einsum("b,abi->ai", mu, term)
    return out


def _centred(
    eph: Ephemeris, t: float, names: tuple[str, ...] | None
) -> tuple[NDArray[np.float64], NDArray[np.float64], NDArray[np.float64]]:
    s = eph.states(t)
    idx = list(range(N_MAJOR)) if names is None else [eph.index(n) for n in names]
    mu = s.gm[idx]
    x, v = s.position[idx], s.velocity[idx]
    # The quadrupole is referred to the subset's own (conserved) centre of mass.
    x = x - (mu @ x) / mu.sum()
    v = v - (mu @ v) / mu.sum()
    return x, v, mu


def instantaneous_luminosity(
    eph: Ephemeris, t: float, names: tuple[str, ...] | None = None
) -> float:
    """Quadrupole luminosity of the Sun and planets from DE440 states, W.

    ``d3Q/dt3`` is analytic: DE440 positions and velocities, mutual Newtonian
    accelerations and jerks. Not orbit-averaged; average over an orbit for a
    physical loss rate.

    Source: Blanchet, Living Rev. Relativ. 17:2 (2014), arXiv:1310.1528v4, eq. 4

    Parameters
    ----------
    names
        Subset of bodies treated as an isolated system (default: all major bodies).
    """
    x, v, mu = _centred(eph, t, names)
    a = nbody_acceleration(x, v, mu, relativity=False)
    j = newtonian_jerks(x, v, mu)
    return luminosity(quadrupole_third_derivative(mu / G, x, v, a, j))


def kepler_luminosity(mu1: float, mu2: float, a: float, e: float) -> float:
    """Orbit-averaged luminosity of a Keplerian binary, W.

    .. code-block:: text

        P = (32/5)(G/c^5) M_red^2 a^4 w^6 * (1 + 73/24 e^2 + 37/96 e^4)/(1 - e^2)^(7/2)

    Source: Blanchet, Living Rev. Relativ. 17:2 (2014), arXiv:1310.1528v4, eq. 11 (Peters-Mathews
    eccentricity factor, printed there for the period decay dP/dt) and eq. 4

    The factor is the same one for the luminosity: with ``E = -G m1 m2 / 2a`` and Kepler's
    law, ``dP/dt`` is proportional to ``dE/dt`` at fixed orbit (energy balance). The circular
    form is claim B-6.

    Parameters
    ----------
    mu1, mu2
        Gravitational parameters, m^3/s^2.
    a
        Semi-major axis, m.
    e
        Eccentricity, in [0, 1).
    """
    if not 0.0 <= e < 1.0:
        raise ValueError(f"e must be in [0, 1), got {e!r}")
    m_red = mu1 * mu2 / (mu1 + mu2) / G
    w2 = (mu1 + mu2) / a**3
    f = (1.0 + 73.0 / 24.0 * e**2 + 37.0 / 96.0 * e**4) / (1.0 - e**2) ** 3.5
    return float(32.0 / 5.0 * G_OVER_C5 * m_red**2 * a**4 * w2**3 * f)


__all__ = ["instantaneous_luminosity", "kepler_luminosity", "newtonian_jerks"]
