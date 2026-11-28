from sympy import MatrixSymbol, BlockDiagMatrix
n, m, l = 2, 2, 2
A = MatrixSymbol('A', n, n)
B = MatrixSymbol('B', m, m)
C = MatrixSymbol('C', l, l)
X = BlockDiagMatrix(A, B, C)
assert X.blocks[1, 1] == B, "PILOT_ASSERTION_V1"
