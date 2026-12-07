"""Geometry co-registration tools for Reykjanes satellite scenes."""

import os

# The Windows Conda MKL default can crash NumPy tensordot in phase correlation.
os.environ.setdefault("MKL_THREADING_LAYER", "SEQUENTIAL")
