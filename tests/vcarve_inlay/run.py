# SPDX-License-Identifier: LGPL-2.1-or-later
# SPDX-FileCopyrightText: 2026 Billy Huddleston <billy@ivdc.com>

"""Run the tests headless: FreeCADCmd --safe-mode tests/vcarve_inlay/run.py [test name ...]"""

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import freecad  # noqa: E402

freecad.__path__.append(os.path.join(os.path.dirname(os.path.dirname(HERE)), "freecad"))

names = [a for a in sys.argv[1:] if not a.endswith(".py") and not a.startswith("-")]
loader = unittest.defaultTestLoader
suite = loader.loadTestsFromNames(names) if names else loader.loadTestsFromName("test_vcarve_inlay")
result = unittest.TextTestRunner(verbosity=2).run(suite)
print("TESTS", "OK" if result.wasSuccessful() else "FAILED")
