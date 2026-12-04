"""Unit tests of gwtb.solarsystem: ephemeris reader, forces, emitters, engagement."""

from __future__ import annotations

import hashlib
import json
import math
import re
import warnings
from decimal import Decimal, localcontext
from pathlib import Path

import numpy as np
import pytest

from gwtb.array.geometry import planar_array
from gwtb.bodies.multipole import LongWavelengthAssumptionWarning
from gwtb.bodies.sphere import Sphere
from gwtb.core.constants import AU, G, c
from gwtb.solarsystem.background import kepler_luminosity, newtonian_jerks
from gwtb.solarsystem.emitter import (
    SLOW_MOTION_LIMIT,
    CounterOscillator,
    SlowMotionAssumptionWarning,
    SuperluminalSourceError,
    largest_physical_element,
    strongest_physical_element,
)
from gwtb.solarsystem.engagement import (
    coherent_gain,
    differential_path,
    focused_strain,
    mean_flux_at_focus,
    solve_light_time,
    transverse_axis,
    tt_fraction,
    wave_flux,
)
from gwtb.solarsystem.ephemeris import (
    ASTEROID_IDS,
    DAY_S,
    N_MAJOR,
    R_EARTH,
    R_SUN,
    Ephemeris,
    EphemerisRangeError,
    jd_tdb_to_seconds,
    kernel_dir,
    read_gm_table,
    seconds_to_jd_tdb,
)
from gwtb.solarsystem.forces import (
    EARTH_POLE,
    J2_EARTH,
    J2_SUN,
    NEWTONIAN,
    SUN_POLE,
    ForceModel,
    acceleration,
    gravity_gradient,
    nbody_acceleration,
)
from gwtb.solarsystem.propagation import propagate_nbody, propagate_particle
from gwtb.solarsystem.sites import (
    circular_site,
    collapse_time,
    ecliptic_to_icrf,
    formation_free_drift,
    holding_acceleration,
    propagate_path,
    synthetic_impactor,
)
from gwtb.source.conservation import audit
from gwtb.source.quadrupole import luminosity, strain_tt

T0 = jd_tdb_to_seconds(2462502.5)
Z = np.array([0.0, 0.0, 1.0])
ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def eph() -> Ephemeris:
    return Ephemeris()


# --- data provenance -------------------------------------------------------------


def test_kernels_match_their_recorded_checksums() -> None:
    """data/README.md records each kernel's SHA-256; the files must be those files."""
    text = (ROOT / "data" / "README.md").read_text(encoding="utf-8")
    recorded = dict(re.findall(r"`([\w.]+)`.*?`([0-9a-f]{64})`", text))
    files = {p.name for p in kernel_dir().iterdir() if p.is_file()}
    assert files == set(recorded)
    for name, want in recorded.items():
        assert hashlib.sha256((kernel_dir() / name).read_bytes()).hexdigest() == want, name


def test_spk_files_are_whole_daf_records() -> None:
    """jplephem's excerpt writer omits the padding NAIF's toolkit requires; CSPICE then
    cannot read the last segment (Earth). Found 2026-11-23, fixed by padding."""
    for p in kernel_dir().glob("*.bsp"):
        assert p.stat().st_size % 1024 == 0, p.name


def test_physics_table_matches_the_results_file() -> None:
    """PHYSICS.md section 11.6 quotes docs/solarsystem/results.json; they must agree."""
    res = json.loads((ROOT / "docs" / "solarsystem" / "results.json").read_text("utf-8"))
    text = (ROOT / "docs" / "PHYSICS.md").read_text("utf-8")
    rows = {
        "100 kHz drive, decades short": "100 kHz",
        "1 kHz drive, decades short": "1 kHz",
        "1 MHz drive (2×10⁶ kg elements), decades short": "1 MHz (light)",
    }
    need = res["threat"]["required_miss_m"]
    for label, drive in rows.items():
        want = [f"{res[s]['drives'][drive]['decades_short']:.1f}" for s in ("l4", "outer")]
        line = next(q for q in text.splitlines() if q.startswith(f"| {label}"))
        assert [c_.strip(" *") for c_ in line.split("|")[2:4]] == want, label
    grav = [
        math.log10(need / res[s]["gravity_tractor_at_range"]["encounter_plane_displacement_m"])
        for s in ("l4", "outer")
    ]
    line = next(q for q in text.splitlines() if q.startswith("| Array's static gravity"))
    assert [c_.strip(" *") for c_ in line.split("|")[2:4]] == [f"{q:.1f}" for q in grav]
    hours = [
        res["l4"]["formation"]["by_drive"][d]["unattended_hours_to_first_contact"]
        for d in ("1 kHz", "100 kHz", "1 MHz (light)")
    ]
    assert f"{hours[0]:.1f} / {hours[1]:.1f} / {hours[2]:.0f} h" in text


