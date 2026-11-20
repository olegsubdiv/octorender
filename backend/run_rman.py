"""PyInstaller entry point.

rman/main.py uses package-relative imports (`from . import config`), which
only work when the module is imported as part of the `rman` package. When
PyInstaller's Analysis targets a script path directly, it executes that
script as a bare top-level module with no package context, so the relative
imports fail at startup ("attempted relative import with no known parent
package"). Importing rman.main here (rather than running it as a script)
gives it the proper package context.
"""
from rman.main import main

if __name__ == "__main__":
    main()
