"""Benchmarks of the solar-system environment against independent references.

References, and what each one can and cannot show:

- **JPL Horizons** (``tests/fixtures/horizons_states.json``): independent code,
  same underlying masses. Shows the equations and integrator are right.
- **DE440 itself**, used as the truth trajectory for a planet treated as a
  particle: the only oracle here sensitive to solar J2 and frame dragging.
- **Closed forms**: perihelion advance, Kepler GW luminosity, the equilateral
  three-body solution.

REBOUND and CSPICE comparisons live in ``tools/solarsystem_oracles.py`` (they need
packages CI does not install); their results are in ``docs/solarsystem/oracles.json``.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pytest

from gwtb.core.constants import AU, c
from gwtb.solarsystem.background import instantaneous_luminosity, kepler_luminosity
from gwtb.solarsystem.ephemeris import DAY_S, Ephemeris, jd_tdb_to_seconds
from gwtb.solarsystem.forces import HORIZONS_COMPAT, ForceModel, gravity_gradient
from gwtb.solarsystem.propagation import (
    linear_response,
    propagate_nbody,
    propagate_particle,
    propagate_with_stm,
)
from gwtb.solarsystem.sites import sun_earth_l4

YEAR = 365.25 * DAY_S
T0 = jd_tdb_to_seconds(2462502.5)  # 2030-01-01 TDB
FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "horizons_states.json"
HORIZONS = json.loads(FIXTURE.read_text(encoding="utf-8"))
SMALL = [k for k in HORIZONS if len(k) >= 4]
#: Objects whose Horizons solution is purely gravitational.
GRAVITATIONAL = [k for k in SMALL if not HORIZONS[k]["nongravitational"]]


@pytest.fixture(scope="module")
def eph() -> Ephemeris:
    return Ephemeris()


def _states(key: str) -> tuple[np.ndarray, np.ndarray]:
    rows = HORIZONS[key]["states"]
    t = np.array([jd_tdb_to_seconds(r["jd_tdb"]) for r in rows])
    return t, np.array([r["km_kms"] for r in rows]) * 1.0e3


def _residuals(eph: Ephemeris, key: str, model: ForceModel) -> np.ndarray:
    t, x = _states(key)
    tr = propagate_particle(eph, t[0], x[0, :3], x[0, 3:], t[1:], model)
    return np.linalg.norm(tr.position - x[1:, :3], axis=1)


# --- Horizons ------------------------------------------------------------------


def test_the_fixture_covers_what_it_says() -> None:
    """Absence must be loud: 8 objects, exactly one excluded for a stated reason."""
    assert len(SMALL) == 8
    assert [HORIZONS[k]["name"][:11] for k in SMALL if k not in GRAVITATIONAL] == ["1566 Icarus"]
    assert all(HORIZONS[k]["small_perturbers"].startswith("Yes") for k in SMALL)


@pytest.mark.parametrize("key", GRAVITATIONAL)
def test_horizons_agreement_with_horizons_own_simplifications(eph: Ephemeris, key: str) -> None:
    """Measured 2026-11-23: worst 9.8 mm / 0.19 m / 4.6 m / 29 m / 40 m at
    10 d / 1 / 5 / 10 / 20 yr. Bounds are those, rounded up by about half."""
    r = _residuals(eph, key, HORIZONS_COMPAT)
    assert np.all(r < np.array([0.02, 0.3, 8.0, 45.0, 60.0])), r


@pytest.mark.parametrize("key", GRAVITATIONAL)
def test_horizons_agreement_of_the_full_model(eph: Ephemeris, key: str) -> None:
    """The complete model differs from Horizons by Horizons' omissions, < 1.1 km in 20 yr."""
    r = _residuals(eph, key, ForceModel())
    assert np.all(r < np.array([0.02, 8.0, 120.0, 400.0, 1200.0])), r


def test_omitting_relativity_is_visible_against_horizons(eph: Ephemeris) -> None:
    """Negative control: the agreement above is not insensitive to the physics."""
    r = _residuals(eph, "2000433", ForceModel(relativity=False))
    assert r[1] > 3.0e4  # Eros, 1 yr: 41 km