# --- ephemeris --------------------------------------------------------------------


def test_reader_matches_jplephem(eph: Ephemeris) -> None:
    from jplephem.spk import SPK

    rng = np.random.default_rng(7)
    with SPK.open(str(kernel_dir() / "de440_2029_2060.bsp")) as k:
        for jd in rng.uniform(2462140.0, 2473450.0, 25):
            s = eph.states(jd_tdb_to_seconds(jd))
            for name, chain in (
                ("sun", [(0, 10)]),
                ("earth", [(0, 3), (3, 399)]),
                ("moon", [(0, 3), (3, 301)]),
                ("pluto", [(0, 9)]),
            ):
                p = sum(k[leg].compute_and_differentiate(jd)[0] for leg in chain) * 1e3
                v = sum(k[leg].compute_and_differentiate(jd)[1] for leg in chain) * 1e3 / DAY_S
                i = eph.index(name)
                # JD carries 4e-5 s of FP64 quantisation: 2 m at Mercury's speed, so
                # the comparison tolerance is set by the time argument, not the reader.
                assert np.linalg.norm(s.position[i] - p) < 3.0
                assert np.linalg.norm(s.velocity[i] - v) < 1e-6


def test_velocity_is_the_derivative_of_position(eph: Ephemeris) -> None:
    h = 600.0
    a, b, s = eph.states(T0 - h), eph.states(T0 + h), eph.states(T0)
    num = (b.position - a.position) / (2 * h)
    assert np.abs(num - s.velocity).max() < 2e-2  # truncation ~ h^2 * jerk / 6, Moon worst


def test_barycentre_is_near_the_origin(eph: Ephemeris) -> None:
    s = eph.states(T0)
    com = s.gm @ s.position / s.gm.sum()
    # Omitted minor bodies (Kuiper belt, small asteroids) move it ~100 km (Park 2021 s.2.2).
    assert np.linalg.norm(com) < 5.0e5


def test_out_of_range_raises_and_never_extrapolates(eph: Ephemeris) -> None:
    for t in (eph.t_min - 1.0, eph.t_max + 1.0):
        with pytest.raises(EphemerisRangeError):
            eph.states(t)
    eph.states(eph.t_min)
    eph.states(eph.t_max)


def test_body_list_is_complete(eph: Ephemeris) -> None:
    assert len(eph.names) == N_MAJOR + len(ASTEROID_IDS) == 27
    assert np.all(eph.gm > 0.0)
    assert len(Ephemeris(include_asteroids=False).names) == N_MAJOR


def test_gm_table_matches_the_published_de440_values() -> None:
    """Park et al. (2021) Table 2, km^3/s^2, transcribed independently of the kernel."""
    gm = read_gm_table(kernel_dir() / "gm_de440.tpc")
    for naif, want in {
        10: 132712440041.279419,
        1: 22031.868551,
        2: 324858.592000,
        399: 398600.435507,
        301: 4902.800118,
        4: 42828.375816,
        5: 126712764.100000,
        6: 37940584.841800,
        7: 5794556.400000,
        8: 6836527.100580,
        9: 975.500000,
    }.items():
        assert gm[naif] / 1e9 == pytest.approx(want, rel=2e-10, abs=0.0), naif


def test_gm_parser_fails_loudly(tmp_path: Path) -> None:
    p = tmp_path / "x.tpc"
    p.write_text("nothing here", encoding="utf-8")
    with pytest.raises(ValueError, match="no GM values"):
        read_gm_table(p)


def test_jd_round_trip() -> None:
    assert seconds_to_jd_tdb(jd_tdb_to_seconds(2469583.5)) == 2469583.5


# --- forces ----------------------------------------------------------------------


def test_newtonian_limit(eph: Ephemeris) -> None:
    s = eph.states(T0)
    x = s.position[0] + np.array([1.3 * AU, -0.4 * AU, 0.2 * AU])
    d = s.position - x
    want = (s.gm[:, None] * d / np.linalg.norm(d, axis=1)[:, None] ** 3).sum(axis=0)
    np.testing.assert_allclose(acceleration(eph, T0, x, np.zeros(3), NEWTONIAN), want, rtol=1e-13)


