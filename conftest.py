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

# Isolate provider flags and external API keys from any local .env so tests
# always start with documented defaults and never use live credentials.
os.environ["PROVIDER_99ACRES_ENABLED"] = "true"
os.environ["PROVIDER_MAGICBRICKS_ENABLED"] = "false"
os.environ["PROVIDER_HOUSING_ENABLED"] = "false"
os.environ["PROVIDER_NOBROKER_ENABLED"] = "false"
os.environ["PROVIDER_SQUAREYARDS_ENABLED"] = "false"
os.environ["APISH_API_KEY"] = ""
os.environ["SCRAPPA_API_KEY"] = ""
