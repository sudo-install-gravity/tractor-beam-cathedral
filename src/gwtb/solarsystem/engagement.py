"""From a moving array to a moving target: light time, wave, flux, and push.

Retardation is solved per engagement on the propagated paths of both ends, and
per element through *analytic* differential path lengths. Absolute ranges are
never differenced: at 40 AU one FP64 ulp of range is 1 mm, 300 times the whole
focusing correction across the reference aperture (docs/PHYSICS.md section 8.1).
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
from numpy.typing import ArrayLike, NDArray

from gwtb.core.constants import G, c
from gwtb.core.validation import as_body_array, as_tensor_3x3, as_unit_vector
from gwtb.propagate.tt_projection import apply_tt
from gwtb.source.quadrupole import strain_tt

PathFn = Callable[[float], NDArray[np.float64]]


@dataclass(frozen=True)
class LightTime:
    """Solution of the null-cone condition between emitter and receiver.

    Source: Blanchet, Living Rev. Relativ. 17:2 (2014), arXiv:1310.1528v4, eq. 2 (retarded time
    T - R/c)

    Attributes
    ----------
    t_emit, t_receive
        TDB seconds.
    distance
        m, emitter at ``t_emit`` to receiver at ``t_receive``.
    n_hat
        Shape ``(3,)``, unit, emitter to receiver: the propagation direction.
    doppler
        ``f_received / f_emitted`` to first order in v/c along the line of sight
        (the kinematic ratio dt_emit/dt_receive; time dilation and gravitational
        redshift, both O(v^2/c^2) ~ 1e-8, are not included).
    point_ahead
        rad, angle between the apparent (retarded) target direction and the
        direction the beam must actually be sent.
    """

    t_emit: float
    t_receive: float
    distance: float
    n_hat: NDArray[np.float64]
    doppler: float
    point_ahead: float


def solve_light_time(
    emit_pos: PathFn, emit_vel: PathFn, recv_pos: PathFn, recv_vel: PathFn, t_receive: float
) -> LightTime:
    """Emission event whose wave arrives at the receiver at ``t_receive``.

    Newton iteration on ``c (t_r - t_e) = |x_r(t_r) - x_e(t_e)|``, straight
    Euclidean null rays. Solar gravitational (Shapiro) delay is **not** applied:
    its numbered citation could not be verified, so it is an assumption-ledger row
    (bounded by ~1.2e-4 s, common to all elements) rather than code.

    Source: Blanchet, Living Rev. Relativ. 17:2 (2014), arXiv:1310.1528v4, eq. 2 (retarded time)
    """
    xr = recv_pos(t_receive)
    te = t_receive - float(np.linalg.norm(xr - emit_pos(t_receive))) / c
    for _ in range(30):
        d = xr - emit_pos(te)
        r = float(np.linalg.norm(d))
        f = c * (t_receive - te) - r
        fp = -c + float(d @ emit_vel(te)) / r
        step = f / fp
        te -= step
        if abs(step) <= 4.0 * np.spacing(abs(t_receive)):
            break
    else:
        raise RuntimeError("light-time iteration did not converge")
    d = xr - emit_pos(te)
    r = float(np.linalg.norm(d))
    n = d / r
    ve, vr = emit_vel(te), recv_vel(t_receive)
    doppler = (1.0 - float(n @ vr) / c) / (1.0 - float(n @ ve) / c)
    # Where the target *appears* from the array at t_emit: its own retarded position.
    ta = te - r / c
    seen: NDArray[np.float64] | None = None
    try:
        for _ in range(8):
            seen = recv_pos(ta) - emit_pos(te)
            ta = te - float(np.linalg.norm(seen)) / c
    except ValueError:
        seen = None  # outside the sampled path: geometry not available
    if seen is None:
        ahead = math.nan
    else:
        s = seen / np.linalg.norm(seen)
        ahead = math.atan2(float(np.linalg.norm(np.cross(s, n))), float(s @ n))
    return LightTime(te, t_receive, r, n, doppler, ahead)


def differential_path(offsets: ArrayLike, n_hat: ArrayLike, distance: float) -> NDArray[np.float64]:
    """Path length of each element relative to the array centre, m, to O(d^3/r^2).

    .. code-block:: text

        dL_n = -n.d + (|d|^2 - (n.d)^2) / (2 r)

    Evaluated analytically from the local offsets, never by differencing ranges.

    Source: binomial expansion of |r n - d|, docs/PHYSICS.md section 11.4, eq. 11.4 (Category B)
    """
    d = as_body_array(offsets, "offsets")
    n = as_unit_vector(n_hat)
    if not math.isfinite(distance) or distance <= 0.0:
        raise ValueError(f"distance must be positive and finite, got {distance!r}")
    along = d @ n
    out: NDArray[np.float64] = -along + (np.einsum("ai,ai->a", d, d) - along**2) / (2.0 * distance)
    return out


def coherent_gain(
    offsets: ArrayLike,
    n_focus: ArrayLike,
    n_observe: ArrayLike,
    wavelength: float,
    distance: float,
) -> float:
    """``|sum exp(i k (dL_observe - dL_focus))|^2`` for co-oriented, true-time-delayed elements.

    ``N^2`` when observed where it is focused. Valid as a *field* gain only
    because co-oriented spin-2 elements reduce to the scalar sum (claim B-1).

    Source: Orfanidis, EM Waves and Antennas, ch. 19, eq. 19.4.1 (scalar sum, licensed for
    co-oriented elements by docs/adr/0003-spin2-superposition.md)
    """
    if not math.isfinite(wavelength) or wavelength <= 0.0:
        raise ValueError(f"wavelength must be positive and finite, got {wavelength!r}")
    k = 2.0 * math.pi / wavelength
    ph = k * (
        differential_path(offsets, n_observe, distance)
        - differential_path(offsets, n_focus, distance)
    )
    return float(np.abs(np.sum(np.exp(1j * ph))) ** 2)


def focused_strain(
    q_ddot_peak: ArrayLike, n_elements: int, distance: float, n_hat: ArrayLike
) -> NDArray[np.float64]:
    """Peak TT strain at the focus of ``n_elements`` co-oriented, aligned elements.

    Source: Blanchet, Living Rev. Relativ. 17:2 (2014), arXiv:1310.1528v4, eq. 2 (times N, by
    linearity)
    """
    if n_elements < 1:
        raise ValueError(f"n_elements must be >= 1, got {n_elements!r}")
    return n_elements * strain_tt(q_ddot_peak, distance, n_hat)


def wave_flux(h_dot: ArrayLike) -> float:
    """Instantaneous energy flux of a plane TT wave, W/m^2: ``c^3/(32 pi G) hdot_ij hdot_ij``.

    The physical flux is the average of this over a cycle; for a sinusoid that is
    half the value at peak ``hdot``.

    Source: Flanagan & Hughes, New J. Phys. 7:204 (2005), arXiv:gr-qc/0501041v3, eq. 5.38
    (T_ab in G = c = 1; factors of c^3/G restored and checked against its eq. 5.41)
    """
    h = as_tensor_3x3(h_dot, "h_dot")
    return float(c**3 / (32.0 * math.pi * G) * np.einsum("ij,ij->", h, h))


def mean_flux_at_focus(
    line_amplitudes: tuple[float, float],
    omega: float,
    axis: ArrayLike,
    n_elements: int,
    distance: float,
    n_hat: ArrayLike,
) -> float:
    """Cycle-averaged flux at the focus from both the f and 2f lines, W/m^2.

    The two lines are orthogonal over a drive cycle, so their fluxes add.

    Source: Flanagan & Hughes, New J. Phys. 7:204 (2005), arXiv:gr-qc/0501041v3, eq. 5.38, with
    Blanchet, Living Rev. Relativ. 17:2 (2014), arXiv:1310.1528v4, eq. 2
    """
    u = as_unit_vector(axis, "axis")
    proj = np.outer(u, u) - np.eye(3) / 3.0
    total = 0.0
    for k, amp in enumerate(line_amplitudes, start=1):
        h = focused_strain(amp * proj, n_elements, distance, n_hat)
        total += 0.5 * wave_flux(k * omega * h)
    return total


def transverse_axis(n_hat: ArrayLike, prefer: ArrayLike = (0.0, 0.0, 1.0)) -> NDArray[np.float64]:
    """A unit vector perpendicular to ``n_hat``: the orientation of maximum radiation.

    A linear quadrupole radiates ``sin^2`` of the angle from its axis.

    Source: Flanagan & Hughes, New J. Phys. 7:204 (2005), eq. 4.22 (TT projection of uu)
    """
    n = as_unit_vector(n_hat)
    p = np.asarray(prefer, dtype=np.float64)
    w = p - n * float(n @ p)
    if np.linalg.norm(w) < 1e-6:
        p = np.array([1.0, 0.0, 0.0])
        w = p - n * float(n @ p)
    out: NDArray[np.float64] = w / np.linalg.norm(w)
    return out


def tt_fraction(q: ArrayLike, n_hat: ArrayLike) -> float:
    """Fraction of ``q``'s squared norm that survives TT projection.

    Source: Flanagan & Hughes, New J. Phys. 7:204 (2005), eq. 4.22
    """
    t = as_tensor_3x3(q, "q")
    p = apply_tt(t, n_hat)
    return float(np.einsum("ij,ij->", p, p) / np.einsum("ij,ij->", t, t))


__all__ = [
    "LightTime",
    "coherent_gain",
    "differential_path",
    "focused_strain",
    "mean_flux_at_focus",
    "solve_light_time",
    "transverse_axis",
    "tt_fraction",
    "wave_flux",
]