@pytest.mark.parametrize(
    ("which", "body", "radius", "j2", "pole"),
    [
        ("sun_j2", "sun", R_SUN, J2_SUN, SUN_POLE),
        ("earth_zonals", "earth", R_EARTH, None, EARTH_POLE),
    ],
)
def test_zonal_term_is_the_gradient_of_its_potential(
    eph: Ephemeris, which: str, body: str, radius: float, j2: float | None, pole: np.ndarray
) -> None:
    """Differentiate U = -GM/r sum J_n (R/r)^n P_n(sin phi) numerically, at 3 radii out."""
    from gwtb.solarsystem.ephemeris import J3_EARTH, J4_EARTH

    js = [J2_SUN, 0.0, 0.0] if body == "sun" else [J2_EARTH, J3_EARTH, J4_EARTH]
    s = eph.states(T0)
    i = eph.index(body)
    off = 3.0 * radius * np.array([0.48, -0.6, 0.64])

    def u(d: np.ndarray) -> float:
        r = float(np.linalg.norm(d))
        sp = float(d @ pole) / r
        p = [
            0.5 * (3 * sp**2 - 1),
            0.5 * (5 * sp**3 - 3 * sp),
            0.125 * (35 * sp**4 - 30 * sp**2 + 3),
        ]
        return float(
            -s.gm[i] / r * sum(j * (radius / r) ** (n + 2) * p[n] for n, j in enumerate(js))
        )

    h = radius * 1e-4
    grad = np.array(
        [(u(off + h * e) - u(off - h * e)) / (2 * h) for e in np.eye(3)], dtype=np.float64
    )
    on = {"relativity": False, "sun_j2": False, "earth_zonals": False, "lense_thirring": False}
    x = s.position[i] + off
    with_term = acceleration(eph, T0, x, np.zeros(3), ForceModel(**{**on, which: True}))
    without = acceleration(eph, T0, x, np.zeros(3), NEWTONIAN)
    # The difference of two ~GM/r^2 vectors: absolute floor is eps*GM/r^2.
    floor = 4e-16 * float(np.linalg.norm(without))
    np.testing.assert_allclose(
        with_term - without, grad, rtol=0, atol=1e-6 * float(np.linalg.norm(grad)) + 4 * floor
    )


def _eih_reference(x: np.ndarray, v: np.ndarray, mu: np.ndarray, i: int) -> np.ndarray:
    """Independent transcription of Holman et al. (2023), arXiv:2303.16246, eq. 2 (its LaTeX).

    Written from that paper, not from forces.py (which follows Folkner eq. 27), with
    beta and gamma left symbolic so each coefficient is visible. Returns the full
    acceleration minus the Newtonian sum.
    """
    beta = gamma = 1.0
    n = len(mu)

    def dist(p: int, q: int) -> float:
        return float(np.linalg.norm(x[p] - x[q]))

    newton = [
        sum(mu[k] * (x[k] - x[j]) / dist(j, k) ** 3 for k in range(n) if k != j) for j in range(n)
    ]
    out = np.zeros(3)
    for j in range(n):
        if j == i:
            continue
        r = dist(i, j)
        curly = (
            -2 * (beta + gamma) * sum(mu[q] / dist(i, q) for q in range(n) if q != i)
            - (2 * beta - 1) * sum(mu[k] / dist(j, k) for k in range(n) if k != j)
            + gamma * (v[i] @ v[i])
            + (1 + gamma) * (v[j] @ v[j])
            - 2 * (1 + gamma) * (v[i] @ v[j])
            - 1.5 * ((x[i] - x[j]) @ v[j] / r) ** 2
            + 0.5 * (x[j] - x[i]) @ newton[j]
        )
        out += mu[j] * (x[j] - x[i]) / r**3 * curly
        out += (
            mu[j]
            / r**3
            * ((x[i] - x[j]) @ ((2 + 2 * gamma) * v[i] - (1 + 2 * gamma) * v[j]))
            * (v[i] - v[j])
        )
        out += (3 + 4 * gamma) / 2 * mu[j] * newton[j] / r
    return out / c**2


def test_eih_matches_an_independent_transcription() -> None:
    """Every coefficient, including source-velocity terms the planets barely exercise.

    Mutation testing (2026-11-23) showed the Horizons benchmarks cannot see a wrong
    v_j^2 or (r.v_j)^2 coefficient: the Sun moves at 13 m/s. Here all bodies are fast.
    """
    rng = np.random.default_rng(3)
    x = rng.normal(size=(5, 3)) * AU
    v = rng.normal(size=(5, 3)) * 3.0e6
    mu = np.array([1.3e20, 4e19, 2e19, 8e19, 0.0])
    full = nbody_acceleration(x, v, mu)
    newt = nbody_acceleration(x, v, mu, relativity=False)
    for i in range(5):
        want = _eih_reference(x, v, mu, i)
        np.testing.assert_allclose(full[i] - newt[i], want, rtol=0, atol=1e-9 * np.abs(want).max())


def test_mutual_newtonian_forces_conserve_momentum(eph: Ephemeris) -> None:
    s = eph.states(T0)
    a = nbody_acceleration(s.position, s.velocity, s.gm, relativity=False)
    f = s.gm[:, None] * a
    assert np.linalg.norm(f.sum(axis=0)) < 1e-12 * np.abs(f).max()


