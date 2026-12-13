"""bh-1e1b9k: every test gets its own HOME, fenced or not, and uv keeps its shared cache.

The bwrap fence gives the run ONE tmpfs ``$HOME`` that every xdist worker shares, so a test that
kept it shared ``$HOME/.dolt`` and friends with its siblings (the bh-m3bp1q race). The stateful
fixtures now redirect HOME per test in every adapter, so no test depends on a fence side effect
for its HOME; the redirect hides uv's default cache (it lives under HOME), so UV_CACHE_DIR is
pinned first. These checks hold identically under ``bwrap`` and ``none``.
"""

from __future__ import annotations

import os
from pathlib import Path

import stateful_fixtures as sf


def test_home_is_a_per_test_directory_under_the_pytest_tmp_root(tmp_path_factory):
    home = Path(os.environ["HOME"])
    assert home.is_relative_to(tmp_path_factory.getbasetemp()), (
        "HOME must be this run's per-test sandbox, never the fence's shared tmpfs or the operator's"
    )


def test_uv_keeps_an_explicit_cache_outside_the_per_test_home(tmp_path_factory):
    cache = Path(os.environ["UV_CACHE_DIR"])
    assert cache.is_absolute()
    assert not cache.is_relative_to(Path(os.environ["HOME"])), (
        "a cache under the per-test HOME would make uv re-download for every test"
    )


def test_the_shared_uv_cache_prefers_the_runs_own_setting_then_xdg_then_home():
    assert sf._shared_uv_cache_dir({"UV_CACHE_DIR": "/c", "HOME": "/h"}) == "/c"
    assert sf._shared_uv_cache_dir({"XDG_CACHE_HOME": "/x", "HOME": "/h"}) == "/x/uv"
    assert sf._shared_uv_cache_dir({"HOME": "/h"}) == "/h/.cache/uv"
