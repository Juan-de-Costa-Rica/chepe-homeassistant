"""Tests for the Chepe integration's wire and allow list; they run with no Home Assistant.

Run from `integration/`: `python3 -m unittest`. The two modules under test are loaded
by path, as top level modules, because the package's `__init__.py` imports
`homeassistant`, which is not installed where these run.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "custom_components", "chepe"))