def test_relativity_is_the_expected_size(eph: Ephemeris) -> None:
    """1PN/Newtonian ~ a few GM/(c^2 r): ~3e-8 at 1 AU."""
    s = eph.states(T0)
    x = s.position[0] + np.array([AU, 0.0, 0.0])
    v = s.velocity[0] + np.array([0.0, 2.98e4, 0.0])
    off = ForceModel(relativity=False)
    d = acceleration(eph, T0, x, v) - acceleration(eph, T0, x, v, off)
    ratio = np.linalg.norm(d) / np.linalg.norm(acceleration(eph, T0, x, v, off))
    assert 1e-8 < ratio < 1e-7


def test_solar_pole_inclination_rejects_the_folkner_typo() -> None:
    """ERR-003: the Sun's equator is inclined 7.25 deg to the ecliptic."""
    k = ecliptic_to_icrf([0.0, 0.0, 1.0])
    assert math.degrees(math.acos(float(SUN_POLE @ k))) == pytest.approx(7.25, abs=0.01)
    ra, dec = math.radians(268.13), math.radians(63.87)
    typo = np.array([math.cos(dec) * math.cos(ra), math.cos(dec) * math.sin(ra), math.sin(dec)])
    assert abs(math.degrees(math.acos(float(typo @ k))) - 7.25) > 4.0


@pytest.mark.parametrize("bad", [np.zeros(2), np.zeros(3, dtype=np.float32)])
def test_force_inputs_are_validated(eph: Ephemeris, bad: np.ndarray) -> None:
    good = np.array([AU, 0.0, 0.0])
    with pytest.raises((ValueError, TypeError)):
        acceleration(eph, T0, bad, good)
    with pytest.raises((ValueError, TypeError)):
        gravity_gradient(eph, T0, bad)
    with pytest.raises((ValueError, TypeError)):
        nbody_acceleration(bad, bad, np.ones(1))


def test_propagation_rejects_bad_input(eph: Ephemeris) -> None:
    x = np.array([AU, 0.0, 0.0])
    with pytest.raises(ValueError, match="monotonic"):
        propagate_particle(eph, T0, x, x * 0, [T0 + 10.0, T0 - 10.0])
    with pytest.raises(ValueError, match="non-empty"):
        propagate_particle(eph, T0, x, x * 0, [])
    with pytest.raises(ValueError, match="shapes|shape"):
        propagate_nbody(T0, x, x, np.ones(2), [T0 + 1.0])
    with pytest.raises(EphemerisRangeError):
        propagate_particle(eph, eph.t_max - 10.0, x, x * 0, [eph.t_max + 10.0])


# --- emitters ---------------------------------------------------------------------


def _el(**kw: object) -> CounterOscillator:
    base: dict[str, object] = {
        "sphere": Sphere(radius=17.4, density=22590.0),
        "half_separation": 77.0,
        "amplitude": 47.0,
        "frequency": 1.0e5,
        "axis": Z,
    }
    return CounterOscillator(**{**base, **kw})  # type: ignore[arg-type]


def test_the_paper_scoping_rod_at_1_mhz_is_superluminal() -> None:
    """The former PHYSICS.md section 8 '10^9 kg, 1 km, 1 MHz' row (removed by T-15.9): 10.5 c."""
    assert 2.0 * math.pi * 1.0e6 * 500.0 / c == pytest.approx(10.479, rel=1e-3, abs=0.0)
    with pytest.raises(SuperluminalSourceError, match=r"10\.5 c"):
        _el(half_separation=600.0, amplitude=500.0, frequency=1.0e6)


def test_validity_limits_warn() -> None:
    with pytest.warns(SlowMotionAssumptionWarning):
        _el(half_separation=120.0, amplitude=100.0)
    with pytest.warns(LongWavelengthAssumptionWarning):
        _el(half_separation=200.0)


def test_spheres_may_not_overlap() -> None:
    with pytest.raises(ValueError, match="collide"):
        _el(half_separation=60.0)


@pytest.mark.parametrize("field", ["half_separation", "amplitude", "frequency"])
def test_bad_scalars_rejected(field: str) -> None:
    for bad in (0.0, -1.0, math.nan, math.inf):
        with pytest.raises(ValueError, match=field):
            _el(**{field: bad})


def test_element_conserves_momentum_at_every_phase() -> None:
    el = _el()
    for t in np.linspace(0.013, 0.97, 9) / el.frequency:
        m, x, v, a, j = el.kinematics(float(t))
        assert audit(m, a).is_conserving
        # Exact by construction: equal masses, mirror-image states. Checked
        # elementwise, because `m @ q` goes through BLAS, and a fused
        # multiply-add kernel (OpenBLAS on Linux CI) leaves a residual of
        # ~1e-18 relative even when the true sum is exactly zero.
        assert m[0] == m[1]
        for q in (x, v, a, j):
            assert np.array_equal(q[1], -q[0])
            scale = float(np.abs(m) @ np.abs(q).sum(axis=1))
            assert np.linalg.norm(m @ q) <= 4 * np.finfo(float).eps * scale


