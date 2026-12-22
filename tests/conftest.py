from __future__ import annotations

import os

# Tests never read a developer's own settings.
for name in [n for n in os.environ if n.startswith("PRISM_") and n != "PRISM_TEST_DATABASE_URL"]:
    del os.environ[name]
