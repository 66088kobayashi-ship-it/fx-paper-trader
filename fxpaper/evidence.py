"""Evidence meter: testing by betting (Shafer 2021; Ramdas, Grünwald, Vovk & Shafer 2023).

A bettor starts with 1 and, before each trade's outcome x_t is known, stakes a fixed
fraction of its money on "the mean is positive": wealth *= 1 + lam * z_t, where
z_t = max(x_t / unit, -CAP). If the strategy has no edge (E[z_t | past] <= 0), the
wealth is a nonnegative supermartingale, so by Ville's inequality the chance that it
EVER reaches 1/alpha is at most alpha. The meter can be read every day and stopped at
any time without breaking that guarantee (no fixed sample size, no peeking problem).

The meter is the average wealth of bettors with different stakes (LAMBDAS), which is
again a test supermartingale; the best stake dominates after a while.

Note: the tested mean is that of z (losses below -CAP units are counted as -CAP);
CAP is set far beyond any loss seen in the history, and LAMBDAS stay <= 1/CAP so no
bettor can go below zero.
"""
from __future__ import annotations

import numpy as np

LAMBDAS = (0.025, 0.05, 0.1, 0.2)
CAP = 5.0
PASS = 20.0  # 1 / alpha, alpha = 5%


def z_scores(x, unit: float) -> np.ndarray:
    return np.maximum(np.asarray(x, dtype=float) / unit, -CAP)


def eprocess(x, unit: float, lambdas=LAMBDAS) -> np.ndarray:
    """Meter value after each outcome (same length as x)."""
    lam = np.asarray(lambdas, dtype=float)
    if lam.max() * CAP > 1.0 + 1e-12:
        raise ValueError("a stake above 1/CAP could lose more than everything")
    z = z_scores(x, unit)
    if len(z) == 0:
        return np.zeros(0)
    with np.errstate(divide="ignore"):  # a bettor that loses everything stays at 0
        logw = np.cumsum(np.log1p(np.outer(z, lam)), axis=0)
    return np.exp(logw).mean(axis=1)


def first_pass(e: np.ndarray, level: float = PASS) -> int | None:
    """Index of the first outcome after which the meter reached `level`, or None."""
    hit = np.flatnonzero(e >= level)
    return int(hit[0]) if len(hit) else None
