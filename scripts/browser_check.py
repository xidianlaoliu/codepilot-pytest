# /// script
# requires-python = ">=3.12"
# dependencies = ["playwright==1.66.1"]
# ///
"""真实浏览器检查。临时数据目录，不向浏览器注入虚构业务数据，录制字幕独立于产品。"""

import argparse
import socket
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def server(model):
    with tempfile.TemporaryDirectory() as work, socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        origin = f"http://127.0.0.1:{port}"
        cmd = [
            str(ROOT / ".venv/bin/python"),
            "-B",
            "-m",
            "codepilot",
            "--home",
            work,
            "serve",
            "--port",
            str(port),
        ]
        if model:
            cmd += ["--mlx", ".codepilot/models/qwen17", "--encoder", ".codepilot/models/bge"]
        proc = subprocess.Popen(cmd, cwd=ROOT)
        try:
            for _ in range(180):
                if proc.poll() is not None:
                    raise RuntimeError("本地服务退出")
                try:
                    with urlopen(origin + "/api/health", timeout=0.4) as response:
                        if response.status == 200:
                            break
                except OSError:
                    time.sleep(0.2)
            else:
                raise TimeoutError("本地服务未就绪")
            yield origin
        finally:
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=45)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--record", action="store_true")
    p.add_argument("--model", action="store_true")
    p.add_argument("--chromium", action="store_true")
    args = p.parse_args()
    target = args.out.resolve()
    target.mkdir(parents=True, exist_ok=True)
    size = {"width": 1440, "height": 990}
    with server(args.model) as origin, sync_playwright() as pw:
        browser = pw.chromium.launch(channel=None if args.chromium else "chrome", headless=True)
        ctx = browser.new_context(
            viewport=size,
            locale="zh-CN",
            record_video_dir=target if args.record else None,
            record_video_size=size if args.record else None,
        )
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on(
            "response",
            lambda r: errors.append(str(r.status) + " " + r.url) if r.status >= 400 else None,
        )

        def click(s):
            page.get_by_role("button", name=s, exact=True).click()

        def wait(s):
            expect(page.get_by_text(s, exact=True).first).to_be_visible(timeout=45000)

        def shot(s):
            page.screenshot(path=target / (s + ".png"), full_page=True)
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")

        def select(s):
            click("新建评审")
            page.get_by_role("dialog").get_by_text(s, exact=True).click()

        def caption(n, title, seconds=5):
            if not args.record:
                return
            page.evaluate(
                """([num,subtitle])=>{
               const caption=document.createElement("div")
               caption.id="video-caption"
               caption.style.cssText="position:fixed;left:0;right:0;bottom:0;display:flex;align-items:center;justify-content:center;gap:25px;padding:22px 24px;background:#102039f7;color:#fff;font-size:23px;font-weight:520;z-index:99;border-top:3px solid #5081ff;pointer-events:none"
               const numLabel=document.createElement("b")
               numLabel.style.cssText="font:600 16px monospace;color:#a4c1ff"
               numLabel.textContent="CodePilot  /  "+num
               caption.append(numLabel,document.createTextNode(subtitle))
               document.body.append(caption)
            }""",
                [str(n).zfill(2), title],
            )
            page.wait_for_timeout(int(seconds * 1000))
            page.evaluate("document.getElementById('video-caption').remove()")

        def bottom():
            page.evaluate("window.scrollTo({top:document.body.scrollHeight,behavior:'smooth'})")

        def top():
            page.evaluate("window.scrollTo({top:0,behavior:'instant'})")

        page.goto(origin)
        wait("批准并复验")
        wait("同一份代码，换个规则版本？")
        shot("review")
        if args.model:
            wait("模型引用与参数已核对")
            page.get_by_text("模型引用与参数已核对").click()
            shot("local")
            click("重新诊断")
            click("停止任务")
            wait("已停止")
            shot("cancelled")
        else:
            caption(1, "订单刚好 100 元，本应少付 10 元。先看真实 pytest 的失败证据。", 5)
            page.get_by_text("同一份代码，换个规则版本？").click()
            wait("调整源码")
            wait("复核测试")
            shot("contrast")
            caption(2, "同一个失败，冬季要修代码，秋季却要复核测试。区别在于是否包含门槛。", 6)
            click("批准并复验")
            wait("复验通过")
            shot("approved")
            caption(3, "审批绑定差异版本。只在副本把 > 改成 >=，再独立运行所有用例。", 5)
            bottom()
            caption(4, "确认原失败被修复、原通过项没退化，再看额外的边界检查。", 5)
            with page.expect_download() as info:
                page.get_by_role("link", name="导出报告").click()
            content = info.value.path().read_text()
            assert "VERIFIED" in content and "F2P" in content
            (target / "verified.md").write_text(content, encoding="utf-8")
            page.reload()
            wait("复验通过")
            select("满减修复后，低一分钱也能用券")
            wait("试试错误补丁")
            click("试试错误补丁")
            caption(
                5,
                "试一个看似可行的改法，把门槛降到 99.99 元。这次测试只覆盖 99、100 和 101 元。",
                6,
            )
            click("批准并复验")
            wait("补丁未通过")
            shot("rejected")
            assert "独立边界" in page.locator("body").inner_text()
            caption(6, "三个原用例都通过了，独立复验仍拒绝这份补丁。", 5)
            bottom()
            caption(7, "看最小反例。99.99 元被误算为 89.99 元，错误可以直接写成回归断言。", 6)
            top()
            select("旧活动的门槛测试应该沿用吗")
            wait("复核测试")
            shot("stale")
            caption(8, "历史规则明确要求超过 100 元。保留正确实现，让人重新核对测试预期。", 5)
            select("新会员首单券出现两份有效口径")
            wait("需要确认")
            shot("conflict")
            caption(9, "两份有效规则互相冲突时，暂缓修改，避免模型替业务方做决定。", 5)
            select("测试全绿，但遗漏了门槛金额")
            wait("补充用例")
            assert "payable(10000)" in page.locator("body").inner_text()
            shot("coverage")
            caption(10, "即使当前测试全绿，整数边界分析仍能找出漏测输入。", 5)
            select("49 元包邮仍被加收运费")
            wait("批准并复验")
            click("拒绝")
            click("确认拒绝")
            wait("已拒绝")
            click("评审记录")
            page.get_by_label("搜索评审").fill("运费")
            expect(page.locator(".historyItem")).to_have_count(1)
            page.locator(".historyItem").first.click()
            wait("已拒绝")
            page.get_by_role("navigation").get_by_role("button", name="规则库").click()
            page.get_by_label("业务日").fill("2026-10-15")
            wait("秋季满减券")
            page.get_by_label("业务日").fill("2026-12-15")
            wait("冬季满减券")
            shot("library")
            caption(11, "规则按日期和适用范围选版。语义检索帮助查找，不直接授权。", 4)
            page.get_by_label("搜索条款").fill("冬季")
            wait("冬季满减券")
            click("评测实验室")
            wait("错误补丁放行数")
            wait("公开仓库 · 文件定位")
            expect(page.locator(".loc .picked")).to_contain_text("60/85")
            shot("evaluation")
            caption(
                12,
                "41 个错误候选里，只测原失败项漏掉 18 个，完整可见测试漏掉 2 个，独立复验漏掉 0 个。",
                7,
            )
            page.locator(".loc").scroll_into_view_if_needed()
            page.locator(".loc").evaluate("el=>el.scrollIntoView({block:'center'})")
            caption(
                13,
                "在三个公开仓库的 85 道题中，标题加符号排序有 60 次在前三名找到修改文件。这是定位，不是修复。",
                7,
            )
            page.get_by_label("选择定位实验仓库").select_option(label="pytest-dev/pytest")
            click("正文 BM25")
            expect(page.locator(".loc .picked")).to_contain_text("14/19")
            page.locator(".sampleList summary").first.click()
            page.locator(".sampleList input").check()
            expect(page.locator(".sampleBody details")).to_have_count(5)
            page.locator(".sampleBody summary").first.click()
            page.locator(".loc").evaluate("el=>el.scrollIntoView({block:'center'})")
            shot("localization")
            caption(14, "保留未命中的问题、实际修改路径和前五名候选，才能复核排序为什么失误。", 5)
            page.locator(".sampleList summary").first.click()
            bottom()
            caption(
                15,
                "真实本地模型可能填对字段，却解释错原因。用证据决定放行，保留原始结果供复核。",
                6,
            )
            if not args.record:
                page.set_viewport_size({"width": 375, "height": 760})
                shot("bench-mobile")
                click("展开菜单")
                click("新建评审")
                page.get_by_role("dialog").get_by_text(
                    "满 100 元的订单没有减 10 元", exact=True
                ).click()
                wait("批准并复验")
                shot("mobile")
                click("批准并复验")
                wait("复验通过")
        assert not errors, errors
        ctx.close()
        if page.video:
            print("录屏", page.video.path())
        browser.close()
        print(
            "通过：真实页面、手动审批入口、任务隔离与资料展示"
            if not args.model
            else "通过：本地模型与主动取消"
        )


if __name__ == "__main__":
    main()