def test_kinematics_are_consistent_derivatives() -> None:
    el = _el(phase=0.4)
    t, h = 0.23 / el.frequency, 1e-4 / el.frequency
    _, _, v, a, j = el.kinematics(t)
    plus, minus = el.kinematics(t + h), el.kinematics(t - h)
    for k, want in ((1, v), (2, a), (3, j)):
        np.testing.assert_allclose((plus[k] - minus[k]) / (2 * h), want, rtol=1e-6)


def test_line_amplitudes_match_a_fourier_transform() -> None:
    el = _el()
    n = 64
    tt = np.arange(n) / n / el.frequency
    # zz component of Q is (2/3) I for axis z.
    i2 = np.array([el.q_ddot(float(t))[2, 2] * 1.5 for t in tt])
    f = np.abs(np.fft.rfft(i2)) * 2.0 / n
    a1, a2 = el.line_amplitudes()
    assert f[1] == pytest.approx(a1, rel=1e-12, abs=0.0)
    assert f[2] == pytest.approx(a2, rel=1e-12, abs=0.0)
    assert f[3:].max() < 1e-12 * a1


def test_mean_luminosity_matches_cycle_average() -> None:
    el = _el(phase=1.1)
    tt = np.arange(64) / 64.0 / el.frequency
    num = float(np.mean([luminosity(el.q_dddot(float(t))) for t in tt]))
    assert el.mean_luminosity() == pytest.approx(num, rel=1e-12, abs=0.0)


def test_largest_element_is_inside_every_limit_and_silent() -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        for f, mass in ((1.0e3, 1e9), (1.0e5, 1e9), (1.0e6, 2e6)):
            el = largest_physical_element(mass, 22590.0, f, Z, max_reach=562.5)
            assert el.total_mass == pytest.approx(mass, rel=1e-12, abs=0.0)
            assert el.peak_beta <= 0.1 + 1e-12
            assert el.half_separation + el.amplitude + el.sphere.radius <= 562.5 + 1e-6


def test_strongest_element_beats_every_mass_on_a_grid_and_obeys_the_limits() -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        best = strongest_physical_element(22590.0, 1.0e6, Z)
    p_best = best.mean_luminosity()
    grid = []
    for m in np.logspace(4.0, 9.0, 2001):
        try:
            grid.append(largest_physical_element(float(m), 22590.0, 1.0e6, Z).mean_luminosity())
        except ValueError:
            continue
    assert p_best >= max(grid) * (1.0 - 1e-9)
    assert p_best == pytest.approx(max(grid), rel=1e-5, abs=0.0)
    assert 1.0e5 < best.total_mass < 1.0e9  # interior optimum, not a bound
    assert best.peak_beta <= 0.1 + 1e-12
    reach = best.half_separation + best.amplitude + best.sphere.radius
    assert reach <= 0.095 * c / 2.0e6 * (1.0 + 1e-12)


def test_strongest_element_power_scales_as_inverse_fourth_power_of_frequency() -> None:
    """Every length scales as 1/f and mass as 1/f^3, so P ~ m^2 L^4 w^6 ~ f^-4."""
    p5 = strongest_physical_element(22590.0, 1.0e5, Z).mean_luminosity()
    p6 = strongest_physical_element(22590.0, 1.0e6, Z).mean_luminosity()
    assert p5 / p6 == pytest.approx(1.0e4, rel=1e-6, abs=0.0)


def test_no_campaign_configuration_is_superluminal() -> None:
    """T-15.9: every source any published campaign evaluates moves slower than light.

    Reads the committed outputs, so a re-run that reintroduces a superluminal row fails here.
    """
    camp = ROOT / "docs" / "paper" / "campaign"
    r5 = json.loads((camp / "R5.json").read_text("utf-8"))
    scoping = r5["emission_across_scoping_set"]
    assert len(scoping) == 3
    for label, row in scoping.items():
        assert 0.0 < row["peak_v_over_c"] <= SLOW_MOTION_LIMIT + 1e-12, label
    assert r5["emission_gap_range_decades"][0] > 0.0
    assert r5["walls_that_vanished"] == []
    lums = {row["luminosity_W"] for row in scoping.values()}
    r6 = json.loads((camp / "R6.json").read_text("utf-8"))
    r8 = json.loads((camp / "R8.json").read_text("utf-8"))
    assert r6["configuration"]["luminosity_W"] in lums
    assert r8["achieved_luminosity_w"] in lums
    res = json.loads((ROOT / "docs" / "solarsystem" / "results.json").read_text("utf-8"))
    for site in ("l4", "outer"):
        for drive in res[site]["drives"].values():
            assert drive["peak_beta"] <= SLOW_MOTION_LIMIT + 1e-12


