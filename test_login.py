from app import FAILS, login_blocked, record_fail
FAILS.clear()
for _ in range(5):
    record_fail("Bob")
assert login_blocked("bob")
assert not login_blocked("alice")
print("ok")