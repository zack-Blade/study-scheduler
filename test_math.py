from app import try_verify_math as t
assert t("2x + 3 = 7") == [2]
assert t("x^2 - 4 = 0") == [-2, 2]
assert t("__import__('os').getcwd() = 1") is None
assert t("9^9^9 = x") is None
print("ok")