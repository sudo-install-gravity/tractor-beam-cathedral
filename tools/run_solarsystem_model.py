#!/usr/bin/env python3
"""Run the two solar-system array models: Sun-Earth L4, and the outer system.

    .venv\\Scripts\\python.exe tools\\run_solarsystem_model.py
    .venv\\Scripts\\python.exe tools\\run_solarsystem_model.py --site l4 --outer-longitude 120

Both models share one solar system (JPL DE440 + EIH), one synthetic threat and
the same array; only the site differs. For each site and drive frequency the run
reports geometry, wave field at the target, the two couplings, the resulting
displacement at Earth encounter, and how long the formation survives unattended.

Three live falsifiers, written before the first run and evaluated by the run
itself, plus two construction invariants that guard against future edits but
cannot fire while the element class enforces them:

  F1  (live) Sun-Jupiter GW luminosity from DE440 states differs from the closed
      Kepler form by more than 1e-3. Osculating-element noise alone is ~6e-4.
  F2  (live) The flux law integrated over a sphere differs from the quadrupole
      luminosity by more than 1e-6. Closes flux against strain and power only.
  F3  (live) linear_response differs from brute-force differencing (at an
      exaggerated forcing where differencing is meaningful) by more than 1e-5.
  I4  (invariant) The element's net force is not zero.
  I5  (invariant) A drive configuration is superluminal.

Exit 0 = none fired. "NO FALSIFIER FIRED" means exactly that; it confirms no
physics claim beyond the three checks.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import warnings
from pathlib import Path
from typing import Any

import numpy as np

from gwtb.array.focus import FWHM_COEFFICIENT
from gwtb.array.geometry import planar_array
from gwtb.bodies.sphere import Sphere
from gwtb.core.constants import AU, G, c
from gwtb.ledger.gap_report import GapMetric, GapReport
from gwtb.solarsystem.background import instantaneous_luminosity, kepler_luminosity
from gwtb.solarsystem.emitter import CounterOscillator, largest_physical_element
from gwtb.solarsystem.engagement import (
    coherent_gain,
    mean_flux_at_focus,
    solve_light_time,
    transverse_axis,
    wave_flux,
)
from gwtb.solarsystem.ephemeris import DAY_S, Ephemeris, jd_tdb_to_seconds, seconds_to_jd_tdb
from gwtb.solarsystem.forces import gravity_gradient
from gwtb.solarsystem.propagation import linear_response, propagate_particle
from gwtb.solarsystem.sites import (
    SampledPath,
    circular_site,
    collapse_time,
    formation_free_drift,
    holding_acceleration,
    propagate_path,
    sun_earth_l4,
    synthetic_impactor,
)
from gwtb.source.conservation import audit
from gwtb.source.quadrupole import strain_tt
from gwtb.target.deflection import required_miss_distance

OUTDIR = Path(__file__).resolve().parents[1] / "docs" / "solarsystem"

# --- shared configuration ----------------------------------------------------
NX, NY, SPACING = 8, 8, 1250.0  # the project's pinned reference array
ELEMENT_MASS = 1.0e9  # kg, PHYSICS.md section 8
DENSITY = 22590.0  # kg/m^3, osmium (bodies/elastic.py MATERIALS)
TARGET = Sphere(radius=500.0, density=2600.0)  # the project's 1 km reference body
OUTER_RADIUS = 40.0 * AU
#: Synthetic threat: NOT a real object. Speed and direction chosen to pass 40 AU
#: ~20 yr before impact on a steeply inclined, near-parabolic path.
IMPACT_JD = 2469583.5
IMPACT_SPEED = 43.0e3
IMPACT_RTN = np.array([-0.62, 0.45, 0.64]) / np.linalg.norm([-0.62, 0.45, 0.64])
#: The encounter is scored this long before impact, outside Earth's sphere of influence.
SCORE_LEAD_S = 3.0 * DAY_S
#: (label, drive Hz, element mass kg). 1 MHz needs a lighter element: 1e9 kg of
#: osmium does not fit inside a tenth of the wavelength (emitter.py raises).
DRIVES = [
    ("1 kHz", 1.0e3, ELEMENT_MASS),
    ("100 kHz", 1.0e5, ELEMENT_MASS),
    ("1 MHz (light)", 1.0e6, 2.0e6),
]


def element(freq: float, mass: float, axis: np.ndarray) -> CounterOscillator:
    with warnings.catch_warnings():
        warnings.simplefilter("error")  # a validity warning here is a design failure
        return largest_physical_element(mass, DENSITY, freq, axis, max_reach=0.45 * SPACING)


def array_offsets(n_hat: np.ndarray, axis: np.ndarray) -> np.ndarray:
    """The planar array, broadside to ``n_hat``, rows along the oscillation axis."""
    local = planar_array(NX, NY, SPACING, SPACING)
    w = np.cross(n_hat, axis)
    return local[:, :1] * axis + local[:, 1:2] * w


# --- falsifiers ---------------------------------------------------------------


def falsifiers(eph: Ephemeris, t0: float) -> dict[str, Any]:
    out: dict[str, Any] = {}
    yr = 365.25 * DAY_S
    s = eph.states(t0)
    ts = np.linspace(t0, t0 + 11.862 * yr, 4000)
    num = float(np.mean([instantaneous_luminosity(eph, t, ("sun", "jupiter")) for t in ts]))
    j = eph.index("jupiter")
    r = s.position[j] - s.position[0]
    v = s.velocity[j] - s.velocity[0]
    mu = float(s.gm[0] + s.gm[j])
    a = 1.0 / (2.0 / np.linalg.norm(r) - float(v @ v) / mu)
    evec = np.cross(v, np.cross(r, v)) / mu - r / np.linalg.norm(r)
    kep = kepler_luminosity(float(s.gm[0]), float(s.gm[j]), float(a), float(np.linalg.norm(evec)))
    out["F1_sun_jupiter"] = {"numeric_W": num, "kepler_W": kep, "rel": abs(num / kep - 1.0)}
    out["F1_fired"] = out["F1_sun_jupiter"]["rel"] > 1e-3

    el = element(1.0e5, ELEMENT_MASS, np.array([0.0, 0.0, 1.0]))
    # Gauss-Legendre in cos(theta) x uniform phi, sampled over one drive cycle.
    mu_g, wt = np.polynomial.legendre.leggauss(12)
    rr, total = 1.0e9, 0.0
    phases = np.arange(16) / 16.0 / el.frequency
    for tt in phases:
        q3 = el.q_dddot(float(tt))
        for m_, w_ in zip(mu_g, wt, strict=True):
            for ph in np.arange(8) * math.pi / 4.0:
                st = math.sqrt(1.0 - m_**2)
                n = np.array([st * math.cos(ph), st * math.sin(ph), m_])
                n /= np.linalg.norm(n)
                total += w_ * (math.pi / 4.0) * rr**2 * wave_flux(strain_tt(q3, rr, n))
    sphere = float(total / len(phases))
    out["F2_sphere"] = {
        "integrated_W": sphere,
        "luminosity_W": el.mean_luminosity(),
        "rel": abs(sphere / el.mean_luminosity() - 1.0),
    }
    out["F2_fired"] = out["F2_sphere"]["rel"] > 1e-6

    x = s.position[0] + np.array([2.0 * AU, 0.3 * AU, 0.1 * AU])
    vv = s.velocity[0] + np.array([-1.0e3, 1.9e4, 3.0e3])
    te = [t0 + 200.0 * DAY_S]
    push = np.array([3.0e-7, -1.0e-7, 2.0e-7])
    _, dx = linear_response(eph, t0, x, vv, te, lambda _t, _x: push, float(np.linalg.norm(push)))
    # Brute force: same constant push by central difference of two full runs.
    from gwtb.solarsystem import propagation as prop

    def run(sign: float) -> np.ndarray:
        y0 = prop._to_helio(eph, t0, np.concatenate([x, vv]))
        field = prop._Field(eph, prop.ForceModel(), False)

        def rhs(t: float, y: np.ndarray) -> np.ndarray:
            return np.concatenate([y[3:], field(t, y[:3], y[3:]) + sign * push])

        atol = np.array([1e-5] * 3 + [1e-12] * 3)
        return prop._march(rhs, y0, t0, np.array(te), atol, 1e-13)[0]

    brute = 0.5 * (run(1.0) - run(-1.0))
    rel = float(np.linalg.norm(dx[0, :3] - brute[:3]) / np.linalg.norm(brute[:3]))
    out["F3_linear_response"] = {"displacement_m": float(np.linalg.norm(brute[:3])), "rel": rel}
    out["F3_fired"] = rel > 1e-5

    m, _, _, acc, _ = el.kinematics(0.3 / el.frequency)
    rep = audit(m, acc)
    out["I4_conservation"] = {"residual": rep.residual, "conserving": rep.is_conserving}
    out["I4_fired"] = not rep.is_conserving
    betas = {lab: element(f, mm, np.array([0.0, 0.0, 1.0])).peak_beta for lab, f, mm in DRIVES}
    out["I5_beta"] = betas
    out["I5_fired"] = any(b >= 1.0 for b in betas.values())
    return out


# --- scenario -----------------------------------------------------------------


def threat_path(eph: Ephemeris) -> tuple[SampledPath, dict[str, Any]]:
    ti = jd_tdb_to_seconds(IMPACT_JD)
    xi, vi = synthetic_impactor(eph, ti, IMPACT_SPEED, IMPACT_RTN)
    t_floor = eph.t_min + 2.0 * DAY_S
    # Backward: hourly near Earth, then 0.5-day steps.
    near = np.arange(ti, ti - 20.0 * DAY_S, -3600.0)
    far = np.arange(near[-1] - 0.5 * DAY_S, t_floor, -0.5 * DAY_S)
    tr = propagate_particle(eph, ti, xi, vi, np.concatenate([near, far]))
    path = SampledPath.from_trajectory(tr)
    hel = np.array(
        [
            np.linalg.norm(p - eph.states(float(t)).position[0])
            for t, p in zip(path.trajectory.t, path.trajectory.position, strict=True)
        ]
    )
    beyond = np.nonzero(hel >= 40.0 * AU)[0]
    if beyond.size == 0:
        raise RuntimeError("threat never reaches 40 AU inside the kernel span")
    t_start = float(path.trajectory.t[beyond[-1]])
    tb = ti - SCORE_LEAD_S
    s = eph.states(tb)
    vrel = path.velocity(tb) - s.velocity[eph.index("earth")]
    r0 = path.position(t_start) - eph.states(t_start).position[0]
    return path, {
        "t_impact": ti,
        "t_start": t_start,
        "t_score": tb,
        "impact_jd_tdb": IMPACT_JD,
        "start_jd_tdb": seconds_to_jd_tdb(t_start),
        "v_infinity_m_s": float(np.linalg.norm(vrel)),
        "v_hat": (vrel / np.linalg.norm(vrel)).tolist(),
        "start_heliocentric_au": float(np.linalg.norm(r0) / AU),
        "start_direction_icrf": (r0 / np.linalg.norm(r0)).tolist(),
        "required_miss_m": required_miss_distance(float(np.linalg.norm(vrel))),
        "label": "SYNTHETIC impactor, not a real object",
    }


def site_path(
    eph: Ephemeris, site: str, threat: dict[str, Any], outer_lon_deg: float | None
) -> tuple[SampledPath, dict[str, Any]]:
    t_a = threat["t_start"] - 0.5 * DAY_S
    if site == "l4":
        x, v = sun_earth_l4(eph, t_a)
        info: dict[str, Any] = {"site": "Sun-Earth L4 (60 deg ahead of Earth)"}
        step = 0.25 * DAY_S
    else:
        if outer_lon_deg is None:
            d = np.array(threat["start_direction_icrf"])
            eps = math.radians(84381.448 / 3600.0)
            y_ecl = d[1] * math.cos(eps) + d[2] * math.sin(eps)
            outer_lon_deg = math.degrees(math.atan2(y_ecl, d[0]))
        x, v = circular_site(eph, t_a, OUTER_RADIUS, math.radians(outer_lon_deg))
        info = {"site": "Outer system, 40 AU circular", "ecliptic_longitude_deg": outer_lon_deg}
        step = 2.0 * DAY_S
    return propagate_path(eph, t_a, x, v, threat["t_impact"] + 0.5 * DAY_S, step), info


def run_site(
    eph: Ephemeris,
    site: str,
    threat: dict[str, Any],
    target: SampledPath,
    outer_lon_deg: float | None,
) -> tuple[dict[str, Any], SampledPath]:
    arr, info = site_path(eph, site, threat, outer_lon_deg)
    t0, tb = threat["t_start"], threat["t_score"]
    n_el = NX * NY
    sigma = math.pi * TARGET.radius**2
    v_hat = np.array(threat["v_hat"])
    times = np.linspace(t0, tb, 2400)  # 3-day sampling, so annual extremes are resolved

    geo = []
    for t in times:
        lt = solve_light_time(
            arr.position, arr.velocity, target.position, target.velocity, float(t)
        )
        geo.append(
            [
                float(t),
                lt.distance / AU,
                lt.distance / c,
                lt.doppler - 1.0,
                lt.point_ahead,
                float(np.linalg.norm(arr.position(float(t)) - eph.states(float(t)).position[0]))
                / AU,
            ]
        )
    g = np.array(geo)
    out: dict[str, Any] = {**info, "n_elements": n_el, "spacing_m": SPACING}
    out["range_au"] = {
        "start": g[0, 1],
        "min": float(g[:, 1].min()),
        "max": float(g[:, 1].max()),
        "end": g[-1, 1],
    }
    out["doppler_minus_1"] = {"min": float(g[:, 3].min()), "max": float(g[:, 3].max())}
    ahead = g[:, 4][np.isfinite(g[:, 4])]
    out["point_ahead_unavailable_samples"] = int(g.shape[0] - ahead.size)
    out["point_ahead_rad"] = {"min": float(ahead.min()), "max": float(ahead.max())}
    out["array_heliocentric_au"] = {"min": float(g[:, 5].min()), "max": float(g[:, 5].max())}
    if site == "l4":
        sep = []
        for t in times:
            s = eph.states(float(t))
            a = arr.position(float(t)) - s.position[0]
            b = s.position[eph.index("earth")] - s.position[0]
            sep.append(
                math.degrees(math.acos(float(a @ b / np.linalg.norm(a) / np.linalg.norm(b))))
            )
        out["earth_angle_deg"] = {"min": min(sep), "max": max(sep)}

    # --- formation ----------------------------------------------------------
    lt0 = solve_light_time(arr.position, arr.velocity, target.position, target.velocity, t0)
    axis0 = transverse_axis(lt0.n_hat)
    off = array_offsets(lt0.n_hat, axis0)
    grad = gravity_gradient(eph, lt0.t_emit, arr.position(lt0.t_emit))
    hold = holding_acceleration(eph, lt0.t_emit, arr.position(lt0.t_emit), off, ELEMENT_MASS)
    tide_only = np.linalg.norm(off @ grad.T, axis=1)
    ap_radius = float(np.linalg.norm(off, axis=1).max())
    t_ff = collapse_time(n_el * ELEMENT_MASS, ap_radius)
    max_hold = float(np.linalg.norm(hold, axis=1).max())
    span = tb - t0
    form: dict[str, Any] = {
        "note": "1e9 kg elements; per-drive figures are under by_drive",
        "aperture_m": 2.0 * ap_radius,
        "max_holding_acceleration_m_s2": max_hold,
        "max_tidal_acceleration_m_s2": float(tide_only.max()),
        "self_gravity_over_tide": max_hold / float(tide_only.max()),
        "uniform_sphere_collapse_time_days": t_ff / DAY_S,
        "by_drive": {},
    }
    for lab, f, mm in DRIVES:
        el_ref = element(f, mm, axis0)
        reach = el_ref.half_separation + el_ref.amplitude + el_ref.sphere.radius
        h_d = holding_acceleration(eph, lt0.t_emit, arr.position(lt0.t_emit), off, mm)
        a_d = float(np.linalg.norm(h_d, axis=1).max())
        tff_d = collapse_time(n_el * mm, ap_radius)
        drift = formation_free_drift(
            eph, lt0.t_emit, arr.position(lt0.t_emit), off, mm, 2.0 * tff_d, 8001, 2.0 * reach
        )
        disp = np.linalg.norm(drift.offsets - drift.offsets[0], axis=2).max(axis=1)
        hit = np.nonzero(disp >= c / f / 16.0)[0]
        form["by_drive"][lab] = {
            "element_reach_m": reach,
            "neighbour_gap_m": SPACING - 2.0 * reach,
            "unattended_hours_to_first_contact": None
            if drift.contact_time is None
            else drift.contact_time / 3600.0,
            "unattended_hours_to_lambda_over_16": float(drift.t[hit[0]] / 3600.0)
            if hit.size
            else None,
            "holding_thrust_per_element_N": a_d * mm,
            "holding_delta_v_over_engagement_m_s": a_d * span,
            "holding_impulse_per_element_N_s": a_d * mm * span,
        }
    out["formation"] = form

    # --- drives and couplings --------------------------------------------------
    grav_mass = n_el * ELEMENT_MASS

    def a_gravity(t: float, x: np.ndarray) -> np.ndarray:
        d = arr.position(t) - x
        return np.asarray(G * grav_mass * d / np.linalg.norm(d) ** 3)

    # What matters is target minus Earth, and everything here is measured relative
    # to the Sun, which the array also pulls: all three get the array's gravity.
    def a_grav_rel(t: float, x: np.ndarray) -> np.ndarray:
        return a_gravity(t, x) - a_gravity(t, eph.states(t).position[0])

    g_scale = G * grav_mass / (float(g[:, 1].min()) * AU) ** 2
    _, dg = linear_response(
        eph, t0, target.position(t0), target.velocity(t0), [tb], a_grav_rel, g_scale
    )
    _, dg_only = linear_response(
        eph, t0, target.position(t0), target.velocity(t0), [tb], a_gravity, g_scale
    )
    # Earth as the Earth-Moon barycentre, a particle whose mass sits on the Sun's GM.
    eph_e = Ephemeris()
    ie, im = eph_e.index("earth"), eph_e.index("moon")
    s0 = eph_e.states(t0)
    wm = float(s0.gm[ie] + s0.gm[im])
    emb = (s0.gm[ie] * s0.position[ie] + s0.gm[im] * s0.position[im]) / wm
    emb_v = (s0.gm[ie] * s0.velocity[ie] + s0.gm[im] * s0.velocity[im]) / wm
    gm_e = eph_e.gm.copy()
    gm_e[0] += wm
    gm_e[ie] = gm_e[im] = 0.0
    eph_e.gm = gm_e
    _, de = linear_response(eph_e, t0, emb, emb_v, [tb], a_grav_rel, g_scale)
    perp = np.eye(3) - np.outer(v_hat, v_hat)
    lead = threat["t_impact"] - tb

    def encounter(d6: np.ndarray) -> float:
        """Encounter-plane shift: displacement plus its drift over the scoring lead."""
        return float(np.linalg.norm(perp @ (d6[:3] + d6[3:] * lead)))

    out["gravity_tractor_at_range"] = {
        "array_mass_kg": grav_mass,
        "peak_acceleration_m_s2": g_scale,
        "encounter_plane_displacement_m": encounter(dg[0] - de[0]),
        "target_relative_to_sun_m": encounter(dg[0]),
        "earth_relative_to_sun_m": encounter(de[0]),
        "target_only_no_indirect_m": encounter(dg_only[0]),
        "note": "headline is target minus Earth; Earth is approximated by its barycentre "
        "with the Moon and the planets' own response to it is neglected",
    }
    drives = {}
    for lab, f, mm in DRIVES:
        el = element(f, mm, axis0)
        amps = el.line_amplitudes()
        lam = c / f

        def a_rad(
            t: float,
            x: np.ndarray,
            _el: CounterOscillator = el,
            _amps: tuple[float, float] = amps,
        ) -> np.ndarray:
            lt = solve_light_time(arr.position, arr.velocity, lambda _t: x, target.velocity, t)
            flux = mean_flux_at_focus(
                _amps, _el.omega, transverse_axis(lt.n_hat), n_el, lt.distance, lt.n_hat
            )
            return np.asarray(flux * sigma / c / TARGET.mass * lt.n_hat)

        flux0 = mean_flux_at_focus(amps, el.omega, axis0, n_el, lt0.distance, lt0.n_hat)
        rmin = float(g[:, 1].min()) * AU
        fluxm = flux0 * (lt0.distance / rmin) ** 2
        scale = fluxm * sigma / c / TARGET.mass
        _, dr = linear_response(
            eph, t0, target.position(t0), target.velocity(t0), [tb], a_rad, scale, rtol=1e-10
        )
        shift = encounter(dr[0])
        proj0 = np.outer(axis0, axis0) - np.eye(3) / 3.0
        # Rotation-invariant plus-polarisation amplitude sqrt(h_ij h_ij / 2), each line.
        h_amp = []
        for amp in amps:
            h = n_el * strain_tt(amp * proj0, lt0.distance, lt0.n_hat)
            h_amp.append(float(np.sqrt(0.5 * np.einsum("ij,ij->", h, h))))
        # What aiming at the *apparent* position costs, worst case over the engagement.
        ahead_max = float(ahead.max())
        n2 = lt0.n_hat * math.cos(ahead_max) + axis0 * math.sin(ahead_max)
        loss = coherent_gain(off, n2 / np.linalg.norm(n2), lt0.n_hat, lam, lt0.distance) / n_el**2
        d_over_lam = 2.0 * ap_radius / lam
        drives[lab] = {
            "drive_hz": f,
            "element_mass_kg": mm,
            "sphere_radius_m": el.sphere.radius,
            "half_separation_m": el.half_separation,
            "amplitude_m": el.amplitude,
            "peak_beta": el.peak_beta,
            "extent_over_2f_wavelength": el.extent_over_wavelength,
            "peak_acceleration_m_s2": el.peak_acceleration,
            "inertial_stress_scale_Pa": el.peak_inertial_stress,
            "kinetic_energy_per_element_J": 0.5 * mm * (el.peak_beta * c) ** 2,
            "element_luminosity_W": el.mean_luminosity(),
            "n_isolated_elements_luminosity_W": n_el * el.mean_luminosity(),
            "n_squared_coherent_luminosity_W": n_el**2 * el.mean_luminosity()
            if d_over_lam < 0.1
            else None,
            "pitch_over_f_wavelength": SPACING / lam,
            "pitch_over_2f_wavelength": 2.0 * SPACING / lam,
            "grating_lobes": 2.0 * SPACING / lam >= 1.0,
            "aperture_over_wavelength": d_over_lam,
            "has_beam": d_over_lam > 1.0,
            "spot_fwhm_at_start_m": FWHM_COEFFICIENT * lam * lt0.distance / (2.0 * ap_radius)
            if d_over_lam > 1.0
            else None,
            "peak_h_plus_at_start_f_and_2f": h_amp,
            "mean_flux_at_start_W_m2": flux0,
            "mean_flux_at_closest_W_m2": fluxm,
            "upper_bound_force_at_closest_N": fluxm * sigma / c,
            "gain_fraction_if_aimed_at_apparent_position": loss,
            "upper_bound_encounter_displacement_m": shift,
            "decades_short": math.log10(threat["required_miss_m"] / shift),
        }
    out["drives"] = drives
    out["series_columns"] = [
        "t_tdb_s",
        "range_au",
        "light_time_s",
        "doppler_minus_1",
        "point_ahead_rad",
        "array_heliocentric_au",
    ]
    out["series"] = g[::10].tolist()
    rep = GapReport(title=f"Solar-system model: {info['site']}")
    for lab, dd in drives.items():
        rep.add(
            GapMetric(
                f"encounter displacement, {lab} drive (upper bound)",
                dd["upper_bound_encounter_displacement_m"],
                threat["required_miss_m"],
                "m",
                "gwtb.solarsystem.propagation",
            )
        )
    rep.add(
        GapMetric(
            "encounter displacement, array's own static gravity (target minus Earth)",
            out["gravity_tractor_at_range"]["encounter_plane_displacement_m"],
            threat["required_miss_m"],
            "m",
            "gwtb.solarsystem.propagation",
        )
    )
    rep.add(
        GapMetric(
            "aperture for a 1 km spot at engagement start (100 kHz)",
            2.0 * ap_radius,
            FWHM_COEFFICIENT * (c / 1.0e5) * lt0.distance / 1.0e3,
            "m",
            "tools.run_solarsystem_model",
        )
    )
    out["ledger_markdown"] = rep.to_markdown()
    return out, arr


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])  # type: ignore[union-attr]
    ap.add_argument("--site", choices=["l4", "outer", "both"], default="both")
    ap.add_argument("--outer-longitude", type=float, default=None, help="ecliptic degrees")
    ap.add_argument("--outdir", type=Path, default=OUTDIR)
    args = ap.parse_args(argv)
    args.outdir.mkdir(parents=True, exist_ok=True)

    eph = Ephemeris()
    target, threat = threat_path(eph)
    print(
        f"Threat ({threat['label']}): {threat['start_heliocentric_au']:.2f} AU at JD "
        f"{threat['start_jd_tdb']:.1f}, v_inf {threat['v_infinity_m_s'] / 1e3:.2f} km/s, "
        f"needs {threat['required_miss_m'] / 1e3:.0f} km"
    )
    result: dict[str, Any] = {"threat": threat, "falsifiers": falsifiers(eph, threat["t_start"])}
    fired = [k for k, v in result["falsifiers"].items() if k.endswith("_fired") and v]
    for k, v in result["falsifiers"].items():
        if not k.endswith("_fired"):
            print(f"  {k}: {v}")
    print("Falsifiers fired:", fired or "none")
    result["verdict"] = "FALSIFIED" if fired else "NO FALSIFIER FIRED"
    yr = 365.25 * DAY_S
    ts = np.linspace(threat["t_start"], threat["t_start"] + 11.862 * yr, 2000)
    result["solar_system_gw_luminosity_W"] = float(
        np.mean([instantaneous_luminosity(eph, float(t)) for t in ts])
    )
    sites = ["l4", "outer"] if args.site == "both" else [args.site]
    for s in sites:
        result[s], _ = run_site(eph, s, threat, target, args.outer_longitude)
        print()
        print(result[s]["ledger_markdown"])
        print(
            json.dumps(
                {k: v for k, v in result[s].items() if not k.startswith(("series", "ledger"))},
                indent=1,
            )
        )
    name = "results.json" if args.site == "both" else f"results_{args.site}.json"
    (args.outdir / name).write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
    print("wrote", args.outdir / name)
    return 1 if fired else 0


if __name__ == "__main__":
    sys.exit(main())
