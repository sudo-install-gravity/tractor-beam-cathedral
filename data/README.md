# Ephemeris data

JPL data files used by `gwtb.solarsystem`. `kernels/` is committed so that tests and CI run
offline; `tests/unit/test_solarsystem_units.py` checks every file against the SHA-256 below.

| File | What it is | Source | SHA-256 |
|---|---|---|---|
| `de440_2029_2060.bsp` | DE440 planets + Moon, 2029-01-01 to 2060-01-01 TDB | Excerpt of `de440s.bsp` (sha256 c1c7feea…49f2), https://naif.jpl.nasa.gov/pub/naif/generic_kernels/spk/planets/ | `e2a3e4704881939cd49139daf2f74888baef143de233bd38982af18aed8eba12` |
| `sb441n16_2029_2060.bsp` | 16 perturbing asteroids (DE441 masses), same span, heliocentric | Excerpt of `sb441-n16.bsp`, https://ssd.jpl.nasa.gov/ftp/eph/small_bodies/asteroids_de441/ | `66f9dff81d251e61900fe695c71de79b14fae43625064d54651695af35d71806` |
| `gm_de440.tpc` | Gravitational parameters | https://naif.jpl.nasa.gov/pub/naif/generic_kernels/pck/gm_de440.tpc (unmodified) | `924ddf4fb9ead9fe8a1aa55780bcabde40b09d00065d58226e24b68d8092f140` |

Retrieved 2026-11-23. The excerpts contain unaltered Chebyshev records; they are renamed because
they are not the original files. Reproduce:

```
python -m jplephem excerpt 2029/1/1 2060/1/1 de440s.bsp de440_2029_2060.bsp
python -m jplephem excerpt 2029/1/1 2060/1/1 https://ssd.jpl.nasa.gov/ftp/eph/small_bodies/asteroids_de441/sb441-n16.bsp sb441n16_2029_2060.bsp
```

then **zero-pad each file to a multiple of 1024 bytes**. `jplephem` 2.24 writes the last DAF record
short; NAIF's CSPICE then fails on the final segments (Earth, for the first file) with
`SPICE(DAFBEGGTEND)`. Our own reader tolerated it, which is why only the CSPICE cross-check found it.

Other dates: excerpt your own span, put the files in a directory, and set `GWTB_KERNEL_DIR` to it
(keeping the file names above). `kernels_full/` is git-ignored scratch space for full kernels.

`de440s.bsp` is NAIF's short (1849–2150) edition of DE440. The CSPICE cross-check reads these same
excerpts, so it validates the reader, not the excerpting.

Ephemeris reference: Park, Folkner, Williams & Boggs, *Astron. J.* **161**:105 (2021).
