# ADR 0009 — Solar-system engine: DE440 + EIH test particles, not Basilisk

- **Status:** Accepted
- **Date:** 2026-11-23
- **Arises from:** owner request — "Using Basilisk (or something similar, if you have a better idea),
  make a high fidelity model of the solar system and then add the array", maximum epistemic rigor

## Decision

`gwtb.solarsystem` reads JPL DE440 directly and integrates the array and the target as test
particles with the full Einstein-Infeld-Hoffmann (1PN) n-body acceleration, solar J2, Earth J2-J4,
solar frame dragging and 16 asteroid perturbers. REBOUND, NAIF CSPICE and JPL Horizons are
**oracles**, never dependencies.

## Why not Basilisk

1. **It does not run here.** `bsk` 2.12.2 installs, but Windows Smart App Control blocks its
   unsigned DLLs (CodeIntegrity events 3033/3077, 2026-11-23; policy state 1 = enforcing). That is a
   security control; it was not worked around.
2. **It would not have been the engine anyway.** Its gravity model, as documented, is Newtonian
   point masses plus spherical harmonics with planets read from SPICE. Relativity is absent. On
   DE440's own Mercury, omitting 1PN costs 11 460 km in 20 yr against this model's 330 m.

Basilisk's strength, spacecraft attitude and actuator dynamics, is not exercised by this model. If
element station-keeping is ever modelled, revisit; it would run on the Linux CI runner.

## Alternatives considered

| Option | For | Against |
|---|---|---|
| Basilisk | Asked for by name; mature | Blocked on this host; no relativity |
| ASSIST (REBOUND + DE441) | Closest published match to JPL's integrator | No Windows wheel; no compiler here |
| REBOUND alone | Runs; IAS15 is excellent | Its built-in gravity is Newtonian; no Windows `reboundx` wheel |
| astropy built-in ephemeris | Already installed | Analytic series, arcsecond-level; not high fidelity |
| **Own reader + own EIH** | Auditable equation by equation; Horizons-checkable | We own the correctness burden, hence four oracles |

## Two design choices that measurement forced

**Heliocentric-relative integration.** The first implementation integrated barycentrically. It
disagreed with Horizons by a common 766 m for Sedna *and* Quaoar in 20 yr. Cause: DE440's Sun is
pulled by the Kuiper belt and 327 further asteroids that this model lacks, so the Sun moved and the
particle did not (~4e-15 m/s², measured directly). Integrating relative to the Sun, with the Sun's
acceleration computed from *exactly the modelled bodies*, removes it.

**Half-day step cap in the N-body mode.** SciPy's error norm is an RMS over all components and
diluted the Moon: 158 m from REBOUND after 10 yr, against a 100 m threshold fixed beforehand. Capped:
1.8 m. The threshold was not moved.

## Reversal conditions

- A dependency-free way to run ASSIST on this host (it would then replace our integrator as engine).
- A requirement for accuracy below ~100 m over decades: the omitted 327 asteroids and Kuiper belt
  would have to be added.
- Trajectories passing within ~10 Earth radii, where tesseral harmonics and pole precession matter.
