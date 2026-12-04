"""Where the array sits, how the formation behaves there, and the synthetic threat.

Two baseline sites (owner decision 2026-11-23: build both): Sun-Earth L4 and an
outer-system site at 40 AU. Both are ordinary initial conditions handed to the
same propagator; neither is held in place by fiat.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from numpy.typing import ArrayLike, NDArray
from scipy.integrate import solve_ivp
from scipy.interpolate import CubicHermiteSpline

from gwtb.core.constants import G
from gwtb.core.validation import as_body_array, as_float64, as_unit_vector
from gwtb.solarsystem.ephemeris import R_EARTH, Ephemeris
from gwtb.solarsystem.forces import ForceModel, gravity_gradient
from gwtb.solarsystem.propagation import Trajectory, propagate_particle

#: Mean obliquity at J2000 used for the ecliptic frame, rad: 84381.448 arcsec,
#: Park et al., AJ 161:105 (2021), eq. 24 (constant term).
OBLIQUITY_J2000 = math.radians(84381.448 / 3600.0)


def ecliptic_to_icrf(vec: ArrayLike) -> NDArray[np.float64]:
    """Rotate a J2000-ecliptic vector into ICRF axes.

    Source: Park et al., AJ 161:105 (2021), eq. 24 (J2000 obliquity; frame bias ~0.02 arcsec
    neglected, as it only orients a chosen initial condition)
    """
    v = as_float64(vec, "vec")
    ce, se = math.cos(OBLIQUITY_J2000), math.sin(OBLIQUITY_J2000)
    rot = np.array([[1.0, 0.0, 0.0], [0.0, ce, -se], [0.0, se, ce]])
    return np.asarray(rot @ v, dtype=np.float64)


def _emb_heliocentric(eph: Ephemeris, t: float) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
    s = eph.states(t)
    e, m, sun = eph.index("earth"), eph.index("moon"), eph.index("sun")
    w = s.gm[e] + s.gm[m]
    r = (s.gm[e] * s.position[e] + s.gm[m] * s.position[m]) / w - s.position[sun]
    v = (s.gm[e] * s.velocity[e] + s.gm[m] * s.velocity[m]) / w - s.velocity[sun]
    return r, v


def sun_earth_l4(eph: Ephemeris, t: float) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
    """Barycentric state of the instantaneous Sun-(Earth+Moon) L4 point.

    The heliocentric Earth-Moon-barycentre state rotated +60 degrees (prograde)
    about its own orbit normal. In the *elliptic* restricted problem that rotated
    Kepler orbit is an exact solution, so no circular-orbit approximation is made.
    L4 is an equilibrium of the three-body problem only: the other planets make a
    real particle librate, which the propagator then shows.

    Source: Lagrange's equilateral solution, derived in docs/PHYSICS.md section 11.2, eq. 11.1
    (Category B; a numbered open-access source was sought and not found, INDEX.md OQ-8)

    Returns
    -------
    (ndarray, ndarray)
        Position and velocity, shape ``(3,)``, barycentric ICRF, m and m/s.
    """
    r, v = _emb_heliocentric(eph, t)
    n = np.cross(r, v)
    n /= np.linalg.norm(n)
    c60, s60 = 0.5, math.sqrt(3.0) / 2.0

    def _rot(a: NDArray[np.float64]) -> NDArray[np.float64]:
        return a * c60 + np.cross(n, a) * s60 + n * float(n @ a) * (1.0 - c60)

    s = eph.states(t)
    return _rot(r) + s.position[0], _rot(v) + s.velocity[0]


def circular_site(
    eph: Ephemeris, t: float, radius: float, ecliptic_longitude: float
) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
    """Barycentric state on a heliocentrically circular, ecliptic-plane orbit.

    Source: Kepler circular speed sqrt(GM/r) of the two-body problem, eq. n/a (elementary
    mechanics; an initial condition, not a claim about the subsequent motion)

    Parameters
    ----------
    radius
        Heliocentric distance, m.
    ecliptic_longitude
        J2000 ecliptic longitude, rad.
    """
    if not math.isfinite(radius) or radius <= 0.0:
        raise ValueError(f"radius must be positive and finite, got {radius!r}")
    s = eph.states(t)
    cl, sl = math.cos(ecliptic_longitude), math.sin(ecliptic_longitude)
    speed = math.sqrt(float(s.gm[0]) / radius)
    r = ecliptic_to_icrf([radius * cl, radius * sl, 0.0])
    v = ecliptic_to_icrf([-speed * sl, speed * cl, 0.0])
    return r + s.position[0], v + s.velocity[0]


@dataclass(frozen=True)
class SampledPath:
    """A propagated path with a C1 interpolant.

    Source: this project's own container, eq. n/a (cubic Hermite interpolation of states)

    Attributes
    ----------
    trajectory
        The sampled states.
    """

    trajectory: Trajectory
    _spline: CubicHermiteSpline

    @classmethod
    def from_trajectory(cls, traj: Trajectory) -> SampledPath:
        """Build from samples in either time order.

        Source: cubic Hermite interpolation, eq. n/a (numerical method)
        """
        order = np.argsort(traj.t)
        tr = Trajectory(traj.t[order], traj.position[order], traj.velocity[order])
        return cls(tr, CubicHermiteSpline(tr.t, tr.position, tr.velocity, extrapolate=False))

    def position(self, t: float) -> NDArray[np.float64]:
        """Barycentric position, m. Raises outside the sampled span.

        Source: cubic Hermite interpolation of propagated states, eq. n/a (numerical method)
        """
        p = np.asarray(self._spline(t), dtype=np.float64)
        if not np.all(np.isfinite(p)):
            raise ValueError(f"t = {t!r} is outside the sampled path")
        return p

    def velocity(self, t: float) -> NDArray[np.float64]:
        """Barycentric velocity, m/s. Raises outside the sampled span.

        Source: cubic Hermite interpolation of propagated states, eq. n/a (numerical method)
        """
        p = np.asarray(self._spline(t, 1), dtype=np.float64)
        if not np.all(np.isfinite(p)):
            raise ValueError(f"t = {t!r} is outside the sampled path")
        return p


def synthetic_impactor(
    eph: Ephemeris,
    t_impact: float,
    speed: float,
    direction_rtn: ArrayLike,
    model: ForceModel | None = None,
) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
    """State at Earth impact of a **synthetic** impactor. Not a real object.

    Placed on Earth's surface, on the side it arrives from, with a chosen
    heliocentric velocity. Propagate backward from here to obtain its approach.

    Source: this project's own scenario construction, eq. n/a (initial condition, no physics claim)

    Parameters
    ----------
    speed
        Heliocentric speed at impact, m/s (includes Earth's acceleration of it).
    direction_rtn
        Shape ``(3,)``, unit, in Earth's heliocentric radial/transverse/normal frame.
    """
    d = as_unit_vector(direction_rtn, "direction_rtn")
    s = eph.states(t_impact)
    e = eph.index("earth")
    r = s.position[e] - s.position[0]
    vh = s.velocity[e] - s.velocity[0]
    rh = r / np.linalg.norm(r)
    nh = np.cross(r, vh)
    nh /= np.linalg.norm(nh)
    th = np.cross(nh, rh)
    vel = speed * (d[0] * rh + d[1] * th + d[2] * nh) + s.velocity[0]
    rel = vel - s.velocity[e]
    return s.position[e] - R_EARTH * rel / np.linalg.norm(rel), vel


@dataclass(frozen=True)
class FormationDrift:
    """Uncontrolled formation history, ended at first contact if one occurs.

    Source: this project's own container, eq. n/a (data container)

    Attributes
    ----------
    t
        Shape ``(S,)``, s from the start. Truncated at contact.
    offsets
        Shape ``(S, N, 3)``, m.
    contact_time
        s at which two elements first come within the contact distance, or
        ``None`` if none did within the requested duration.
    """

    t: NDArray[np.float64]
    offsets: NDArray[np.float64]
    contact_time: float | None


def formation_free_drift(
    eph: Ephemeris,
    t0: float,
    center: ArrayLike,
    offsets: ArrayLike,
    element_mass: float,
    duration: float,
    samples: int,
    contact_distance: float,
    self_gravity: bool = True,
    tide: bool = True,
) -> FormationDrift:
    """Uncontrolled drift of array elements relative to the formation centre.

    Integrates ``d2 x_a/dt2 = G(t0).x_a + sum_b G m (x_b - x_a)/|x_b - x_a|^3``
    in inertially-oriented axes from relative rest, in SI differential
    coordinates (metres), where FP64 resolves picometres that absolute
    barycentric coordinates could not. The gradient is frozen at ``t0``: valid
    while ``duration`` is short against the orbital period.

    Integration **stops at first contact**. Point masses pass through one another;
    solid hardware does not, and the point-mass solution beyond that
    moment is meaningless (it is also numerically singular).

    Source: Rein & Tamayo, MNRAS 459:2275 (2016), arXiv:1603.03424, eq. 19 (mutual gravity) and
    eq. 23 (tidal gradient)

    Parameters
    ----------
    contact_distance
        Centre-to-centre distance, m, at which two elements touch (twice the
        element's own reach). Must be below the initial minimum separation.
    """
    x0 = as_body_array(offsets, "offsets")
    if not math.isfinite(element_mass) or element_mass <= 0.0:
        raise ValueError(f"element_mass must be positive and finite, got {element_mass!r}")
    n = x0.shape[0]
    grad = gravity_gradient(eph, t0, center) if tide else np.zeros((3, 3))
    gm = G * element_mass if self_gravity else 0.0

    def _rhs(_t: float, y: NDArray[np.float64]) -> NDArray[np.float64]:
        x = y[: 3 * n].reshape(n, 3)
        a = x @ grad.T
        if gm > 0.0 and n > 1:
            d = x[None, :, :] - x[:, None, :]
            r2 = np.einsum("abi,abi->ab", d, d)
            np.fill_diagonal(r2, np.inf)
            a = a + gm * np.einsum("ab,abi->ai", r2**-1.5, d)
        return np.concatenate([y[3 * n :], a.ravel()])

    def _contact(_t: float, y: NDArray[np.float64]) -> float:
        if n < 2:
            return 1.0
        x = y[: 3 * n].reshape(n, 3)
        d = x[None, :, :] - x[:, None, :]
        r2 = np.einsum("abi,abi->ab", d, d)
        np.fill_diagonal(r2, np.inf)
        return math.sqrt(float(r2.min())) - contact_distance

    _contact.terminal = True  # type: ignore[attr-defined]
    _contact.direction = -1.0  # type: ignore[attr-defined]
    if _contact(0.0, x0.ravel()) <= 0.0:
        raise ValueError("elements are already within contact_distance at the start")
    ts = np.linspace(0.0, duration, samples)
    sol = solve_ivp(
        _rhs,
        (0.0, duration),
        np.concatenate([x0.ravel(), np.zeros(3 * n)]),
        method="DOP853",
        rtol=1e-11,
        atol=1e-9,
        t_eval=ts,
        events=_contact,
    )
    if not sol.success:
        raise RuntimeError(f"formation integration failed: {sol.message}")
    hit = float(sol.t_events[0][0]) if sol.t_events[0].size else None
    return FormationDrift(sol.t, sol.y[: 3 * n].T.reshape(-1, n, 3), hit)


def holding_acceleration(
    eph: Ephemeris, t: float, center: ArrayLike, offsets: ArrayLike, element_mass: float
) -> NDArray[np.float64]:
    """Control acceleration each element needs to stay put in inertial axes, m/s^2.

    Source: Rein & Tamayo, MNRAS 459:2275 (2016), arXiv:1603.03424, eq. 19 and eq. 23 (negated)
    """
    x = as_body_array(offsets, "offsets")
    d = x[None, :, :] - x[:, None, :]
    r2 = np.einsum("abi,abi->ab", d, d)
    np.fill_diagonal(r2, np.inf)
    grav = G * element_mass * np.einsum("ab,abi->ai", r2**-1.5, d)
    tide = x @ gravity_gradient(eph, t, center).T
    out: NDArray[np.float64] = -(grav + tide)
    return out


def collapse_time(total_mass: float, radius: float) -> float:
    """Free-fall collapse time of a uniform pressureless sphere, s.

    An order-of-magnitude check on :func:`formation_free_drift`, not a
    substitute: the array is a flat sheet, not a sphere.

    Source: Obreschkow, arXiv:2401.05445v4 (2024), eq. 4 and eq. 17 (tau = pi/sqrt(8) in units of
    sqrt(R^3/(G M)))
    """
    if min(total_mass, radius) <= 0.0:
        raise ValueError("total_mass and radius must be positive")
    return math.pi / math.sqrt(8.0) * math.sqrt(radius**3 / (G * total_mass))


def propagate_path(
    eph: Ephemeris,
    t0: float,
    position: ArrayLike,
    velocity: ArrayLike,
    t1: float,
    step: float,
    model: ForceModel | None = None,
) -> SampledPath:
    """Propagate and wrap as an interpolable path.

    Source: Folkner et al., IPN PR 42-196 (2014), eq. 27 (via
    :func:`gwtb.solarsystem.propagation.propagate_particle`)

    ``step`` sets the Hermite interpolation error, ``~ a'' h^4 / 384``: 0.13 m for
    a 0.25-day step on a 1 AU orbit.
    """
    n = max(2, math.ceil(abs(t1 - t0) / step) + 1)
    traj = propagate_particle(eph, t0, position, velocity, np.linspace(t0, t1, n), model)
    return SampledPath.from_trajectory(traj)


__all__ = [
    "OBLIQUITY_J2000",
    "FormationDrift",
    "SampledPath",
    "circular_site",
    "collapse_time",
    "ecliptic_to_icrf",
    "formation_free_drift",
    "holding_acceleration",
    "propagate_path",
    "sun_earth_l4",
    "synthetic_impactor",
]
