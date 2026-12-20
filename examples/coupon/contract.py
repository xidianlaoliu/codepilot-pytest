"""同一组业务断言用于每一个候选版本，由 replay.py 在副本中显式运行。"""

from pricing import payable


def test_below():
    assert payable(9_999) == 9_999


def test_exact():
    assert payable(10_000) == 9_000


def test_above():
    assert payable(10_001) == 9_001
