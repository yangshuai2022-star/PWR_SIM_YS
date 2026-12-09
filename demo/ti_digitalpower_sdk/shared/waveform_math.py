import numpy as np

# NumPy 1.x exposes the same integration through trapz.
trapezoid = np.trapezoid if hasattr(np, "trapezoid") else np.trapz
