"""Ejecuta la suite con unittest discover y devuelve el código de salida."""

import os
import sys
import unittest


def main():
    tests_dir = os.path.dirname(os.path.abspath(__file__))
    project_root = os.path.dirname(tests_dir)
    if project_root not in sys.path:
        sys.path.insert(0, project_root)

    suite = unittest.TestLoader().discover(
        start_dir=tests_dir,
        pattern="test*.py",
        top_level_dir=project_root,
    )
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
