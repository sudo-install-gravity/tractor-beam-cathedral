"""The array's massive radiating element, with its physical limits enforced.

Each element is the kickoff specification's "massive object": two equal spheres
driven in antiphase along one axis about a fixed centre. The second sphere *is*
the reaction mass, so the centre of mass never moves, momentum is conserved, and
no mass-dipole artifact exists to stamp (CLAUDE.md rule 2).

**Why the limits raise.** Until 2026-11-28 (T-15.9) the scoping table in
``docs/PHYSICS.md`` section 8 carried a "10^9 kg, 1 km, 1 MHz" rod at 7.5e16 W.
Its tips move at ``10.5 c``.
The quadrupole formula is perfectly happy to evaluate it. Nothing in the formula
knows about the speed limit, so the element class has to.
"""

from __future__ import annotations

import math
import warnings
from dataclasses import dataclass

import numpy as np
from numpy.typing import ArrayLike, NDArray

from gwtb.bodies.multipole import (
    LongWavelengthAssumptionWarning,
    quadrupole_second_derivative,
    quadrupole_third_derivative,
)
from gwtb.bodies.sphere import Sphere
from gwtb.core.constants import G_OVER_C5, c
from gwtb.core.validation import as_unit_vector

#: v/c above which the slow-motion expansion behind the quadrupole formula is flagged.
SLOW_MOTION_LIMIT = 0.1
#: extent/lambda above which the long-wavelength expansion is flagged (T-4.7's threshold).
LONG_WAVE_LIMIT = 0.1


class SuperluminalSourceError(ValueError):
    """A configuration requires matter to move at or above the speed of light.

    Source: this project's own guard, eq. n/a (a governance class, not a physics result)
    """


class SlowMotionAssumptionWarning(UserWarning):
    """v/c exceeds :data:`SLOW_MOTION_LIMIT`; the quadrupole formula's error is O(v^2/c^2).

    Source: Blanchet, Living Rev. Relativ. 17:2 (2014), arXiv:1310.1528v4, eq. 4 (its O(1/c^2)
    remainder)
    """


