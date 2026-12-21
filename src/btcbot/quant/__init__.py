"""Quantitative analysis: indicators, market structure and SMC (Phase 3).

All functions are pure and deterministic. They read only closed (confirmed)
candles; every result at bar ``i`` depends on bars ``<= i`` only (or, for
swing-based structures, on bars up to the confirmation bar, which is
recorded in the result).
"""
