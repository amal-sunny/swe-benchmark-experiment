import numpy as np
import pandas as pd
import xarray as xr

x = xr.DataArray(np.arange(10), dims=["x"], coords={"x": np.arange(10)})
y = xr.DataArray(np.arange(5), dims=["y"], coords={"y": np.arange(5)})
a = x * y
b = x
D = xr.Dataset({"a": a, "b": b})
stacked = D.to_stacked_array("features", sample_dims=["x"])
unstacked = stacked.to_unstacked_dataset("features")
assert unstacked.identical(D), "PILOT_ASSERTION_V1"