@dataclass(frozen=True)
class CounterOscillator:
    """Two equal spheres at ``+-(x0 + A sin(w t + phase)) u``.

    Source: Blanchet, Living Rev. Relativ. 17:2 (2014), arXiv:1310.1528v4, eq. 3 (the moment
    this mass distribution is inserted into; the layout is this project's own)

    Parameters
    ----------
    sphere
        Each of the two spheres.
    half_separation
        ``x0``, m: mean distance of each sphere's centre from the element centre.
    amplitude
        ``A``, m. Must leave the spheres clear of each other: ``x0 - A >= R``.
    frequency
        Drive frequency, Hz. Radiation appears at ``f`` **and** ``2f``.
    axis
        Shape ``(3,)`` unit vector.
    phase
        rad.
    """

    sphere: Sphere
    half_separation: float
    amplitude: float
    frequency: float
    axis: NDArray[np.float64]
    phase: float = 0.0

    def __post_init__(self) -> None:
        for name in ("half_separation", "amplitude", "frequency"):
            val = getattr(self, name)
            if not math.isfinite(val) or val <= 0.0:
                raise ValueError(f"{name} must be positive and finite, got {val!r}")
        object.__setattr__(self, "axis", as_unit_vector(self.axis, "axis"))
        gap = self.half_separation - self.amplitude - self.sphere.radius
        if gap < 0.0:
            raise ValueError(
                f"spheres collide: half_separation - amplitude - radius = {gap:.4g} m < 0"
            )
        beta = self.peak_beta
        if beta >= 1.0:
            raise SuperluminalSourceError(
                f"peak sphere speed is {beta:.3g} c (A = {self.amplitude:.4g} m at "
                f"{self.frequency:.4g} Hz); no such source exists"
            )
        if beta > SLOW_MOTION_LIMIT:
            warnings.warn(
                f"v/c = {beta:.3g} exceeds {SLOW_MOTION_LIMIT}: quadrupole formula error is "
                f"O(v^2/c^2) ~ {beta**2:.2g}",
                SlowMotionAssumptionWarning,
                stacklevel=2,
            )
        if self.extent_over_wavelength >= LONG_WAVE_LIMIT:
            warnings.warn(
                f"element extent / shortest wavelength = {self.extent_over_wavelength:.3g} >= "
                f"{LONG_WAVE_LIMIT} (docs/INDEX.md section 3, 'Long wavelength (R << lambda)')",
                LongWavelengthAssumptionWarning,
                stacklevel=2,
            )

    @property
    def omega(self) -> float:
        """Drive angular frequency, rad/s. Source: definition, eq. n/a (unit conversion)."""
        return 2.0 * math.pi * self.frequency

    @property
    def total_mass(self) -> float:
        """Mass of both spheres, kg. Source: definition, eq. n/a (sum of two masses)."""
        return 2.0 * self.sphere.mass

    @property
    def peak_beta(self) -> float:
        """Peak sphere speed over c. Source: d/dt of the stated motion, eq. n/a (kinematics)."""
        return self.amplitude * self.omega / c

    @property
    def peak_acceleration(self) -> float:
        """Peak sphere acceleration, m/s^2. Source: stated motion, eq. n/a (kinematics)."""
        return self.amplitude * self.omega**2

    @property
    def extent_over_wavelength(self) -> float:
        """Largest source radius over the wavelength of the **2f** line.

        Source: Blanchet, Living Rev. Relativ. 17:2 (2014), arXiv:1310.1528v4, eq. 3 (validity:
        source small against the wavelength; this ratio is the project's own measure of it)
        """
        return (
            (self.half_separation + self.amplitude + self.sphere.radius) * 2.0 * self.frequency / c
        )

    @property
    def peak_inertial_stress(self) -> float:
        """Characteristic inertial stress ``rho R a_peak``, Pa.

        Not a failure prediction: a scale to compare with any material's strength.

        Source: dimensional estimate (this project), eq. n/a (order-of-magnitude scale)
        """
        return self.sphere.density * self.sphere.radius * self.peak_acceleration

    def kinematics(
        self, t: float
    ) -> tuple[
        NDArray[np.float64],
        NDArray[np.float64],
        NDArray[np.float64],
        NDArray[np.float64],
        NDArray[np.float64],
    ]:
        """Masses, positions, velocities, accelerations and jerks at time ``t``.

        Source: analytic derivatives of the stated motion, eq. n/a (kinematics)
        """
        w, a = self.omega, self.amplitude
        th = w * t + self.phase
        s, co = math.sin(th), math.cos(th)
        u = np.array([self.axis, -self.axis])
        m = np.array([self.sphere.mass, self.sphere.mass])
        return (
            m,
            (self.half_separation + a * s) * u,
            a * w * co * u,
            -a * w * w * s * u,
            -a * w**3 * co * u,
        )

    def q_ddot(self, t: float) -> NDArray[np.float64]:
        """Second derivative of the trace-free quadrupole, kg m^2 s^-2.

        Source: Blanchet, Living Rev. Relativ. 17:2 (2014), arXiv:1310.1528v4, eq. 3 (via
        :func:`gwtb.bodies.multipole.quadrupole_second_derivative`)
        """
        m, x, v, a, _ = self.kinematics(t)
        return quadrupole_second_derivative(m, x, v, a)

    def q_dddot(self, t: float) -> NDArray[np.float64]:
        """Third derivative of the trace-free quadrupole, kg m^2 s^-3.

        Source: Blanchet, Living Rev. Relativ. 17:2 (2014), arXiv:1310.1528v4, eq. 3 (via
        :func:`gwtb.bodies.multipole.quadrupole_third_derivative`)
        """
        return quadrupole_third_derivative(*self.kinematics(t))

    def line_amplitudes(self) -> tuple[float, float]:
        """Amplitudes of ``d2(M x^2)/dt2`` at ``f`` and ``2f``, kg m^2 s^-2.

        ``M x^2`` with ``x = x0 + A sin(wt)`` gives ``-2 M x0 A w^2 sin(wt)`` and
        ``+2 M A^2 w^2 cos(2wt)``.

        Source: Blanchet, Living Rev. Relativ. 17:2 (2014), arXiv:1310.1528v4, eq. 3 (expanded for
        this motion)
        """
        k = 2.0 * self.total_mass * self.omega**2 * self.amplitude
        return k * self.half_separation, k * self.amplitude

    def mean_luminosity(self) -> float:
        """Cycle-averaged radiated power of one isolated element, W.

        For motion on one axis the trace-free tensor is ``I(t)(uu - 1/3)`` and
        ``Q_ij Q_ij = (2/3) I^2``, so

        .. code-block:: text

            P = (2/15)(G/c^5) <(d3I/dt3)^2> = (2/15)(G/c^5) M^2 w^6 (2 x0^2 A^2 + 8 A^4)

        Source: Blanchet, Living Rev. Relativ. 17:2 (2014), arXiv:1310.1528v4, eq. 4 (evaluated for
        this motion; checked against numerical cycle averaging in the tests)
        """
        m, w, a, x0 = self.total_mass, self.omega, self.amplitude, self.half_separation
        mean_sq = m**2 * w**6 * (2.0 * x0**2 * a**2 + 8.0 * a**4)
        return (2.0 / 15.0) * G_OVER_C5 * mean_sq


