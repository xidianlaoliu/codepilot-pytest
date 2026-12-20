"""复现待修缺陷。单位为分，规则为满 100 元减 10 元。"""


def payable(cents: int) -> int:
    return cents - 1_000 if cents > 10_000 else cents