def test_omitting_asteroids_is_visible_against_horizons() -> None:
    r = _residuals(Ephemeris(include_asteroids=False), "2003666", HORIZONS_COMPAT)
    assert r[1] > 100.0  # Holman, 1 yr: 351 m


def test_planet_positions_match_horizons_de441(eph: Ephemeris) -> None:
    """DE440 vs DE441: cm for planets; the Moon's known few-metre difference."""
    for key, name, tol in (
        ("10", "sun", 1e-2),
        ("399", "earth", 0.1),
        ("301", "moon", 6.0),
        ("5", "jupiter", 1e-2),
        ("6", "saturn", 1e-2),
        ("8", "neptune", 1e-2),
    ):
        t, x = _states(key)
        for tt, xx in zip(t, x, strict=True):
            d = eph.states(float(tt)).position[eph.index(name)] - xx[:3]
            assert np.linalg.norm(d) < tol, name


# --- DE440 as truth ------------------------------------------------------------


def _planet_as_particle(name: str, model: ForceModel, years: float) -> float:
    """Propagate a planet as a particle; its mass is moved onto the Sun's GM so
    that the two-body parameter GM_sun + GM_planet is right."""
    e = Ephemeris()
    i = e.index(name)
    s = e.states(T0)
    gm = e.gm.copy()
    gm[0] += gm[i]
    gm[i] = 0.0
    e.gm = gm
    te = T0 + years * YEAR
    tr = propagate_particle(e, T0, s.position[i], s.velocity[i], [te], model)
    return float(np.linalg.norm(tr.position[0] - e.states(te).position[i]))


def test_mercury_pins_solar_j2_and_frame_dragging() -> None:
    """Measured over 20 yr: full 330 m; no Lense-Thirring 425 m; no J2 4.16 km; no 1PN 11 460 km."""
    full = _planet_as_particle("mercury", ForceModel(), 20.0)
    assert full < 500.0
    assert _planet_as_particle("mercury", ForceModel(sun_j2=False), 20.0) > 8.0 * full
    assert _planet_as_particle("mercury", ForceModel(lense_thirring=False), 20.0) > 1.15 * full
    assert _planet_as_particle("mercury", ForceModel(relativity=False), 20.0) > 1.0e4 * full


def test_nbody_reproduces_de440(eph: Ephemeris) -> None:
    """Self-consistent EIH from DE440 states. Measured 1 yr heliocentric: Venus 20 m,
    Mercury 190 m (no solar J2 here), Mars 38 m, Jupiter 47 m, Saturn 5 m."""
    s = eph.states(T0)
    te = T0 + YEAR
    p, _ = propagate_nbody(T0, s.position, s.velocity, s.gm, [te])
    ref = eph.states(te).position
    for name, tol in (
        ("mercury", 300.0),
        ("venus", 40.0),
        ("mars", 60.0),
        ("jupiter", 80.0),
        ("saturn", 15.0),
        ("neptune", 120.0),
    ):
        i = eph.index(name)
        assert np.linalg.norm((p[0, i] - p[0, 0]) - (ref[i] - ref[0])) < tol, name


# --- closed forms ----------------------------------------------------------------


def test_perihelion_advance_matches_the_closed_form() -> None:
    """EIH two-body: 6 pi GM / (c^2 a (1 - e^2)) per orbit.

    Sampled once per revolution at (very nearly) the same orbital phase, where the
    osculating ellipse's periodic 1PN wobble cancels and only the secular part is left.
    """
    gm, a, e = 1.3271244e20, 2.0e10, 0.4
    rp = a * (1.0 - e)
    vp = math.sqrt(gm * (1.0 + e) / (1.0 - e) / a)
    period = 2.0 * math.pi * math.sqrt(a**3 / gm)
    n = 20
    p, v = propagate_nbody(
        0.0,
        np.array([[0.0, 0.0, 0.0], [rp, 0.0, 0.0]]),
        np.array([[0.0, 0.0, 0.0], [0.0, vp, 0.0]]),
        np.array([gm, 0.0]),
        [n * period],
        max_step=np.inf,
    )
    r, w = p[0, 1] - p[0, 0], v[0, 1] - v[0, 0]
    ecc = np.cross(w, np.cross(r, w)) / gm - r / np.linalg.norm(r)
    advance = math.atan2(ecc[1], ecc[0]) / n
    assert advance == pytest.approx(6.0 * math.pi * gm / (c**2 * a * (1.0 - e**2)), rel=2e-3)


