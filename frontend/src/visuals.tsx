import { CheckCircle2, XCircle, FileCode2, Layers, ChevronRight } from "lucide-react"
import { Case, Evidence, Proposal, Review, Rule, states, tone, money } from "./model"

export function Status({ value }: { value: string }) {
  return (
    <span className={"pill " + tone(value)}>
      <i />
      {states[value] || value}
    </span>
  )
}

export function Progress({ review: r }: { review: Review }) {
  const phase =
    r.state === "ANALYZING"
      ? 0
      : r.state === "AWAITING_APPROVAL"
        ? 2
        : r.state === "VERIFYING"
          ? 3
          : r.data.grade
            ? 4
            : r.data.selection
              ? 2
              : 1
  const terminal = [
    "CANCELLED",
    "DECLINED",
    "STALE",
    "FAILED",
    "REJECTED",
    "BLOCKED",
    "REVIEW_COVERAGE",
    "REVIEW_TEST",
    "PASSED",
  ].includes(r.state)
  return (
    <ol className="steps" aria-label="评审进度">
      {["执行初测", "核对规则", "人工审批", "独立复验"].map((label, i) => {
        const passed = i < phase || (i === 1 && r.state === "PASSED")
        const current = i === phase && !passed
        return (
          <li
            key={label}
            className={
              i === 3 && r.state === "REJECTED"
                ? "rejected"
                : passed
                  ? "finished"
                  : current
                    ? terminal
                      ? "paused"
                      : "now"
                    : ""
            }
          >
            <span>
              {i === 3 && r.state === "REJECTED" ? <XCircle /> : passed ? <CheckCircle2 /> : i + 1}
            </span>
            {label}
          </li>
        )
      })}
    </ol>
  )
}

export function Results({ baseline, after, c }: { baseline: Evidence; after?: Evidence; c: Case }) {
  const list = after?.rows ?? baseline.rows
  const failed = list.filter((x) => !x.passed).length
  return (
    <section className="panel tablepanel">
      <div className="panelhead">
        <h2>
          <Layers />
          {after ? "复验结果" : "初始测试"}
        </h2>
        <span className={"counts " + (failed ? "bad" : "good")}>
          {list.length - failed} 通过 · {failed} 失败
        </span>
      </div>
      <div className="overflow">
        <table>
          <thead>
            <tr>
              <th>pytest 用例</th>
              <th>输入</th>
              <th>预期</th>
              {after && <th>初测</th>}
              <th>{after ? "复验" : "实际"}</th>
              <th>结果</th>
            </tr>
          </thead>
          <tbody>
            {list.map((row) => {
              const original = baseline.rows.find((x) => x.test === row.test)
              return (
                <tr key={row.test} className={!row.passed ? "failed" : ""}>
                  <td>
                    <code>{row.test}</code>
                    {row.group === "probe" && <small className="probe">独立</small>}
                  </td>
                  <td>{money(row.amount, c)}</td>
                  <td>{money(row.expected, c)}</td>
                  {after && (
                    <td className={original && !original.passed ? "negative" : ""}>
                      {original ? money(original.actual, c) : "—"}
                    </td>
                  )}
                  <td className={!row.passed ? "negative" : ""}>{money(row.actual, c)}</td>
                  <td>
                    <span className={row.passed ? "positive" : "negative"}>
                      {row.passed ? <CheckCircle2 /> : <XCircle />} {row.passed ? "通过" : "失败"}
                    </span>
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
    </section>
  )
}

export function RuleBox({ rule: r }: { rule: Rule }) {
  return (
    <div className="rule">
      <div className="spread">
        <code>{r.id}</code>
        <span className="version">{r.version}</span>
      </div>
      <h3>{r.title}</h3>
      <p>{r.description}</p>
      <small>
        {r.from_date} 至 {r.until}（不含）
      </small>
    </div>
  )
}

export function Diff({ choice: p }: { choice: Proposal }) {
  return (
    <div className="diff">
      <div className="file">
        <span>
          <FileCode2 /> pricing.py
        </span>
        <span>
          <em>+1</em> <b>−1</b>
        </span>
      </div>
      <div className="codebox" tabIndex={0} aria-label="补丁差异">
        {p.diff
          .trimEnd()
          .split("\n")
          .slice(3)
          .map((line, i) => (
            <div key={i} className={line[0] === "+" ? "added" : line[0] === "-" ? "removed" : "same"}>
              <span>{i === 0 ? "1" : "2"}</span>
              <b>{line[0]}</b>
              <code>{line.slice(1)}</code>
            </div>
          ))}
      </div>
    </div>
  )
}

export function Versions({ review: r }: { review: Review }) {
  const base = r.data.report?.baseline
  return (
    <details className="panel meta">
      <summary>
        <span>版本与证据</span>
        <ChevronRight />
      </summary>
      {Object.entries({
        评审编号: r.id,
        输入版本: r.data.fingerprint,
        初测批次: base?.attempt_id,
        源码: base?.source_hash,
        测试: base?.test_hash,
        报告: base?.report_hash,
        复验批次: r.data.grade?.after.attempt_id,
        复验报告: r.data.grade?.after.report_hash,
      }).map(
        ([k, v]) =>
          v && (
            <p key={k}>
              {k}
              <code>{v}</code>
            </p>
          ),
      )}
    </details>
  )
}
