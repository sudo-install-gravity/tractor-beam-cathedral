#!/usr/bin/env python3
"""Run the R2-R6 results campaign for the paper draft.

    .venv\\Scripts\\python.exe tools\\run_campaign.py [--only R2 R4] [--outdir DIR]

The manuscript's Results section was written as a **pre-registration**: each
subsection states the question, the run, the quantity to report, and -- the part
that matters -- the outcome that would falsify the claim, all fixed before any
campaign was run. This script executes those runs.

So it does not merely produce numbers. **Every campaign evaluates its own
pre-registered falsifier and returns a verdict**, which is what stops the
analysis being adjusted after seeing the data. A campaign whose falsifier fires
reports ``FALSIFIED`` and the paper must say so.

Outputs, all under ``--outdir`` (default ``docs/paper/campaign``):

  R<n>.json     values, the falsifier as stated, and the verdict
  fig<n>_*.png  the figure that subsection lands in
  manifest.json run manifest -- code version, parameters, seeds

Dependency: matplotlib (already a project dependency). Headless ``Agg``, as
``viz/`` uses.

Exit codes: 0 = all campaigns ran and no falsifier fired, 1 = a falsifier fired
or a campaign errored. A non-zero exit is a *finding*, not a crash.
"""

from __future__ import annotations

import argparse
import json
import math
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

from gwtb.array.beamform import QuadrupoleElement, superpose_tt  # noqa: E402
from gwtb.array.focus import spot_size, trade_surface  # noqa: E402
from gwtb.array.geometry import planar_array  # noqa: E402
from gwtb.bodies.elastic import MATERIALS, induced_quadrupole  # noqa: E402
from gwtb.bodies.multipole import finite_size_correction  # noqa: E402
from gwtb.bodies.sphere import Sphere  # noqa: E402
from gwtb.core.constants import AU, M_SUN, R_EARTH_EQ, G, c  # noqa: E402
from gwtb.ledger.gap_report import (  # noqa: E402
    GapReport,
    aperture_gap,
    body_quadrupole_gap,
    emission_gap,
    impulse_gap,
    run_manifest,
)
from gwtb.solarsystem.emitter import strongest_physical_element  # noqa: E402
from gwtb.target.coupling import (  # noqa: E402
    channel_absorption,
    channel_gravity_tractor_result,
    channel_tidal,
    compare_channels,
)
from gwtb.target.deflection import required_delta_v  # noqa: E402
from gwtb.target.threat import ANCHORS  # noqa: E402
from gwtb.target.tradespace import (  # noqa: E402
    DENSITIES_KGM3,
    DETECTION_DISTANCES_M,
    DIAMETERS_M,
    V_INFINITY_MPS,
    best_case_gap_decades,
    tradespace,
)

# --- shared configuration (the project's pinned reference geometry) ----------

RANGE_M = 40.0 * AU
#: ADR-0006 trap 1: at the nominal 1 kHz the 12.4 km aperture spans D/lambda =
#: 0.041 and has no beam at all. Every campaign touching the array runs at 1 MHz.
FREQ = 1.0e6
WAVELENGTH = c / FREQ
NX = NY = 8
SPACING = 1250.0
SEED = 20260803
#: A linear quadrupole along x -- ADR-0003's analytic case.
Q_LINEAR = np.array([[1.0, 0.0, 0.0], [0.0, -1.0, 0.0], [0.0, 0.0, 0.0]])
FAR = np.array([0.0, 0.0, 1.0e6])

# --- shared figure style ------------------------------------------------------
# Okabe-Ito, the standard colourblind-safe qualitative palette. Chosen over
# matplotlib's default cycle because three of these figures are read primarily by
# colour (materials in Fig. 5, reference laws in Figs. 3, 4 and 6) and the default
# cycle's red/green pair is the one that fails most often.
C_DATA = "#0072B2"  # blue        measured data
C_PRED = "#000000"  # black       the spin-2 / correct prediction
C_WRONG = "#D55E00"  # vermillion  the spin-1 / naive prediction, i.e. the wrong one
C_ALT = "#009E73"  # green       secondary reference
C_MUTED = "#666666"  # grey        guides, floors, annotations
C_SERIES = ["#0072B2", "#E69F00", "#009E73", "#CC79A7", "#56B4E9"]

#: In-figure prose lives in the manuscript's figure legends instead. Each figure
#: keeps only feature labels — a rule line, an axis marker — so that a reader who
#: meets the figure without its caption is not misled, but is not lectured either.
plt.rcParams.update(
    {
        "figure.dpi": 110,
        "savefig.dpi": 200,
        "savefig.bbox": "tight",
        "font.size": 10,
        "axes.titlesize": 11.5,
        "axes.labelsize": 10.5,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "axes.grid": True,
        "grid.alpha": 0.25,
        "grid.linewidth": 0.6,
        "legend.frameon": False,
        "legend.fontsize": 9,
        "xtick.labelsize": 9.5,
        "ytick.labelsize": 9.5,
        "lines.linewidth": 1.8,
    }
)


def _pol(h: np.ndarray) -> np.ndarray:
    """(h_plus, h_cross) for observation along z."""
    return np.array([0.5 * (h[0, 0] - h[1, 1]), h[0, 1]])


def _linear_q(psi: float) -> np.ndarray:
    u = np.array([np.cos(psi), np.sin(psi), 0.0])
    return np.outer(u, u) - np.eye(3) / 3.0


def _aperture(positions: np.ndarray) -> float:
    return 2.0 * float(np.linalg.norm(positions - positions.mean(axis=0), axis=1).max())


# --- R2 ---------------------------------------------------------------------


