"""显式运行的教学反例。两条测试故意失败，不进入项目日常发现范围。"""

from examples.coupon.pricing import payable


def test_threshold():
    assert payable(10000) == 9000


def test_input():
    raise ValueError("这里只是原始输入占位，不应进入 CodePilot 证据")


def test_normal():
    assert payable(10001) == 9001
