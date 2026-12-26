# -*- coding: utf-8 -*-
"""Import path and the switch for live tests: `pytest --live` talks to the real sites."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "resources", "lib"))


def pytest_addoption(parser):
    parser.addoption("--live", action="store_true", help="also run the tests that use the network")


def pytest_configure(config):
    config.addinivalue_line("markers", "live: talks to a real site (needs --live)")


def pytest_collection_modifyitems(config, items):
    if not config.getoption("--live"):
        for item in items:
            if "live" in item.keywords:
                item.add_marker(pytest.mark.skip(reason="needs --live"))
