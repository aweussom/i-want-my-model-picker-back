"""Run the hidden tests for stages 1..N against logq.py in the current directory.

Used as aider's --test-cmd. Aider runs it from the work repo root, so the
current directory is where logq.py lives. Exit 0 only if every test passes.
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))

if len(sys.argv) != 2 or not sys.argv[1].isdigit():
    sys.exit("usage: run_stages.py N   (run hidden tests for stages 1..N)")
last_stage = int(sys.argv[1])

sys.path.insert(0, os.getcwd())
sys.path.insert(1, HERE)

loader = unittest.TestLoader()
suite = unittest.TestSuite()
for stage in range(1, last_stage + 1):
    module_name = f"test_stage{stage:02d}"
    if not os.path.exists(os.path.join(HERE, module_name + ".py")):
        sys.exit(f"run_stages.py: no {module_name}.py in {HERE}")
    suite.addTests(loader.loadTestsFromName(module_name))

result = unittest.TextTestRunner(verbosity=1).run(suite)
sys.exit(0 if result.wasSuccessful() else 1)
