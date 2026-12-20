"""一个独立的配送费服务示例。CodePilot 不导入本模块。"""

def standard_delivery(total: int) -> int:
    return total + 600 if total < 4_900 else total


def first_order(total: int) -> int:
    return total - 500 if total >= 2_000 else total