def test_no_element_fits_at_1_mhz_for_a_billion_kilograms() -> None:
    with pytest.raises(ValueError, match="no element"):
        largest_physical_element(1e9, 22590.0, 1.0e6, Z)


# --- engagement --------------------------------------------------------------------


def _linear(x0: np.ndarray, v: np.ndarray) -> tuple:
    return (lambda t: x0 + v * t), (lambda t: v)


def test_light_time_satisfies_the_null_condition_and_doppler() -> None:
    ep, ev = _linear(np.array([AU, 0.0, 0.0]), np.array([0.0, 3.0e4, 0.0]))
    rp, rv = _linear(np.array([0.0, 40.0 * AU, 5.0 * AU]), np.array([1e3, -2.0e4, 4e3]))
    tr = 1000.0
    lt = solve_light_time(ep, ev, rp, rv, tr)
    assert c * (tr - lt.t_emit) == pytest.approx(
        np.linalg.norm(rp(tr) - ep(lt.t_emit)), rel=1e-14, abs=0.0
    )
    h = 1000.0
    a = solve_light_time(ep, ev, rp, rv, tr - h)
    b = solve_light_time(ep, ev, rp, rv, tr + h)
    assert lt.doppler == pytest.approx((b.t_emit - a.t_emit) / (2 * h), abs=1e-9)
    assert lt.doppler > 1.0  # closing
    # Point-ahead ~ transverse relative speed * 2 / c.
    n = lt.n_hat
    w = rv(0) - ev(0)
    vt = np.linalg.norm(w - n * (w @ n))
    assert lt.point_ahead < 2.5 * (np.linalg.norm(rv(0)) + 3e4) / c
    assert lt.point_ahead > 0.0 and vt > 0.0


def test_point_ahead_is_twice_the_transverse_speed_over_c() -> None:
    """Static emitter, receiver crossing at v: seen r/c ago, hit r/c from now, so 2 v/c."""
    ep, ev = _linear(np.zeros(3), np.zeros(3))
    rp, rv = _linear(np.array([0.0, 0.0, AU]), np.array([3.0e4, 0.0, 0.0]))
    lt = solve_light_time(ep, ev, rp, rv, 0.0)
    assert lt.point_ahead == pytest.approx(2.0 * 3.0e4 / c, rel=1e-3, abs=0.0)


def test_static_geometry_has_no_doppler_and_no_point_ahead() -> None:
    ep, ev = _linear(np.zeros(3), np.zeros(3))
    rp, rv = _linear(np.array([0.0, 0.0, AU]), np.zeros(3))
    lt = solve_light_time(ep, ev, rp, rv, 0.0)
    assert lt.doppler == 1.0
    assert lt.point_ahead == 0.0
    assert lt.t_emit == pytest.approx(-AU / c, rel=1e-15, abs=0.0)


def _exact_differential(d: np.ndarray, n: np.ndarray, r: float) -> float:
    """``|r n - d| - r`` in 80-digit arithmetic, with ``n`` renormalised exactly."""
    with localcontext() as ctx:
        ctx.prec = 80
        dd = [Decimal(float(q)) for q in d]
        nn = [Decimal(float(q)) for q in n]
        norm = sum(q * q for q in nn).sqrt()
        rr = Decimal(r)
        v = [rr * q / norm - p for q, p in zip(nn, dd, strict=True)]
        return float(sum(q * q for q in v).sqrt() - rr)


@pytest.mark.parametrize("n", [Z, np.array([0.6, 0.0, 0.8]), np.array([-0.48, 0.6, 0.64])])
def test_differential_path_resolves_what_subtraction_cannot(n: np.ndarray) -> None:
    """80-digit check at 40 AU, where FP64 range differencing has 1 mm steps."""
    off = planar_array(8, 8, 1250.0, 1250.0)
    r = 40.0 * AU
    got = differential_path(off, n, r)
    for d, g in zip(off[::5], got[::5], strict=True):
        assert g == pytest.approx(_exact_differential(d, n, r), rel=1e-9, abs=1e-12)
    if n is Z:
        assert 0.0 < got.max() < 1e-4
        naive = np.linalg.norm(r * n - off, axis=1) - r
        assert np.abs(naive - got).max() > 0.3 * got.max()


def test_coherent_gain_is_n_squared_on_focus_and_falls_off_it() -> None:
    off = planar_array(8, 8, 1250.0, 1250.0)
    lam = c / 1.0e5
    assert coherent_gain(off, Z, Z, lam, 40 * AU) == pytest.approx(64.0**2, rel=1e-12, abs=0.0)
    th = 0.3
    tilted = np.array([math.sin(th), 0.0, math.cos(th)])
    assert coherent_gain(off, Z, tilted, lam, 40 * AU) < 0.2 * 64.0**2


