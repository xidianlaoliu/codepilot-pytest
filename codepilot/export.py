"""只导出可供复核的业务证据。避免把未验证的叙述误当作放行理由。"""

from __future__ import annotations

from .store import public


def markdown(record: dict) -> str:
    r = public(record)
    data = r["data"]
    c = data["case"]
    lines = [
        f"# CodePilot 评审 · {c['title']}",
        "",
        f"- 评审编号 `{r['id']}` · 修订 {r['revision']} · 状态 **{r['state']}**",
        f"- 业务日 {c['as_of']} · 单位 {c['unit']} · 模式 {data['mode']}",
        f"- 版本指纹 `{data['fingerprint']}`",
        "- 本报告来自受控样例副本，未修改业务仓库。",
        "",
    ]
    report = data.get("report")
    if report:
        loc = report["location"]
        lines += [
            "## 诊断依据",
            "",
            report["explanation"],
            "",
            f"源码 `{loc['file']}:{loc['line']}`",
            "",
            "```python",
            report["source"].rstrip(),
            "```",
            "",
        ]
        for rule in report["rules"]:
            lines.append(
                f"- {rule['ref']} · [{rule['from_date']}, {rule['until']}) · {rule['description']}"
            )
        lines += [
            "",
            "## 初测与复验",
            "",
            "| 用例 | 输入 | 期望 | 初测 | 复验 |",
            "|---|---:|---:|---:|---:|",
        ]
        base = report["baseline"]
        after = data.get("grade", {}).get("after", {})
        pre = {t["test"]: t["actual"] for t in base["rows"]}
        post = {t["test"]: t["actual"] for t in after.get("rows", [])}
        for t in after.get("rows", base["rows"]):
            n = t["test"]
            lines.append(
                f"| {n} | {t['amount']} | {t['expected']} | {pre.get(n, '—')} | {post.get(n, '—')} |"
            )
        for label, item in (("初测", base), ("复验", after)):
            if item:
                lines += [
                    "",
                    f"{label}批次 `{item['attempt_id']}`，XML 摘要 `{item['report_hash']}`。",
                ]
        if "grade" in data:
            g = data["grade"]
            lines += [
                "",
                f"复验结论 **{g['reason']}**。F2P {g['f2p'][0]}/{g['f2p'][1]}，P2P {g['p2p'][0]}/{g['p2p'][1]}，独立检查 {g['probes'][0]}/{g['probes'][1]}。",
            ]
        for title, source in (("初测", report), ("复验", data.get("grade", {}))):
            counterexample = source.get("witness")
            if counterexample:
                w = counterexample
                lines += [
                    "",
                    f"{title}最小反例（{c['unit']}） · 输入 {w['amount']}，实现返回 {w['actual']}，条款要求 {w['expected']}。",
                ]
        for opt in data["options"]:
            selected = opt["id"] == data.get("selection", {}).get("option")
            lines += [
                "",
                f"### {opt['label']}" + ("（本次选择）" if selected else ""),
                f"差异编号 `{opt['id']}`",
                "",
                "```diff",
                opt["diff"].rstrip(),
                "```",
            ]
        lines += [
            "",
            f"模型状态 `{data['model']['state']}`。模型建议只作参考，审批依据为可复核字段、证据和实际复验。",
        ]
    if data.get("error"):
        lines += ["", f"停止原因 `{data['error']}`。"]
    lines += ["", "## 状态记录", ""]
    for entry in data["events"]:
        lines.append(f"- {entry['at']} · {entry['state']}")
    for run in data["runs"]:
        lines += [
            "",
            f"- `{run['run_id']}` · {run['phase']} · {run['duration_ms']} ms · 调用 {run['rounds']} 轮",
        ]
    return "\n".join(lines) + "\n"
