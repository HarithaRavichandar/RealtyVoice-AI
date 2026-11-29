# -*- coding: utf-8 -*-
"""Project-wide pytest setup.

Runs before any test module imports the app. The rate limiter is turned off
for the suite because hundreds of requests come from one test client; the
limiter has its own tests that switch it on explicitly.
"""

import os

os.environ["RATE_LIMIT_ENABLED"] = "false"
# The existing suite exercises the demo (SQLite) dataset. Live-by-default has its
# own tests, which switch the mode back with the ``live_mode`` fixture.
os.environ.setdefault("PROPERTY_SEARCH_MODE", "demo")