def test_wave_flux_agrees_with_flanagan_hughes_worked_number() -> None:
    """F&H eq. 5.41 prints 1.5 mW/m^2 at h0 = 1e-22, 1 kHz; this gives 1.585.

    5.7% apart: consistent with truncation to two figures but not with rounding
    (which would print 1.6). The load-bearing check of the prefactor is the sphere
    integral below, not this one.
    """
    w = 2.0 * math.pi * 1.0e3
    got = 0.5 * wave_flux(np.diag([1.0, -1.0, 0.0]) * 1e-22 * w)
    assert 1.5e-3 <= got < 1.6e-3


def test_flux_over_a_sphere_equals_luminosity() -> None:
    """Independent closure of eq. 5.38 (flux) with Blanchet eqs. 2 and 4 (strain, power)."""
    q3 = _el().q_dddot(1.7e-6)
    mu, wt = np.polynomial.legendre.leggauss(8)
    total, r = 0.0, 1.0e10
    for m, w in zip(mu, wt, strict=True):
        for ph in np.arange(8) * math.pi / 4:
            s = math.sqrt(1 - m * m)
            n = np.array([s * math.cos(ph), s * math.sin(ph), m])
            n /= np.linalg.norm(n)
            total += w * math.pi / 4 * r * r * wave_flux(strain_tt(q3, r, n))
    assert total == pytest.approx(luminosity(q3), rel=1e-12, abs=0.0)


def test_focused_strain_and_mean_flux() -> None:
    el = _el(axis=np.array([1.0, 0.0, 0.0]))
    q = el.q_ddot(0.0)
    np.testing.assert_allclose(focused_strain(q, 64, AU, Z), 64 * strain_tt(q, AU, Z), rtol=1e-15)
    tt = np.arange(64) / 64.0 / el.frequency
    num = float(np.mean([wave_flux(strain_tt(el.q_dddot(float(t)), AU, Z)) for t in tt]))
    got = mean_flux_at_focus(el.line_amplitudes(), el.omega, el.axis, 1, AU, Z)
    assert got == pytest.approx(num, rel=1e-12, abs=0.0)
    assert mean_flux_at_focus(el.line_amplitudes(), el.omega, el.axis, 64, AU, Z) == pytest.approx(
        4096 * got, rel=1e-12
    )


def test_transverse_axis_maximises_radiation_and_axial_radiates_nothing() -> None:
    for n in (Z, np.array([0.6, 0.0, 0.8])):
        u = transverse_axis(n)
        assert abs(u @ n) < 1e-14
    proj = np.outer(Z, Z) - np.eye(3) / 3
    assert tt_fraction(proj, Z) < 1e-30
    assert tt_fraction(proj, np.array([1.0, 0.0, 0.0])) == pytest.approx(0.75, rel=1e-12, abs=0.0)


@pytest.mark.parametrize("bad", [0.0, -1.0, math.nan])
def test_engagement_scalars_rejected(bad: float) -> None:
    off = planar_array(2, 2, 1.0, 1.0)
    with pytest.raises(ValueError, match="distance"):
        differential_path(off, Z, bad)
    with pytest.raises(ValueError, match="wavelength"):
        coherent_gain(off, Z, Z, bad, 1.0)
    with pytest.raises(ValueError, match="n_elements"):
        focused_strain(np.zeros((3, 3)), 0, 1.0, Z)


# --- sites and formation -----------------------------------------------------------


def test_circular_site_is_circular(eph: Ephemeris) -> None:
    x, v = circular_site(eph, T0, 40 * AU, 1.0)
    s = eph.states(T0)
    r, w = x - s.position[0], v - s.velocity[0]
    assert np.linalg.norm(r) == pytest.approx(40 * AU, rel=1e-14, abs=0.0)
    assert abs(r @ w) < 1e-12 * np.linalg.norm(r) * np.linalg.norm(w)
    with pytest.raises(ValueError, match="radius"):
        circular_site(eph, T0, -1.0, 0.0)


def test_synthetic_impactor_is_on_earths_surface_and_inbound(eph: Ephemeris) -> None:
    ti = jd_tdb_to_seconds(2469583.5)
    d = np.array([-0.62, 0.45, 0.64])
    x, v = synthetic_impactor(eph, ti, 43e3, d / np.linalg.norm(d))
    s = eph.states(ti)
    e = eph.index("earth")
    rel = x - s.position[e]
    assert np.linalg.norm(rel) == pytest.approx(R_EARTH, rel=1e-4, abs=0.0)
    assert rel @ (v - s.velocity[e]) < 0.0


def test_path_interpolation_error_is_as_stated(eph: Ephemeris) -> None:
    s = eph.states(T0)
    x, v = s.position[0] + np.array([AU, 0, 0]), s.velocity[0] + np.array([0, 2.98e4, 0])
    path = propagate_path(eph, T0, x, v, T0 + 20 * DAY_S, 0.25 * DAY_S)
    t = T0 + 7.375 * DAY_S  # mid-interval
    ref = propagate_particle(eph, T0, x, v, [t])
    assert np.linalg.norm(path.position(t) - ref.position[0]) < 0.2
    with pytest.raises(ValueError, match="outside"):
        path.position(T0 - 1.0)


