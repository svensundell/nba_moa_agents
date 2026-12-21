"""Entrée Python du ZIP Hosted Agent."""

import os
import runpy
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "packages"))
module = "nba.sports_host" if os.getenv("NBA_SPORTS_VERSION") else "nba.hosted"
runpy.run_module(module, run_name="__main__")
