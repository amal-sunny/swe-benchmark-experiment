import numpy as np
from sklearn.preprocessing import OneHotEncoder
train = np.array([['1234567890'], ['67890']])
test = np.array([['abc']], dtype='<U3')
ohe = OneHotEncoder(dtype=bool, handle_unknown='ignore')
ohe.fit(train)
res = ohe.transform(test)
assert res.shape == (1, 2), "PILOT_ASSERTION_V1"