def largest_physical_element(
    mass: float,
    density: float,
    frequency: float,
    axis: ArrayLike,
    beta_max: float = SLOW_MOTION_LIMIT,
    extent_fraction: float = 0.095,
    max_reach: float = math.inf,
) -> CounterOscillator:
    """The strongest element of given mass that stays inside every validity limit.

    Amplitude is capped by ``v/c <= beta_max``; the outermost matter by
    ``extent_fraction`` of the 2f wavelength and by ``max_reach`` (half the array
    spacing, so that neighbouring elements cannot collide); spheres must not touch.

    Source: this project's own design rule, eq. n/a (constraint satisfaction, no new physics)

    Raises
    ------
    ValueError
        If no such element exists (the spheres alone exceed the wavelength limit).
    """
    for name, val in (("mass", mass), ("density", density), ("frequency", frequency)):
        if not math.isfinite(val) or val <= 0.0:
            raise ValueError(f"{name} must be positive and finite, got {val!r}")
    if not 0.0 < beta_max < 1.0:
        raise ValueError(f"beta_max must be in (0, 1), got {beta_max!r}")
    radius = (0.5 * mass / (4.0 / 3.0 * math.pi * density)) ** (1.0 / 3.0)
    reach = min(extent_fraction * c / (2.0 * frequency), max_reach)
    # x0 + A + R = reach and x0 - A >= R  =>  A <= reach/2 - R.
    # The 1e-9 keeps rounding from turning "just touching" into "overlapping".
    amp = min(beta_max * c / (2.0 * math.pi * frequency), (0.5 * reach - radius) * (1.0 - 1e-9))
    if amp <= 0.0:
        raise ValueError(
            f"no element of {mass:.3g} kg at {density:.4g} kg/m^3 fits at {frequency:.4g} Hz: "
            f"sphere radius {radius:.4g} m, allowed reach {reach:.4g} m"
        )
    return CounterOscillator(
        sphere=Sphere(radius=radius, density=density),
        half_separation=reach - amp - radius,
        amplitude=amp,
        frequency=frequency,
        axis=np.asarray(axis, dtype=np.float64),
    )


def strongest_physical_element(
    density: float,
    frequency: float,
    axis: ArrayLike,
    beta_max: float = SLOW_MOTION_LIMIT,
    extent_fraction: float = 0.095,
    max_reach: float = math.inf,
) -> CounterOscillator:
    """The :func:`largest_physical_element` of whichever mass radiates most.

    Heavier spheres raise ``M^2`` but are larger, which eats the stroke the
    wavelength limit leaves; the luminosity therefore peaks at an interior mass.
    The search is bounded Brent on ``log10(mass)`` between ``1e-12`` of the
    largest mass that fits at all and that mass itself.

    "Strongest" is within the speed (``beta_max``) and long-wave limits only.
    Material strength is not enforced: at the optimum the peak inertial stress
    ``rho R a`` is ~9.4e18 Pa at every frequency, far beyond any real material.

    Source: this project's own design rule, eq. n/a (a maximisation of
    :meth:`CounterOscillator.mean_luminosity`; no new physics)
    """
    from scipy.optimize import minimize_scalar

    for name, val in (("density", density), ("frequency", frequency)):
        if not math.isfinite(val) or val <= 0.0:
            raise ValueError(f"{name} must be positive and finite, got {val!r}")
    if not 0.0 < beta_max < 1.0:
        raise ValueError(f"beta_max must be in (0, 1), got {beta_max!r}")
    reach = min(extent_fraction * c / (2.0 * frequency), max_reach)
    # Spheres of radius reach/2 leave no stroke; the pair of them is the ceiling.
    log_hi = math.log10(2.0 * (4.0 / 3.0) * math.pi * density * (0.5 * reach) ** 3)
    log_lo = log_hi - 12.0

    def _build(log_m: float) -> CounterOscillator:
        return largest_physical_element(
            10.0**log_m, density, frequency, axis, beta_max, extent_fraction, max_reach
        )

    def _cost(log_m: float) -> float:
        try:
            return -math.log10(_build(log_m).mean_luminosity())
        except ValueError:
            return math.inf

    best = minimize_scalar(
        _cost, bounds=(log_lo, log_hi), method="bounded", options={"xatol": 1e-9}
    )
    return _build(float(best.x))


__all__ = [
    "LONG_WAVE_LIMIT",
    "SLOW_MOTION_LIMIT",
    "CounterOscillator",
    "SlowMotionAssumptionWarning",
    "SuperluminalSourceError",
    "largest_physical_element",
    "strongest_physical_element",
]