def test_l4_is_exact_in_the_three_body_problem(eph: Ephemeris) -> None:
    """Sun + (Earth+Moon) + massless L4 particle stays equilateral on the *elliptic* orbit."""
    s = eph.states(T0)
    e, m = eph.index("earth"), eph.index("moon")
    w = s.gm[e] + s.gm[m]
    emb = (s.gm[e] * s.position[e] + s.gm[m] * s.position[m]) / w
    emb_v = (s.gm[e] * s.velocity[e] + s.gm[m] * s.velocity[m]) / w
    x4, v4 = sun_earth_l4(eph, T0)
    p, _ = propagate_nbody(
        T0,
        np.array([s.position[0], emb, x4]),
        np.array([s.velocity[0], emb_v, v4]),
        np.array([s.gm[0], w, 0.0]),
        T0 + np.array([0.5, 1.0, 2.0]) * YEAR,
        relativity=False,
    )
    for k in range(3):
        d1 = np.linalg.norm(p[k, 1] - p[k, 0])
        assert np.linalg.norm(p[k, 2] - p[k, 0]) == pytest.approx(d1, rel=1e-9)
        assert np.linalg.norm(p[k, 2] - p[k, 1]) == pytest.approx(d1, rel=1e-9)


def test_l4_leads_earth(eph: Ephemeris) -> None:
    x, _ = sun_earth_l4(eph, T0)
    s = eph.states(T0)
    later = eph.states(T0 + 60.0 * DAY_S)
    e = eph.index("earth")
    r4 = x - s.position[0]
    now, then = s.position[e] - s.position[0], later.position[e] - later.position[0]

    def angle(a: np.ndarray, b: np.ndarray) -> float:
        return math.acos(float(a @ b / np.linalg.norm(a) / np.linalg.norm(b)))

    assert angle(r4, now) == pytest.approx(math.radians(60.0), abs=2e-4)
    assert angle(r4, then) < math.radians(3.0)  # Earth arrives there ~61 days later


def test_sun_jupiter_gravitational_luminosity(eph: Ephemeris) -> None:
    """5.29 kW from raw DE440 states against the Kepler closed form."""
    ts = np.linspace(T0, T0 + 11.862 * YEAR, 2000)
    got = float(np.mean([instantaneous_luminosity(eph, t, ("sun", "jupiter")) for t in ts]))
    j = eph.index("jupiter")
    want = kepler_luminosity(float(eph.gm[0]), float(eph.gm[j]), 5.2029 * AU, 0.0484)
    assert got == pytest.approx(want, rel=2e-3)
    assert 5.2e3 < got < 5.4e3


def test_sun_earth_gravitational_luminosity(eph: Ephemeris) -> None:
    ts = np.linspace(T0, T0 + YEAR, 3000)
    got = float(np.mean([instantaneous_luminosity(eph, t, ("sun", "earth", "moon")) for t in ts]))
    gm = float(eph.gm[eph.index("earth")] + eph.gm[eph.index("moon")])
    assert got == pytest.approx(kepler_luminosity(float(eph.gm[0]), gm, AU, 0.0167), rel=1e-3)


# --- linearised dynamics ------------------------------------------------------------


X = np.array([2.0 * AU, 0.3 * AU, 0.1 * AU])
V = np.array([-1.0e3, 1.9e4, 3.0e3])


