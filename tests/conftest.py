"""Shared fixtures: one synthetic data set per test session (the generator's defaults, seed 7). No secret and no network is needed."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


@pytest.fixture(scope="session")
def synthetic(tmp_path_factory) -> Path:
    from tenderlens.synth.generate import generate

    out = tmp_path_factory.mktemp("synthetic")
    generate(out, seed=7)
    return out


@pytest.fixture(scope="session")
def patterns_run(synthetic, tmp_path_factory) -> tuple[Path, dict]:
    from tenderlens import patterns

    out = tmp_path_factory.mktemp("patterns")
    summary = patterns.run(synthetic, out, perms=20, site=out / "site")
    return out, summary
