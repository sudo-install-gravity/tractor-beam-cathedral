"""Trajectory propagation through the solar-system field.

Integrator: DOP853 (8th order, adaptive) at a relative tolerance near the FP64
floor, restarted at every requested epoch so that output never comes from the
(lower-order) dense interpolant.

Particles are integrated **relative to the Sun** and reported barycentrically.
DE440's Sun is pulled by ~370 bodies this model does not carry; a barycentric
integration would let those move the Sun but not the particle, a spurious
~4e-15 m/s^2 that was measured at 0.8-1.9 km over 20 yr against JPL Horizons
before this formulation replaced it (docs/INDEX.md section 4).

**Deflections are never obtained by differencing two trajectories.** At 1 AU one
FP64 ulp of position is ~3e-5 m, while the displacements this project's sources
cause are tens of orders of magnitude smaller; a difference would return exactly
zero or pure noise. :func:`linear_response` integrates the linearised equations
for the displacement itself, in units scaled to the forcing.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
from numpy.typing import ArrayLike, NDArray
from scipy.integrate import solve_ivp

from gwtb.core.validation import as_float64
from gwtb.solarsystem.ephemeris import N_MAJOR, Ephemeris
from gwtb.solarsystem.forces import (
    EARTH_POLE,
    SUN_POLE,
    ForceModel,
    _nbody_accel,
    _particle_accel,
    _sun_accel,
)

#: DOP853 relative tolerance. SciPy floors rtol at 100*eps = 2.2e-14.
RTOL = 3.0e-14
_ATOL_POS = 1.0e-5
_ATOL_VEL = 1.0e-12


@dataclass(frozen=True)
class Trajectory:
    """Sampled barycentric trajectory.

    Source: this project's own container, eq. n/a (data container for propagated states)

    Attributes
    ----------
    t
        Shape ``(T,)``, TDB seconds past J2000.
    position, velocity
        Shape ``(T, 3)``, m and m/s.
    """

    t: NDArray[np.float64]
    position: NDArray[np.float64]
    velocity: NDArray[np.float64]


def _state6(position: ArrayLike, velocity: ArrayLike) -> NDArray[np.float64]:
    x, v = as_float64(position, "position"), as_float64(velocity, "velocity")
    if x.shape != (3,) or v.shape != (3,):
        raise ValueError("position and velocity must have shape (3,)")
    return np.concatenate([x, v])


def _epochs(t0: float, epochs: ArrayLike) -> NDArray[np.float64]:
    e = np.atleast_1d(as_float64(epochs, "epochs"))
    if e.size == 0:
        raise ValueError("epochs must be non-empty")
    d = np.diff(np.concatenate([[t0], e]))
    if not (np.all(d >= 0.0) or np.all(d <= 0.0)):
        raise ValueError("epochs must be monotonic away from t0")
    return e


def _march(
    _rhs: Callable[[float, NDArray[np.float64]], NDArray[np.float64]],
    y0: NDArray[np.float64],
    t0: float,
    epochs: NDArray[np.float64],
    atol: NDArray[np.float64],
    rtol: float,
    max_step: float = np.inf,
) -> NDArray[np.float64]:
    """Integrate, restarting at each epoch. Returns shape ``(T, len(y0))``.

    Time is integrated relative to ``t0`` so step arithmetic keeps full precision.
    """
    out = np.empty((epochs.size, y0.size))
    y, tau = y0, 0.0
    h: float | None = None
    for i, te in enumerate(epochs):
        target = float(te - t0)
        if target != tau:
            span = abs(target - tau)
            sol = solve_ivp(
                lambda s, z: _rhs(t0 + s, z),
                (tau, target),
                y,
                method="DOP853",
                rtol=rtol,
                atol=atol,
                first_step=None if h is None else min(h, span, max_step),
                max_step=max_step,
            )
            if not sol.success:
                raise RuntimeError(f"integration failed at t = {t0 + sol.t[-1]!r}: {sol.message}")
            y = sol.y[:, -1]
            # Reuse the last *interior* step; the final one is clipped to the epoch.
            if sol.t.size > 2:
                h = float(abs(sol.t[-2] - sol.t[-3]))
            tau = target
        out[i] = y
    return out


class _Field:
    """Reusable-buffer evaluator of heliocentric-relative acceleration (and gradient)."""

    def __init__(self, eph: Ephemeris, model: ForceModel, with_gradient: bool) -> None:
        n = len(eph.names)
        self.eph = eph
        self.p, self.v, self.a = np.empty((n, 3)), np.empty((n, 3)), np.empty((n, 3))
        self.grad = np.empty((3, 3)) if with_gradient else np.empty((0, 0))
        self.flags = model._flags
        self.acc, self.sun = np.empty(3), np.empty(3)

    def __call__(
        self, t: float, rel: NDArray[np.float64], rel_vel: NDArray[np.float64]
    ) -> NDArray[np.float64]:
        self.eph._check(t)
        self.eph._fill(t, self.p, self.v, self.a)
        _particle_accel(
            rel + self.p[0],
            rel_vel + self.v[0],
            self.p,
            self.v,
            self.eph.gm,
            N_MAJOR,
            SUN_POLE,
            EARTH_POLE,
            self.flags,
            self.acc,
            self.grad,
        )
        _sun_accel(self.p, self.v, self.eph.gm, N_MAJOR, self.flags, self.sun)
        out: NDArray[np.float64] = self.acc - self.sun
        return out


def _to_helio(eph: Ephemeris, t0: float, y0: NDArray[np.float64]) -> NDArray[np.float64]:
    s = eph.states(t0)
    out: NDArray[np.float64] = y0.copy()
    out[:3] -= s.position[0]
    out[3:6] -= s.velocity[0]
    return out


def _to_bary(eph: Ephemeris, t: NDArray[np.float64], out: NDArray[np.float64]) -> Trajectory:
    pos, vel = out[:, :3].copy(), out[:, 3:6].copy()
    for i, te in enumerate(t):
        s = eph.states(float(te))
        pos[i] += s.position[0]
        vel[i] += s.velocity[0]
    return Trajectory(t, pos, vel)


def propagate_particle(
    eph: Ephemeris,
    t0: float,
    position: ArrayLike,
    velocity: ArrayLike,
    epochs: ArrayLike,
    model: ForceModel | None = None,
    rtol: float = RTOL,
) -> Trajectory:
    """Propagate a test particle to each epoch (forward or backward).

    Source: Folkner et al., IPN PR 42-196 (2014), eq. 27 (via :func:`gwtb.solarsystem.forces.
    acceleration`)

    Parameters
    ----------
    t0
        TDB seconds past J2000 of the initial state.
    epochs
        Shape ``(T,)``, TDB seconds, monotonic away from ``t0``.
    """
    y0 = _to_helio(eph, t0, _state6(position, velocity))
    ev = _epochs(t0, epochs)
    field = _Field(eph, model or ForceModel(), False)

    def _rhs(t: float, y: NDArray[np.float64]) -> NDArray[np.float64]:
        return np.concatenate([y[3:], field(t, y[:3], y[3:])])

    atol = np.array([_ATOL_POS] * 3 + [_ATOL_VEL] * 3)
    out = _march(_rhs, y0, t0, ev, atol, rtol)
    return _to_bary(eph, ev, out)


def propagate_with_stm(
    eph: Ephemeris,
    t0: float,
    position: ArrayLike,
    velocity: ArrayLike,
    epochs: ArrayLike,
    model: ForceModel | None = None,
    rtol: float = 1.0e-12,
) -> tuple[Trajectory, NDArray[np.float64]]:
    """Propagate a particle together with its 6x6 state-transition matrix.

    The Jacobian uses the **Newtonian** gradient only. Omitted relativistic and
    oblateness partials are ~1e-8 of it at 1 AU; that is the accuracy ceiling of
    the returned matrix, not of the trajectory.

    Source: Rein & Tamayo, MNRAS 459:2275 (2016), arXiv:1603.03424, eq. 23 (gradient), eqs. 5-6
    (variational system)

    Returns
    -------
    (Trajectory, ndarray)
        STMs of shape ``(T, 6, 6)``, ordered (position, velocity), SI.
    """
    y0 = np.concatenate([_state6(position, velocity), np.eye(6).ravel()])
    y0 = _to_helio(eph, t0, y0)
    ev = _epochs(t0, epochs)
    field = _Field(eph, model or ForceModel(), True)

    def _rhs(t: float, y: NDArray[np.float64]) -> NDArray[np.float64]:
        acc = field(t, y[:3], y[3:6])
        phi = y[6:].reshape(6, 6)
        dphi = np.empty((6, 6))
        dphi[:3] = phi[3:]
        dphi[3:] = field.grad @ phi[:3]
        return np.concatenate([y[3:6], acc, dphi.ravel()])

    span = max(abs(float(ev[-1] - t0)), 1.0)
    s = np.ones((6, 6))
    s[:3, 3:] = span
    s[3:, :3] = 1.0 / span
    atol = np.concatenate([[1e-3] * 3, [1e-10] * 3, 1e-11 * s.ravel()])
    out = _march(_rhs, y0, t0, ev, atol, rtol)
    return _to_bary(eph, ev, out), out[:, 6:].reshape(-1, 6, 6)


def linear_response(
    eph: Ephemeris,
    t0: float,
    position: ArrayLike,
    velocity: ArrayLike,
    epochs: ArrayLike,
    forcing: Callable[[float, NDArray[np.float64]], NDArray[np.float64]],
    scale: float,
    model: ForceModel | None = None,
    rtol: float = 1.0e-11,
) -> tuple[Trajectory, NDArray[np.float64]]:
    """Displacement of a particle caused by a tiny perturbing acceleration.

    Integrates ``d2(dx)/dt2 = G(x(t)) dx + a_pert(t)`` beside the reference
    trajectory, with ``dx`` carried in units of ``scale * span^2`` so that a
    forcing of 1e-40 m/s^2 is resolved to the same *relative* accuracy as one of
    order unity.

    Source: Rein & Tamayo, MNRAS 459:2275 (2016), arXiv:1603.03424, eq. 23 (homogeneous part);
    the inhomogeneous forcing is this project's linear superposition

    Parameters
    ----------
    forcing
        ``(t, x_barycentric) -> (3,)`` acceleration, m/s^2.
    scale
        Characteristic magnitude of the forcing, m/s^2. Positive.

    Returns
    -------
    (Trajectory, ndarray)
        Reference trajectory, and displacements of shape ``(T, 6)`` (m, m/s).
    """
    if not np.isfinite(scale) or scale <= 0.0:
        raise ValueError(f"scale must be positive and finite, got {scale!r}")
    y0 = _to_helio(eph, t0, np.concatenate([_state6(position, velocity), np.zeros(6)]))
    ev = _epochs(t0, epochs)
    span = float(np.max(np.abs(ev - t0)))
    if span == 0.0:
        raise ValueError("epochs must extend beyond t0")
    field = _Field(eph, model or ForceModel(), True)
    su, sv = scale * span**2, scale * span

    def _rhs(t: float, y: NDArray[np.float64]) -> NDArray[np.float64]:
        acc = field(t, y[:3], y[3:6])
        f = np.asarray(forcing(t, y[:3] + field.p[0]), dtype=np.float64) / sv
        return np.concatenate(
            [y[3:6], acc, y[9:] * (sv / su), (field.grad @ y[6:9]) * (su / sv) + f]
        )

    atol = np.array([1e-3] * 3 + [1e-10] * 3 + [1e-13] * 6)
    out = _march(_rhs, y0, t0, ev, atol, rtol)
    return _to_bary(eph, ev, out), out[:, 6:] * np.array([su] * 3 + [sv] * 3)


def propagate_nbody(
    t0: float,
    position: ArrayLike,
    velocity: ArrayLike,
    gm: ArrayLike,
    epochs: ArrayLike,
    relativity: bool = True,
    rtol: float = RTOL,
    max_step: float = 43200.0,
) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
    """Self-consistent EIH N-body integration of massive point bodies.

    This is the independent check on the force model: started from DE440 states
    it must reproduce DE440, up to the physics it omits.

    ``max_step`` defaults to half a day because SciPy's error norm is an RMS over
    *all* state components, which dilutes the fastest body: uncapped, the Moon
    drifted 158 m from REBOUND/IAS15 in 10 yr; capped, 1.8 m.

    Source: Folkner et al., IPN PR 42-196 (2014), eq. 27 (beta = gamma = 1)

    Returns
    -------
    (ndarray, ndarray)
        Positions and velocities, each shape ``(T, N, 3)``.
    """
    x, v = as_float64(position, "position"), as_float64(velocity, "velocity")
    mu = as_float64(gm, "gm")
    n = mu.size
    if x.shape != (n, 3) or v.shape != (n, 3):
        raise ValueError("position and velocity must have shape (N, 3)")
    ev = _epochs(t0, epochs)
    acc = np.empty((n, 3))

    def _rhs(_t: float, y: NDArray[np.float64]) -> NDArray[np.float64]:
        _nbody_accel(y[: 3 * n].reshape(n, 3), y[3 * n :].reshape(n, 3), mu, acc, relativity)
        return np.concatenate([y[3 * n :], acc.ravel()])

    atol = np.array([1e-4] * (3 * n) + [1e-11] * (3 * n))
    out = _march(_rhs, np.concatenate([x.ravel(), v.ravel()]), t0, ev, atol, rtol, max_step)
    return out[:, : 3 * n].reshape(-1, n, 3), out[:, 3 * n :].reshape(-1, n, 3)


__all__ = [
    "RTOL",
    "Trajectory",
    "linear_response",
    "propagate_nbody",
    "propagate_particle",
    "propagate_with_stm",
]