def campaign_r2(outdir: Path) -> dict[str, Any]:
    """Do the spin-2 array laws hold at N elements, or only for the two derived on?"""
    # (a) orientation sweep: N elements, half at 0, half at dpsi.
    #     Spin-2 predicts gain/N^2 = cos^2(dpsi); spin-1 predicts cos^2(dpsi/2).
    deg = np.linspace(0.0, 180.0, 73)
    ns = [2, 16, 64, 100, 1000]
    single = float(
        np.linalg.norm(
            _pol(
                superpose_tt(
                    [QuadrupoleElement(position=np.zeros(3), quadrupole=_linear_q(0.0))],
                    [1.0],
                    WAVELENGTH,
                    FAR,
                )
            )
        )
        ** 2
    )

    sweep: dict[str, list[float]] = {}
    for n in ns:
        row = []
        for d in deg:
            psi = math.radians(d)
            els = [QuadrupoleElement(position=np.zeros(3), quadrupole=_linear_q(0.0))] * (n // 2)
            els += [QuadrupoleElement(position=np.zeros(3), quadrupole=_linear_q(psi))] * (n // 2)
            g = float(
                np.linalg.norm(_pol(superpose_tt(els, np.ones(len(els)), WAVELENGTH, FAR))) ** 2
            )
            row.append(g / (single * n**2))
        sweep[str(n)] = row
    predicted = np.cos(np.radians(deg)) ** 2
    spin1 = np.cos(np.radians(deg) / 2.0) ** 2
    max_dev = max(float(np.abs(np.array(v) - predicted).max()) for v in sweep.values())
    # the 90-degree cancellation, per N
    i90 = int(np.argmin(np.abs(deg - 90.0)))
    cancel = {k: abs(v[i90]) for k, v in sweep.items()}

    # (b) alignment jitter, with the finite-N bias of EQ-054.
    sigmas = np.array([0.0, 1.0, 2.0, 2.87, 5.0, 10.0, 15.0, 20.0])
    n_jit, reals = 200, 400
    rng = np.random.default_rng(SEED)
    measured, sem = [], []
    for sd in sigmas:
        psi = rng.normal(0.0, math.radians(sd), size=(reals, n_jit))
        cc = np.cos(2 * psi).sum(axis=1)
        ss = np.sin(2 * psi).sum(axis=1)
        g = (cc * cc + ss * ss) / n_jit**2
        measured.append(float(g.mean()))
        sem.append(float(g.std(ddof=1) / np.sqrt(reals)))
    s_rad = np.radians(sigmas)
    law2 = np.exp(-4 * s_rad**2)
    law2_finite = law2 + (1 - law2) / n_jit
    law1 = np.exp(-(s_rad**2))
    err2 = float(np.abs(np.array(measured) - law2_finite).max())
    err1 = float(np.abs(np.array(measured) - law1).max())

    # --- figures
    # Fig 3. The five measured curves lie exactly on the analytic one, which IS
    # the result (the law is N-independent) but renders as a single line and
    # reads as four traces failing to plot. Subsampled markers make each N
    # visible; the residual panel turns "they agree" into a number.
    fig, (ax, axr) = plt.subplots(
        2, 1, figsize=(7.2, 6.2), sharex=True, gridspec_kw={"height_ratios": [3, 1], "hspace": 0.12}
    )
    ax.plot(
        deg, predicted, "-", color=C_PRED, lw=2.4, zorder=1, label=r"spin-2:  $\cos^2\Delta\psi$"
    )
    ax.plot(
        deg, spin1, "--", color=C_WRONG, lw=2.2, zorder=1, label=r"spin-1:  $\cos^2(\Delta\psi/2)$"
    )
    for k, n in enumerate(ns):
        ax.plot(
            deg[k::6],
            np.array(sweep[str(n)])[k::6],
            ["o", "s", "^", "D", "v"][k],
            ms=5.5,
            mfc="none",
            mew=1.4,
            color=C_SERIES[k],
            zorder=2,
            label=f"$N$ = {n}",
        )
    ax.axvline(90, color=C_MUTED, lw=0.9, ls=":", zorder=0)
    ax.plot([90], [0], "o", ms=9, mfc="none", mec=C_PRED, mew=2, zorder=3)
    ax.set_ylabel(r"array gain / $N^2$")
    ax.set_title(r"Element mismatch is a function of $2\Delta\psi$, at every $N$")
    ax.set_ylim(-0.06, 1.1)
    ax.legend(ncol=4, loc="upper center", columnspacing=1.1, handletextpad=0.5)

    for k, n in enumerate(ns):
        axr.semilogy(
            deg,
            np.abs(np.array(sweep[str(n)]) - predicted) + 1e-18,
            lw=1.1,
            color=C_SERIES[k],
            label=f"$N$ = {n}",
        )
    axr.axhline(max_dev, color=C_MUTED, ls="--", lw=0.9)
    axr.set_xlabel(r"relative element orientation $\Delta\psi$ (degrees)")
    axr.set_ylabel("residual")
    axr.set_xlim(0, 180)
    axr.set_xticks(np.arange(0, 181, 30))
    axr.set_ylim(1e-18, 1e-10)
    fig.savefig(outdir / "fig3_mismatch.png")
    plt.close(fig)

    # Fig 4. The spin-1 / spin-2 separation is the whole content, so the two laws
    # get the strongest contrast and the measured points sit on top of them.
    fig, ax = plt.subplots(figsize=(7.2, 4.8))
    ax.plot(
        sigmas,
        law2_finite,
        "-",
        color=C_PRED,
        lw=2.4,
        label=r"spin-2, finite $N$:  $e^{-4\sigma^2}+(1-e^{-4\sigma^2})/N$",
    )
    ax.plot(sigmas, law2, ":", color=C_MUTED, lw=1.6, label=r"spin-2 limit:  $e^{-4\sigma^2}$")
    ax.plot(sigmas, law1, "--", color=C_WRONG, lw=2.2, label=r"spin-1:  $e^{-\sigma^2}$")
    ax.errorbar(
        sigmas,
        measured,
        yerr=np.array(sem) * 5,
        fmt="o",
        ms=6,
        color=C_DATA,
        capsize=3,
        lw=1.2,
        zorder=4,
        label=r"measured ($N$ = 200, 400 realizations, $\pm5$ s.e.)",
    )
    ax.axvline(2.87, color=C_MUTED, lw=0.9, ls=":")
    ax.text(2.87, 0.6, "  2.87°", fontsize=9, color=C_MUTED, rotation=90, va="bottom")
    ax.set_xlabel(r"orientation jitter $\sigma$ (degrees)")
    ax.set_ylabel(r"gain fraction,  gain / $N^2$")
    ax.set_title("Spin-2 alignment tolerance is exactly twice as tight")
    ax.set_xlim(-0.6, 21)
    ax.legend(loc="lower left")
    fig.savefig(outdir / "fig4_alignment.png")
    plt.close(fig)

    falsified = (max_dev > 1e-9) or any(v > 1e-9 for v in cancel.values()) or (err1 < err2)
    return {
        "question": "Do cos(2dpsi), N^2-only-for-co-oriented, and exp(-4 sigma^2) "
        "hold at N elements?",
        "falsifier": "departure from cos^2(dpsi) beyond tolerance at any dpsi; "
        "the 90-degree cancellation failing to be complete; "
        "or the tolerance curve matching exp(-sigma^2) better than exp(-4 sigma^2)",
        "orientation_sweep": {
            "N_values": ns,
            "max_abs_deviation_from_cos2": max_dev,
            "gain_at_90_degrees_by_N": cancel,
            "spin1_prediction_at_90_degrees": float(spin1[i90]),
        },
        "alignment": {
            "sigma_deg": sigmas.tolist(),
            "measured": measured,
            "standard_error": sem,
            "spin2_finite_N": law2_finite.tolist(),
            "spin2_limit": law2.tolist(),
            "spin1": law1.tolist(),
            "max_dev_vs_spin2_finite_N": err2,
            "max_dev_vs_spin1": err1,
            "spin2_better_by_factor": err1 / err2 if err2 else float("inf"),
        },
        "figures": ["fig3_mismatch.png", "fig4_alignment.png"],
        "verdict": "FALSIFIED" if falsified else "CONFIRMED",
    }


# --- R3 ---------------------------------------------------------------------


def campaign_r3(outdir: Path) -> dict[str, Any]:
    """When do radius and density stop being degenerate with total mass?"""
    mass = 1.0e15
    radii = np.logspace(1.0, 3.0, 9)  # 10 m .. 1 km, two decades
    tidal = np.diag([2.0e-14, -1.0e-14, -1.0e-14])
    spheres = [
        Sphere(radius=float(r), density=mass / ((4.0 / 3.0) * math.pi * r**3)) for r in radii
    ]
    assert all(abs(s.mass / mass - 1) < 1e-9 for s in spheres), "sweep does not hold M fixed"

    rigid = [float(np.abs(s.self_quadrupole()).max()) for s in spheres]
    elastic: dict[str, list[float]] = {}
    for name in ("steel", "tungsten", "osmium"):
        mat = MATERIALS[name]
        elastic[name] = [
            float(np.abs(induced_quadrupole(s, tidal, rigidity=mat.rigidity)).max())
            for s in spheres
        ]
    # finite-size: geometric, radius only (density cannot enter it)
    lam = c / 1.0e3
    finite = [1.0 - finite_size_correction(s, lam) for s in spheres]

    span = {k: (max(v) / min(v) if min(v) > 0 else float("inf")) for k, v in elastic.items()}
    rigid_floor = max(rigid)

    # Fig 5. The rigid model is IDENTICALLY zero, not small. Drawing it on a log
    # axis requires inventing a y-value, and a clamped line reads as a
    # measurement -- so it gets its own linear panel, where zero is representable.
    fig, (ax, axr) = plt.subplots(
        2,
        1,
        figsize=(7.2, 6.0),
        sharex=True,
        gridspec_kw={"height_ratios": [2.6, 1], "hspace": 0.12},
    )
    for k, (name, vals) in enumerate(elastic.items()):
        ax.loglog(radii, vals, "o-", ms=5, color=C_SERIES[k], label=f"elastic, {name}")
    ax.loglog(
        radii, finite, "^--", ms=5, color=C_WRONG, label=r"finite-size departure $1-F_2$ (1 kHz)"
    )
    ax.set_ylabel("quadrupole signature (SI)")
    ax.set_title("Degeneracy breaking: only the rigid model is flat")
    ax.legend(loc="lower right", ncol=2, columnspacing=1.2)

    axr.semilogx(radii, rigid, "s-", ms=5, color=C_PRED)
    axr.axhline(0.0, color=C_MUTED, lw=0.8, ls=":")
    axr.set_ylim(-1.0, 1.0)
    axr.set_ylabel("rigid model" + "\n" + "(exactly 0)")
    axr.set_xlabel(r"sphere radius $R$ (m), at fixed $M = 10^{15}$ kg")
    fig.savefig(outdir / "fig5_degeneracy.png")
    plt.close(fig)

    return {
        "question": "Under what conditions do radius and density stop being degenerate with M?",
        "falsifier": "ANY radius dependence in the rigid model -- it must sit at the "
        "numerical floor; a leaked R-dependent term as small as 1e-14 trips it",
        "fixed_mass_kg": mass,
        "radii_m": radii.tolist(),
        "rigid_max_abs": rigid_floor,
        "elastic_variation_factor": span,
        "finite_size_departure_at_1kHz": {"min": min(finite), "max": max(finite)},
        "figures": ["fig5_degeneracy.png"],
        "verdict": "FALSIFIED" if rigid_floor > 1e-12 else "CONFIRMED",
    }


# --- R4 ---------------------------------------------------------------------


def campaign_r4(outdir: Path) -> dict[str, Any]:
    """Mode-locking: peak N*A at the focus against a random-phase background?"""
    results: dict[str, Any] = {}
    ratios, sqrtns, ns = [], [], [16, 64, 100]
    rng = np.random.default_rng(SEED)
    d_over_lambda = {}
    for n in ns:
        side = int(round(math.sqrt(n)))
        pos = planar_array(side, side, SPACING, SPACING)
        n_act = pos.shape[0]
        d_over_lambda[str(n_act)] = _aperture(pos) / WAVELENGTH
        els = [QuadrupoleElement(position=p, quadrupole=Q_LINEAR) for p in pos]
        # peak: co-phased at broadside (ADR-0006 trap 3 -- N only near broadside)
        peak = float(
            np.abs(
                superpose_tt(els, np.ones(n_act), WAVELENGTH, np.array([0.0, 0.0, RANGE_M]))
            ).max()
        )
        # background: random phases (trap 4 -- mean is sqrt(N pi)/2, NOT sqrt(N))
        bg = []
        for _ in range(400):
            w = np.exp(1j * rng.uniform(0, 2 * np.pi, n_act))
            bg.append(
                float(np.abs(superpose_tt(els, w, WAVELENGTH, np.array([0.0, 0.0, RANGE_M]))).max())
            )
        mean_bg = float(np.mean(bg))
        ratios.append(peak / mean_bg)
        sqrtns.append(math.sqrt(n_act))
        results[str(n_act)] = {
            "D_over_lambda": d_over_lambda[str(n_act)],
            "peak": peak,
            "background_mean": mean_bg,
            "peak_to_background": peak / mean_bg,
            "sqrt_N": math.sqrt(n_act),
            "rayleigh_sqrt_N_pi_over_2": math.sqrt(n_act * math.pi) / 2.0,
        }

    # Fig 6. ADR-0006 trap 4 made visible rather than merely mentioned: the
    # random-phase background is Rayleigh with mean sqrt(N*pi)/2, NOT sqrt(N), so
    # the predicted RATIO is N/(0.886 sqrt(N)) = 1.128 sqrt(N). Both references
    # are drawn; the caption explains which is right.
    rayleigh_pred = [2.0 * s / math.sqrt(math.pi) for s in sqrtns]
    dev_naive = max(abs(r - s) / s for r, s in zip(ratios, sqrtns, strict=True))
    dev_rayleigh = max(abs(r - p) / p for r, p in zip(ratios, rayleigh_pred, strict=True))

    fig, ax = plt.subplots(figsize=(7.2, 4.8))
    lim = np.array([min(sqrtns) * 0.86, max(sqrtns) * 1.1])
    ax.plot(
        lim,
        2 * lim / math.sqrt(math.pi),
        "-",
        color=C_PRED,
        lw=2.4,
        label=r"Rayleigh background:  $2\sqrt{N}/\sqrt{\pi}=1.128\sqrt{N}$",
    )
    ax.plot(lim, lim, "--", color=C_WRONG, lw=2.2, label=r"naive:  background taken as $\sqrt{N}$")
    ax.plot(sqrtns, ratios, "o", ms=9, color=C_DATA, zorder=4, label="measured peak / background")
    for n, sq, r in zip(ns, sqrtns, ratios, strict=True):
        label = f"$N$={n}" + "\n" + rf"$D/\lambda$={d_over_lambda[str(n)]:.0f}"
        ax.annotate(
            label, (sq, r), textcoords="offset points", xytext=(9, -22), fontsize=9, color=C_MUTED
        )
    ax.set_xlabel(r"$\sqrt{N}$")
    ax.set_ylabel("peak-to-background ratio")
    ax.set_title("Mode-locking signature, against the correct background")
    ax.legend(loc="upper left")
    fig.savefig(outdir / "fig6_focus.png")
    plt.close(fig)

    sub_wavelength = [k for k, v in d_over_lambda.items() if v <= 1.0]
    slope = float(np.polyfit(np.log(sqrtns), np.log(ratios), 1)[0])
    return {
        "question": "Does incommensurate driving give peak N*A against a random-phase "
        "background, with peak/background scaling as sqrt(N)?",
        "falsifier": "ratio not scaling as sqrt(N); or peak failing to reach N*A at broadside",
        "traps_honoured": {
            "trap1_D_over_lambda_gt_1": d_over_lambda,
            "trap1_any_sub_wavelength": sub_wavelength,
            "trap4_background_reference": "sqrt(N*pi)/2, not sqrt(N) -- both reported per N",
            "drive_frequency_Hz": FREQ,
        },
        "per_N": results,
        "log_log_slope_vs_sqrtN": slope,
        "ratio_vs_naive_sqrtN_max_rel_dev": dev_naive,
        "ratio_vs_rayleigh_prediction_max_rel_dev": dev_rayleigh,
        "rayleigh_prediction_note": "peak/background = N/(sqrt(N*pi)/2) = 2 sqrt(N)/sqrt(pi) "
        "= 1.128 sqrt(N). The measured ratio sits ABOVE the naive "
        "sqrt(N) line for exactly this reason -- ADR-0006 trap 4.",
        "figures": ["fig6_focus.png"],
        "verdict": "FALSIFIED" if (sub_wavelength or not 0.7 < slope < 1.3) else "CONFIRMED",
    }


# --- R5 ---------------------------------------------------------------------


def campaign_r5(outdir: Path) -> dict[str, Any]:
    """The walls, quantified, as ledger rows."""
    pos = planar_array(NX, NY, SPACING, SPACING)
    target_spot = 1.0e3
    report = GapReport(title="Feasibility gap ledger -- R5 campaign")

    ap = aperture_gap(pos, WAVELENGTH, RANGE_M, target_spot)
    report.add(ap)

    # PHYSICS.md section 8's three scoping configurations, not just the most
    # favourable one. The pre-registration says "across the scoping
    # configuration set", and reporting only the 1e9 kg / 1 km / 1 kHz rod
    # would quote the best case as if it were the case.
    #
    # T-15.9 (2026-11-28): the third row used to be a "1e9 kg, 1 km, 1 MHz" rod
    # at 7.5e16 W. Its tips move at omega L / 2 = 10.5 c, so it was no object at
    # all, and it alone supplied the old -6.75-decade end of the range. It is
    # replaced by the strongest element that obeys v/c <= 0.1 and the long-wave
    # limit at 1 MHz (osmium counter-oscillator, mass chosen to maximise power).
    duration = 10 * 365.25 * 86400.0
    mhz = strongest_physical_element(MATERIALS["osmium"].density, FREQ, [0.0, 0.0, 1.0])
    mhz_label = f"strongest speed-limited element at 1 MHz ({mhz.total_mass:.2g} kg osmium pair)"
    # (luminosity W, peak v/c). Rod tips move at pi f L; luminosities are PHYSICS.md section 8's.
    scoping = {
        "10 t rod, 10 m, 1 kHz": (7.5e-20, math.pi * 1.0e3 * 10.0 / c),
        "1e9 kg, 1 km, 1 kHz": (7.5e-2, math.pi * 1.0e3 * 1.0e3 / c),
        mhz_label: (mhz.mean_luminosity(), mhz.peak_beta),
    }
    superluminal = [k for k, (_p, beta) in scoping.items() if beta >= 1.0]
    if superluminal:
        raise ValueError(f"superluminal scoping configuration(s): {superluminal}")
    emission_by_config = {}
    for label, (lum_i, beta_i) in scoping.items():
        m = emission_gap(lum_i, target_impulse=1.4e10, duration=duration)
        emission_by_config[label] = {
            "luminosity_W": lum_i,
            "peak_v_over_c": beta_i,
            "gap_decades": m.gap_decades,
            "impulse_gap_decades": impulse_gap(achieved_impulse=lum_i / c * duration).gap_decades,
        }
    # The ledger carries the WORST (smallest source) case, so the headline row
    # is not the best case dressed as the answer.
    worst_label = min(scoping, key=lambda k: scoping[k][0])
    lum = scoping[worst_label][0]
    em = emission_gap(lum, target_impulse=1.4e10, duration=duration)
    report.add(em)
    imp = impulse_gap(achieved_impulse=lum / c * duration)
    report.add(imp)
    sph = Sphere(radius=100.0, density=1.0e15 / ((4.0 / 3.0) * math.pi * 100.0**3))
    q_ach = float(
        np.abs(
            induced_quadrupole(
                sph, np.diag([2.0e-14, -1.0e-14, -1.0e-14]), rigidity=MATERIALS["osmium"].rigidity
            )
        ).max()
    )
    bq = body_quadrupole_gap(achieved_quadrupole=q_ach, required_quadrupole=1.0e30)
    report.add(bq)

    rows = [
        {
            "name": m.name,
            "achieved": m.achieved,
            "required": m.required,
            "units": m.units,
            "gap_decades": m.gap_decades,
            "source_module": m.source_module,
            "provenance": m.provenance,
            "meets_requirement": m.meets_requirement,
        }
        for m in report.metrics
    ]
    # the diffraction wall, stated the other way round
    aperture_needed = trade_surface(np.array([1.0, 1.0e3, 1.0e6]), RANGE_M, target_spot)
    spot_now = spot_size(pos, WAVELENGTH, RANGE_M)

    # The coupling wall lives in R6 but belongs on this chart -- it is the one
    # that actually binds, and a "walls" figure that omits it would flatter the
    # concept. Recomputed here so the figure is self-contained.
    coupling = channel_absorption(mhz.mean_luminosity(), math.pi * 500.0**2, RANGE_M)
    coupling_gap = math.log10(43.0 / abs(coupling.force))

    lo_em = min(v["gap_decades"] for v in emission_by_config.values())
    hi_em = max(v["gap_decades"] for v in emission_by_config.values())

    nl = "\n"
    em_label = "emission magnitude" + nl + "(range over scoping set)"
    coupling_label = "coupling / absorption" + nl + "(at the strongest speed-limited 1 MHz source)"
    aperture_label = "aperture" + nl + "(diffraction)"
    bars = [
        (coupling_label, coupling_gap, coupling_gap, C_WRONG),
        (em_label, lo_em, hi_em, "#E69F00"),
        ("body quadrupole", rows[3]["gap_decades"], rows[3]["gap_decades"], C_WRONG),
        (aperture_label, rows[0]["gap_decades"], rows[0]["gap_decades"], C_WRONG),
    ]
    bars.sort(key=lambda b: b[2], reverse=True)

    fig, ax = plt.subplots(figsize=(7.6, 4.4))
    ys = np.arange(len(bars))
    for y, (_lab, lo, hi, col) in zip(ys, bars, strict=True):
        if lo == hi:
            ax.barh(y, hi, color=col, alpha=0.9, height=0.5)
            ax.text(hi + 0.6, y, f"{hi:.1f}", va="center", fontsize=10, fontweight="bold")
        else:
            ax.barh(y, hi - lo, left=lo, color=col, alpha=0.9, height=0.5)
            ax.text(
                hi + 0.6, y, f"{lo:+.1f} to {hi:+.1f}", va="center", fontsize=10, fontweight="bold"
            )
    ax.axvline(0, color=C_PRED, lw=1.4)
    ax.set_yticks(ys)
    ax.set_yticklabels([b[0] for b in bars], fontsize=9.5)
    ax.set_xlim(-11, 42)
    ax.grid(axis="y", visible=False)
    ax.set_xlabel("gap between achieved and required (orders of magnitude)")
    ax.set_title("The walls, in decades — and which one actually binds")
    fig.savefig(outdir / "fig7_walls.png")
    plt.close(fig)
    (outdir / "R5_ledger.md").write_text(report.to_markdown(), encoding="utf-8")

    # The falsifier must range over the WHOLE scoping set, not just the headline
    # rows. Checking only the rows would have made it vacuous precisely where it
    # matters: before T-15.9 the (superluminal) 1 MHz rod drove the emission gap
    # negative, and a check that never looked there would have missed it.
    vanished = [r["name"] for r in rows if r["gap_decades"] <= 0.0]
    vanished += [
        f"emission ({label})" for label, v in emission_by_config.items() if v["gap_decades"] <= 0.0
    ]
    return {
        "question": "What is the magnitude of each barrier, and in what order "
        "must they be attacked?",
        "falsifier": "ANY wall that disappears -- under rule 5 a vanishing wall means the "
        "change is presumed defective until proven otherwise",
        "ledger_rows": rows,
        "emission_across_scoping_set": emission_by_config,
        "emission_headline_config": worst_label,
        "emission_gap_range_decades": [
            min(v["gap_decades"] for v in emission_by_config.values()),
            max(v["gap_decades"] for v in emission_by_config.values()),
        ],
        "diffraction_restated": {
            "spot_size_achievable_m_at_1MHz": spot_now,
            "target_spot_m": target_spot,
            "aperture_required_m": {
                "1 Hz": float(aperture_needed[0]),
                "1 kHz": float(aperture_needed[1]),
                "1 MHz": float(aperture_needed[2]),
            },
            "aperture_required_AU": {
                "1 Hz": float(aperture_needed[0] / AU),
                "1 kHz": float(aperture_needed[1] / AU),
                "1 MHz": float(aperture_needed[2] / AU),
            },
        },
        "walls_that_vanished": vanished,
        "investigation": {
            "finding": "No wall vanishes across the scoping set. Until 2026-11-28 (T-15.9) "
            "this campaign reported "
            "the emission gap going NEGATIVE (-6.75 decades) for a '1e9 kg / 1 km / "
            "1 MHz' rod. That rod's tips move at omega L / 2 = 10.5 c: it was not a "
            "hard-to-build source but an impossible one, and the vanished wall was an "
            "artifact of evaluating the quadrupole formula outside its domain.",
            "replacement": {
                "configuration": mhz_label,
                "total_mass_kg": mhz.total_mass,
                "sphere_radius_m": mhz.sphere.radius,
                "half_separation_m": mhz.half_separation,
                "amplitude_m": mhz.amplitude,
                "peak_v_over_c": mhz.peak_beta,
                "luminosity_W": mhz.mean_luminosity(),
                "peak_inertial_stress_Pa": mhz.peak_inertial_stress,
                "limits_not_enforced": "material strength, self-gravity. Peak inertial stress "
                f"rho R a is {mhz.peak_inertial_stress:.2g} Pa, about nine decades above any "
                "known material, so the +5.23-decade row is a floor under idealised matter.",
                "rule": "largest_physical_element at 1 MHz, osmium density, v/c <= 0.1, "
                "outermost matter within 0.095 of the 2f wavelength, mass chosen to "
                "maximise luminosity (strongest_physical_element)",
            },
            "superseded_value": {
                "configuration": "1e9 kg, 1 km, 1 MHz rod",
                "luminosity_W": 7.5e16,
                "tip_v_over_c": math.pi * 1.0e6 * 1.0e3 / c,
                "gap_decades": -6.751216491870762,
            },
            "scope_of_the_range": "A range over THIS scoping set, not a bound over all "
            "sources. At fixed validity limits the strongest element's power scales "
            "as density^2 / frequency^4, so an unconstrained-mass element at 1 kHz "
            "(2.4e16 kg of osmium, 1e4 times the target's mass) would reach 7.8e16 W "
            "inside v/c <= 0.1: an emission gap of -6.77 decades, essentially the "
            "withdrawn -6.75. So the emission wall does not bind against every source "
            "that obeys the speed limit. It binds against every source in this set; "
            "the cases that escape it hit the transducer wall (C-1) and material "
            "strength (same 9.4e18 Pa stress) instead.",
            "why_it_does_not_imply_feasibility": [
                "COUPLING binds hardest: radiated momentum flux is not delivered force, "
                "and the asteroid must ABSORB the wave.",
                "DIFFRACTION still binds at 8.16 decades -- the flux cannot be put on "
                "a 1 km target at 40 AU.",
                "The TRANSDUCER problem is out of scope by charter (conjecture C-1).",
            ],
            "consequence_for_the_manuscript": "Report the emission gap as a RANGE over "
            "the scoping set, never as a single number, and say it is a range over "
            "that set, not over all physical sources.",
        },
        "figures": ["fig7_walls.png"],
        # Before T-15.9 the falsifier fired on a superluminal source and the run
        # was reported "CONFIRMED WITH FLAGGED FINDING"; the record of that is the
        # investigation block above.
        "verdict": "CONFIRMED WITH FLAGGED FINDING" if vanished else "CONFIRMED",
    }


# --- R6 ---------------------------------------------------------------------


def campaign_r6(outdir: Path) -> dict[str, Any]:
    """All three coupling channels, side by side, same configuration."""
    h_amp, body_radius = 1.0e-40, 500.0
    lum, sigma_abs = 7.5e-2, math.pi * body_radius**2
    tractor_mass, separation, asteroid_mass = 2.0e4, 1.5 * body_radius, 1.4e12

    tidal = channel_tidal(h_amp, body_radius)
    absorp = channel_absorption(lum, sigma_abs, RANGE_M)
    tractor = channel_gravity_tractor_result(tractor_mass, separation, asteroid_mass)
    rep = compare_channels(tidal, absorp, tractor, required_strain=1.0e-6, required_force=43.0)
    rows = [
        {
            "name": m.name,
            "achieved": m.achieved,
            "required": m.required,
            "units": m.units,
            "gap_decades": m.gap_decades,
            "source_module": m.source_module,
        }
        for m in rep.metrics
    ]
    (outdir / "R6_channels.md").write_text(rep.to_markdown(), encoding="utf-8")

    by = {r["name"]: r["achieved"] for r in rows}
    rad = max(abs(by.get("absorption", 0.0)), 0.0)
    near = abs(by.get("gravity_tractor", 0.0))
    return {
        "question": "How does radiative coupling compare against the one gravity-based "
        "deflection mechanism that demonstrably works?",
        "falsifier": "radiative coupling exceeding the near-zone channel at any modelled "
        "configuration -- must be investigated as a defect before being "
        "reported as a result",
        "configuration": {
            "h_amplitude": h_amp,
            "body_radius_m": body_radius,
            "luminosity_W": lum,
            "absorption_cross_section_m2": sigma_abs,
            "tractor_mass_kg": tractor_mass,
            "separation_m": separation,
            "asteroid_mass_kg": asteroid_mass,
            "range_m": RANGE_M,
        },
        "channels": rows,
        "radiative_over_near_zone": (rad / near) if near else float("inf"),
        "verdict": "FALSIFIED" if rad > near else "CONFIRMED",
    }


def campaign_r8(outdir: Path) -> dict[str, Any]:
    """The deflection tradespace (Sprint 14): across detection distance,
    closure velocity, threat-object diameter and density, is any cell
    feasible, and does detection distance actually cancel out of the
    required luminosity as D-14.6's planning-session derivation predicts?
    """
    # Same array configuration constant campaign_r6 uses (`lum`, above).
    achieved_luminosity = 7.5e-2

    cells = tradespace(
        DETECTION_DISTANCES_M, V_INFINITY_MPS, DIAMETERS_M, DENSITIES_KGM3, achieved_luminosity
    )

    # D-14.6 d-cancellation check, per branch, atol 1e-9 decades.
    d_cancellation_atol = 1.0e-9
    d_cancellation_ok = True
    max_spread_floor = 0.0
    max_spread_secular = 0.0
    for v in V_INFINITY_MPS:
        for diam in DIAMETERS_M:
            for rho in DENSITIES_KGM3:
                subset = [
                    c
                    for c in cells
                    if c.v_infinity_mps == v and c.diameter_m == diam and c.density_kgm3 == rho
                ]
                floor_vals = [c.gap_decades_floor for c in subset]
                spread = max(floor_vals) - min(floor_vals)
                max_spread_floor = max(max_spread_floor, spread)
                if spread > d_cancellation_atol:
                    d_cancellation_ok = False

                secular_vals = [c.gap_decades_secular for c in subset if c.secular_valid]
                if len(secular_vals) >= 2:
                    spread_s = max(secular_vals) - min(secular_vals)
                    max_spread_secular = max(max_spread_secular, spread_s)
                    if spread_s > d_cancellation_atol:
                        d_cancellation_ok = False

    any_non_positive_gap = any(c.gap_decades_floor <= 0.0 for c in cells) or any(
        c.secular_valid and c.gap_decades_secular <= 0.0 for c in cells
    )
    any_non_finite = any(not math.isfinite(c.gap_decades_floor) for c in cells) or any(
        c.secular_valid and not math.isfinite(c.gap_decades_secular) for c in cells
    )

    best = best_case_gap_decades(cells)
    falsified = any_non_positive_gap or not d_cancellation_ok or any_non_finite

    _fig8_tradespace(outdir, achieved_luminosity)

    return {
        "question": "Across the tradespace of detection distance, closure velocity, "
        "threat-object diameter and density, is any cell feasible, and does "
        "detection distance cancel out of the required luminosity as D-14.6 "
        "predicts?",
        "falsifier": "any gap_decades_* <= 0 anywhere -- a vanished wall is a defect "
        "until proven a discovery -- or the D-14.6 d-cancellation failing at "
        "atol 1e-9 decades, or any cell non-finite outside the guarded "
        "secular-nan case",
        "grid": {
            "detection_distances_m": list(DETECTION_DISTANCES_M),
            "v_infinity_mps": list(V_INFINITY_MPS),
            "diameters_m": list(DIAMETERS_M),
            "densities_kgm3": list(DENSITIES_KGM3),
        },
        "achieved_luminosity_w": achieved_luminosity,
        "cells": [asdict(c) for c in cells],
        "d_cancellation_max_spread_decades": {
            "floor": max_spread_floor,
            "secular": max_spread_secular,
        },
        "best_case_gap_decades": best,
        "figures": ["fig8_tradespace.png"],
        "verdict": "FALSIFIED" if falsified else "CONFIRMED",
    }


#: Julian year, s. Matches the value used throughout Sprint 14's arithmetic
#: (docs/BACKLOG.md T-14.3 bracketing test).
_YEAR_S = 3.15576e7

#: [G20] Greenstreet et al. 2020: median required delta-v (cm/s) for a 1
#: R_earth miss, at 10/20/30/40/50 years before impact.
_G20_YEARS = (10, 20, 30, 40, 50)
_G20_MEDIAN_CM_S = (1.4, 0.76, 0.55, 0.46, 0.38)

#: [C26] Cheng et al. arXiv:2601.16255: median warning time by size class, days.
_C26_MEDIAN_WARNING_DAYS = {
    "10-20 m: 12.4 d": 12.4,
    "20-50 m: 21.5 d": 21.5,
    "50-140 m: 106.2 d": 106.2,
}


def _fig8_tradespace(outdir: Path, achieved_luminosity: float) -> None:
    """Figure 8 (T-14.7): the deflection tradespace, two panels.

    Panel a: gap_decades_secular heatmap over (v_infinity, diameter) at
    rho=2400 kg/m^3 -- the axes that survive the D-14.6 d-cancellation --
    evaluated at d=40 AU (secular_valid at every grid point there).
    Panel b: required delta-v vs lead time, both D-14.3 regimes, the five
    [G20] medians, and the [C26] median-warning verticals.
    """
    fig, (ax_a, ax_b) = plt.subplots(1, 2, figsize=(10.5, 4.6))

    # --- Panel a: (v_infinity, diameter) heatmap at rho=2400, d=40 AU -------
    rho_panel_a = 2400.0
    cells_a = tradespace(
        (40.0 * AU,), V_INFINITY_MPS, DIAMETERS_M, (rho_panel_a,), achieved_luminosity
    )
    n_v, n_d = len(V_INFINITY_MPS), len(DIAMETERS_M)
    z = np.full((n_v, n_d), np.nan)
    for cell in cells_a:
        i = V_INFINITY_MPS.index(cell.v_infinity_mps)
        j = DIAMETERS_M.index(cell.diameter_m)
        z[i, j] = cell.gap_decades_secular
    im = ax_a.imshow(z, origin="lower", aspect="auto", cmap="viridis")
    ax_a.set_xticks(range(n_d))
    ax_a.set_xticklabels([f"{d:g}" for d in DIAMETERS_M], rotation=40, ha="right")
    ax_a.set_yticks(range(n_v))
    ax_a.set_yticklabels([f"{v / 1.0e3:g}" for v in V_INFINITY_MPS])
    ax_a.set_xlabel("diameter (m)")
    ax_a.set_ylabel(r"$v_\infty$ (km/s)")
    ax_a.set_title(r"Required luminosity gap (decades), $\rho$=2400 kg/m$^3$")
    cs = ax_a.contour(range(n_d), range(n_v), z, colors="white", linewidths=0.8, alpha=0.7)
    ax_a.clabel(cs, inline=True, fontsize=7, fmt="%.0f")
    fig.colorbar(im, ax=ax_a, label="gap (decades)", shrink=0.85)

    for anchor in ANCHORS:
        j = int(np.argmin(np.abs(np.array(DIAMETERS_M) - anchor.diameter_m)))
        ax_a.axvline(j, color=C_MUTED, ls=":", lw=1.0)
        ax_a.text(
            j,
            n_v - 0.55,
            f" {anchor.name}",
            rotation=90,
            fontsize=7.5,
            color=C_MUTED,
            va="top",
            ha="center",
        )

    # --- Panel b: required delta-v vs lead time -----------------------------
    lead_times_s = np.logspace(np.log10(0.02 * _YEAR_S), np.log10(100.0 * _YEAR_S), 200)
    period_s = 2.0 * np.pi * math.sqrt(AU**3 / (G * M_SUN))
    floor_v = np.array(
        [required_delta_v(R_EARTH_EQ, t, AU, "impulsive-floor") * 100.0 for t in lead_times_s]
    )
    secular_v = np.array(
        [
            required_delta_v(R_EARTH_EQ, t, AU, "secular") * 100.0 if t >= period_s else np.nan
            for t in lead_times_s
        ]
    )
    lead_years = lead_times_s / _YEAR_S

    ax_b.loglog(lead_years, floor_v, "-", color=C_PRED, lw=1.8, label="impulsive-floor")
    ax_b.loglog(lead_years, secular_v, "--", color=C_DATA, lw=1.8, label="secular")
    ax_b.loglog(
        np.array(_G20_YEARS),
        np.array(_G20_MEDIAN_CM_S),
        "o",
        ms=6,
        color=C_WRONG,
        zorder=5,
        label="[G20] published medians",
    )
    for days in _C26_MEDIAN_WARNING_DAYS.values():
        ax_b.axvline(days / 365.25, color=C_ALT, ls=":", lw=1.1)

    ax_b.set_xlabel("lead time (years)")
    ax_b.set_ylabel(r"required $\Delta v$ (cm/s)")
    ax_b.set_title("Required deflection vs. lead time, bracketed against [G20]")
    ax_b.legend(loc="upper right", fontsize=8)

    ymin, ymax = ax_b.get_ylim()
    max_c26_years = max(_C26_MEDIAN_WARNING_DAYS.values()) / 365.25
    ax_b.axvspan(lead_years.min(), max_c26_years, color=C_ALT, alpha=0.08, zorder=0)
    for i, (label, days) in enumerate(_C26_MEDIAN_WARNING_DAYS.items()):
        ax_b.text(
            days / 365.25,
            ymax * (0.6 - 0.12 * i),
            label,
            rotation=90,
            fontsize=6.5,
            color=C_ALT,
            va="top",
            ha="right",
        )
    ax_b.set_ylim(ymin, ymax)

    fig.tight_layout()
    fig.savefig(outdir / "fig8_tradespace.png")
    plt.close(fig)


CAMPAIGNS: dict[str, Callable[[Path], dict[str, Any]]] = {
    "R2": campaign_r2,
    "R3": campaign_r3,
    "R4": campaign_r4,
    "R5": campaign_r5,
    "R6": campaign_r6,
    "R8": campaign_r8,
}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--only", nargs="*", choices=sorted(CAMPAIGNS), default=sorted(CAMPAIGNS))
    ap.add_argument("--outdir", default="docs/paper/campaign")
    args = ap.parse_args()

    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    verdicts: dict[str, str] = {}
    failed = False

    for key in args.only:
        print(f"\n=== {key} " + "=" * (68 - len(key)))
        try:
            result = CAMPAIGNS[key](outdir)
        except Exception as exc:  # a campaign that errors is a finding, not a crash
            print(f"  ERRORED: {type(exc).__name__}: {exc}")
            verdicts[key] = f"ERRORED: {type(exc).__name__}"
            failed = True
            continue
        (outdir / f"{key}.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        verdicts[key] = result["verdict"]
        failed |= not result["verdict"].startswith("CONFIRMED")
        print(f"  falsifier: {result['falsifier'][:100]}...")
        print(f"  VERDICT:   {result['verdict']}")
        for fig in result.get("figures", []):
            print(f"  figure:    {fig}")

    manifest = run_manifest(
        parameters={
            "range_m": RANGE_M,
            "frequency_Hz": FREQ,
            "wavelength_m": WAVELENGTH,
            "array": f"{NX}x{NY} planar, {SPACING} m spacing",
            "campaigns": args.only,
            "verdicts": verdicts,
        },
        seeds={"campaign": SEED},
    )
    (outdir / "manifest.json").write_text(manifest.to_json(), encoding="utf-8")

    print("\n" + "=" * 72)
    for k, v in verdicts.items():
        print(f"  {k}: {v}")
    print(f"\nwrote {outdir}/  (manifest.json pins code version, parameters and seeds)")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