def test_round_trip(eph: Ephemeris) -> None:
    s = eph.states(T0)
    x, v = X + s.position[0], V + s.velocity[0]
    te = T0 + 10.0 * YEAR
    out = propagate_particle(eph, T0, x, v, [te])
    back = propagate_particle(eph, te, out.position[0], out.velocity[0], [T0])
    assert np.linalg.norm(back.position[0] - x) < 50.0


def test_stm_matches_finite_differences_and_is_symplectic(eph: Ephemeris) -> None:
    s = eph.states(T0)
    x, v = X + s.position[0], V + s.velocity[0]
    te = [T0 + 300.0 * DAY_S]
    _, phi = propagate_with_stm(eph, T0, x, v, te)
    for k, h in ((0, 1.0e6), (2, 1.0e6), (4, 0.1), (5, 0.1)):
        d = np.zeros(6)
        d[k] = h
        a = propagate_particle(eph, T0, x + d[:3], v + d[3:], te)
        b = propagate_particle(eph, T0, x - d[:3], v - d[3:], te)
        col = np.concatenate([a.position[0] - b.position[0], a.velocity[0] - b.velocity[0]]) / (
            2.0 * h
        )
        assert np.linalg.norm(phi[0, :3, k] - col[:3]) < 3e-7 * np.linalg.norm(col[:3])
    unit = 300.0 * DAY_S
    scale = np.diag([1.0, 1.0, 1.0, unit, unit, unit])
    m = scale @ phi[0] @ np.linalg.inv(scale)
    j = np.block([[np.zeros((3, 3)), np.eye(3)], [-np.eye(3), np.zeros((3, 3))]])
    assert np.abs(m.T @ j @ m - j).max() < 1e-8


@pytest.mark.parametrize("magnitude", [1e-3, 1e-45])
def test_linear_response_is_scale_free(eph: Ephemeris, magnitude: float) -> None:
    """A forcing 37 decades below one ulp of position still yields full relative accuracy."""
    s = eph.states(T0)
    x, v = X + s.position[0], V + s.velocity[0]
    te = [T0 + 300.0 * DAY_S]
    u = np.array([0.6, 0.0, 0.8])
    _, dx = linear_response(eph, T0, x, v, te, lambda _t, _x: magnitude * u, magnitude)
    _, ref = linear_response(eph, T0, x, v, te, lambda _t, _x: 1.0 * u, 1.0)
    np.testing.assert_allclose(dx / magnitude, ref, rtol=1e-9)


def test_linear_response_has_the_right_sign_and_size(eph: Ephemeris) -> None:
    """One day of constant push: dx = a t^2 / 2 and dv = a t, to the tide's 1e-7."""
    s = eph.states(T0)
    a = np.array([3.0e-30, -1.0e-30, 2.0e-30])
    te = [T0 + DAY_S]
    _, dx = linear_response(
        eph, T0, X + s.position[0], V + s.velocity[0], te, lambda _t, _x: a, 4e-30
    )
    np.testing.assert_allclose(dx[0, :3], 0.5 * a * DAY_S**2, rtol=1e-4)
    np.testing.assert_allclose(dx[0, 3:], a * DAY_S, rtol=1e-4)


def test_gradient_is_tracefree_and_matches_differences(eph: Ephemeris) -> None:
    from gwtb.solarsystem.forces import NEWTONIAN, acceleration

    s = eph.states(T0)
    x = X + s.position[0]
    g = gravity_gradient(eph, T0, x)
    assert abs(np.trace(g)) < 1e-14 * np.abs(g).max()
    np.testing.assert_allclose(g, g.T, rtol=1e-12)
    h = 1.0e6
    for k in range(3):
        d = np.zeros(3)
        d[k] = h
        num = (
            acceleration(eph, T0, x + d, V, NEWTONIAN) - acceleration(eph, T0, x - d, V, NEWTONIAN)
        ) / (2.0 * h)
        np.testing.assert_allclose(g[:, k], num, rtol=0, atol=1e-6 * np.abs(g).max())