def test_two_bodies_collapse_in_the_kepler_time(eph: Ephemeris) -> None:
    """Free fall of two points from rest: t = (pi/2) sqrt(d^3 / (2 G M_tot))."""
    d, m = 1250.0, 1.0e9
    off = np.array([[d / 2, 0, 0], [-d / 2, 0, 0]])
    tff = 0.5 * math.pi * math.sqrt(d**3 / (2 * G * 2 * m))
    out = formation_free_drift(
        eph, T0, np.array([AU, 0, 0]), off, m, 1.2 * tff, 101, contact_distance=1.0, tide=False
    )
    assert out.contact_time == pytest.approx(tff, rel=1e-3, abs=0.0)
    assert out.t[-1] <= out.contact_time


def test_tide_only_drift_matches_the_gradient(eph: Ephemeris) -> None:
    s = eph.states(T0)
    x = s.position[0] + np.array([AU, 0.2 * AU, 0.0])
    off = planar_array(2, 2, 1250.0, 1250.0)
    out = formation_free_drift(eph, T0, x, off, 1e9, 3600.0, 3, 1.0, self_gravity=False)
    g = gravity_gradient(eph, T0, x)
    want = 0.5 * (off @ g.T) * 3600.0**2
    np.testing.assert_allclose(
        out.offsets[-1] - off, want, rtol=0, atol=2e-5 * np.abs(want).max() + 5e-9
    )
    assert out.contact_time is None


def test_holding_acceleration_is_the_negated_initial_drift(eph: Ephemeris) -> None:
    x = np.array([AU, 0.0, 0.0])
    off = planar_array(4, 4, 1250.0, 1250.0)
    h = holding_acceleration(eph, T0, x, off, 1e9)
    out = formation_free_drift(eph, T0, x, off, 1e9, 600.0, 2, 1.0)
    np.testing.assert_allclose(
        out.offsets[-1] - off,
        -0.5 * h * 600.0**2,
        rtol=0,
        atol=1e-5 * np.abs(h).max() * 1.8e5 + 5e-9,
    )


def test_collapse_time_is_the_uniform_sphere_value() -> None:
    """Second route: a shell falls as a Kepler half-orbit of semi-major axis R/2."""
    m, r = 6.4e10, 6187.0
    half_orbit = math.pi * math.sqrt((r / 2.0) ** 3 / (G * m))
    assert collapse_time(m, r) == pytest.approx(half_orbit, rel=1e-12, abs=0.0)


def test_formation_guards(eph: Ephemeris) -> None:
    off = planar_array(2, 2, 10.0, 10.0)
    with pytest.raises(ValueError, match="contact_distance"):
        formation_free_drift(eph, T0, np.array([AU, 0, 0]), off, 1e9, 1.0, 2, 20.0)
    with pytest.raises(ValueError, match="element_mass"):
        formation_free_drift(eph, T0, np.array([AU, 0, 0]), off, -1.0, 1.0, 2, 1.0)
    with pytest.raises(ValueError, match="positive"):
        collapse_time(0.0, 1.0)


# --- background -----------------------------------------------------------------


def test_jerk_is_the_derivative_of_acceleration(eph: Ephemeris) -> None:
    s = eph.states(T0)
    x, v, mu = s.position[:N_MAJOR], s.velocity[:N_MAJOR], s.gm[:N_MAJOR]
    h = 10.0
    a1 = nbody_acceleration(x + h * v, v, mu, relativity=False)
    a0 = nbody_acceleration(x - h * v, v, mu, relativity=False)
    num = (a1 - a0) / (2 * h)
    got = newtonian_jerks(x, v, mu)
    # Outer bodies are limited by FP64 cancellation in the difference; check inner six.
    np.testing.assert_allclose(got[1:6], num[1:6], rtol=1e-6)


def test_kepler_luminosity_reduces_to_the_circular_form() -> None:
    mu1, mu2, a = 1.3e20, 1.2e17, 7.0e11
    w = math.sqrt((mu1 + mu2) / a**3)
    m = mu1 * mu2 / (mu1 + mu2) / G
    assert kepler_luminosity(mu1, mu2, a, 0.0) == pytest.approx(
        32 / 5 * G / c**5 * m**2 * a**4 * w**6, rel=1e-12, abs=0.0
    )
    assert kepler_luminosity(mu1, mu2, a, 0.6) > 10 * kepler_luminosity(mu1, mu2, a, 0.0)
    with pytest.raises(ValueError, match="e must"):
        kepler_luminosity(mu1, mu2, a, 1.0)
