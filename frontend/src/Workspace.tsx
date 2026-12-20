import { useState, useEffect } from "react"
import {
  ArrowRight,
  ChevronRight,
  Check,
  ShieldCheck,
  AlertTriangle,
  BookOpen,
  History,
  Download,
  Square,
  RotateCw,
  FileCode2,
  ArrowUpRight,
  LoaderCircle,
  GitPullRequestArrow,
  Activity,
} from "lucide-react"
import { api, Proposal, Review, running, states, domains, money, dateTime, tone } from "./model"
import { Diff, Results, RuleBox, Status, Progress, Versions } from "./visuals"

type Props = {
  review: Review
  busy: boolean
  onStart: (id: string) => void
  onDecide: (proposal: string, approve: boolean) => void
  onCancel: () => void
  onRules: () => void
}
const verification: Record<string, string> = {
  VERIFIED: "原失败已修复，没有发现新增回归。",
  UNFIXED: "原有失败项仍未修复。",
  REGRESSION: "原失败已修复，却破坏了原本通过的用例。",
  PROBE_FAILED: "可见用例全绿，独立边界检查发现了新错误。",
  RULE_MISMATCH: "检查通过，但仍有整数输入与有效规则不符。",
}

type Version = {
  rule: string
  text: string
  as_of: string
  verdict: string
  reason: string
  input: number
  value: number
  selected: boolean
  conflict: boolean
}
function Compare({ r }: { r: Review }) {
  const [versions, set] = useState<Version[]>([])
  const [stale, mark] = useState(false)
  const c = r.data.case
  useEffect(() => {
    let live = true
    api<Version[]>("reviews/" + r.id + "/versions")
      .then((rows) => {
        if (live) set(rows)
      })
      .catch(() => {
        if (live) mark(true)
      })
    return () => {
      live = false
    }
  }, [r.id, r.revision])
  if (stale) return <p className="empty">对照不可用，请重新诊断以核实当前生效版本。</p>
  if (versions.length < 2) return null
  const labels: Record<string, string> = {
    FIX_CODE: "调整源码",
    REVIEW_TEST: "复核测试",
    REVIEW_COVERAGE: "补充用例",
    PASSED: "通过",
    BLOCKED: "暂缓修改",
  }
  return (
    <details className="compare" open={r.state === "REVIEW_TEST" || r.state === "BLOCKED"}>
      <summary>
        <span>同一份代码，换个规则版本？</span>
        <ChevronRight />
      </summary>
      <p>固定源码和用例，只比较条款。下表以 {money(versions[0].input, c)} 为输入。</p>
      {versions.map((v) => (
        <div className={"variant" + (v.selected ? " selected" : "")} key={v.rule}>
          <div className="spread">
            <code>{v.rule}</code>
            <b>{labels[v.verdict]}</b>
          </div>
          <small>
            {v.conflict ? "同期冲突" : v.selected ? "本次适用" : "对照版本"} · 应返回{" "}
            {money(v.value, c)}
          </small>
        </div>
      ))}
    </details>
  )
}

function Timeline({ r }: { r: Review }) {
  return (
    <section className="panel timeline">
      <div className="panelhead">
        <h2>
          <Activity />
          执行记录
        </h2>
        <span className="tiny">按阶段查看</span>
      </div>
      {r.data.events.map((x) => (
        <div key={x.seq} className="timelineRow">
          <i className={tone(x.state)} />
          <span>{states[x.state] || x.state}</span>
          <small>{new Date(x.at).toLocaleTimeString("zh-CN", { hour12: false })}</small>
        </div>
      ))}
      {r.data.runs.map((run) => (
        <details key={run.run_id}>
          <summary>
            <span>
              {run.phase === "ANALYZING" ? "初测与诊断" : "审批后复验"} · {run.duration_ms.toFixed(0)}{" "}
              ms
            </span>
            <ChevronRight />
          </summary>
          <p>
            运行编号 <code>{run.run_id}</code>
          </p>
          <p>
            {run.rounds} 轮模型 · {run.tool_count} 次工具
            {run.tokens !== null
              ? " · " + run.tokens + (run.usage_reported ? " Token" : " 估算 Token")
              : ""}
          </p>
          {run.trace
            .filter((t) => t.kind === "end" || t.kind === "event")
            .map((t, index) => (
              <div key={index} className="timelineRow">
                <code>{t.event || t.name}</code>
                <small>
                  {t.duration_ns !== undefined
                    ? (t.duration_ns / 1000000).toFixed(1) + " ms"
                    : t.action || t.reason || t.status || ""}
                </small>
              </div>
            ))}
        </details>
      ))}
    </section>
  )
}

function Patch({
  r,
  choice,
  setChoice,
  busy,
  decide,
}: {
  r: Review
  choice: Proposal
  setChoice: (s: string) => void
  busy: boolean
  decide: Props["onDecide"]
}) {
  const [confirming, setConfirming] = useState(false)
  const ready = r.state === "AWAITING_APPROVAL"
  return (
    <section className="panel patch">
      <div className="panelhead">
        <h2>
          <GitPullRequestArrow />
          {ready ? "候选补丁" : "选择的补丁"}
        </h2>
        <span className="tiny">仅修改副本</span>
      </div>
      {ready && (r.data.options?.length || 0) > 1 && (
        <div className="choices" role="group" aria-label="选择候选补丁">
          {r.data.options?.map((p) => (
            <button
              key={p.id}
              aria-pressed={choice.id === p.id}
              onClick={() => {
                setChoice(p.id)
                setConfirming(false)
              }}
            >
              {p.kind === "rule" ? "按规则修复" : "试试错误补丁"}
            </button>
          ))}
        </div>
      )}
      {ready && choice.kind === "challenge" && (
        <div className="notice warn">
          <AlertTriangle />
          对照实验将门槛降低一个单位。观察它能否通过原有测试和独立复验。
        </div>
      )}
      <Diff choice={choice} />
      {ready && (
        <div className="approval">
          {confirming ? (
            <>
              <p>拒绝后本次评审会结束，不会执行补丁。</p>
              <button disabled={busy} onClick={() => setConfirming(false)}>
                返回
              </button>
              <button className="danger" disabled={busy} onClick={() => decide(choice.id, false)}>
                确认拒绝
              </button>
            </>
          ) : (
            <>
              <span>
                <ShieldCheck />
                审批绑定 <code>{choice.id.slice(0, 8)}</code>
              </span>
              <button disabled={busy} onClick={() => setConfirming(true)}>
                拒绝
              </button>
              <button className="primary" disabled={busy} onClick={() => decide(choice.id, true)}>
                <Check />
                批准并复验
              </button>
            </>
          )}
        </div>
      )}
    </section>
  )
}

export function Workspace({ review: r, busy, onStart, onDecide, onCancel, onRules }: Props) {
  const [selected, select] = useState("")
  const d = r.data,
    c = d.case,
    report = d.report,
    grade = d.grade
  const active = running(r.state)
  const choice = d.options?.find((x) => x.id === (d.selection?.option || selected)) ?? d.options?.[0]
  const failed = report?.baseline.rows.find((x) => !x.passed)
  const missed = grade?.after.rows.find((x) => !x.passed)
  const witness = grade ? grade.witness : report?.witness
  const rounds = d.progress?.filter((t) => t.event === "agent.round").length ?? 0
  const statusText = d.control
    ? "等待当前操作退出并清理工作目录…"
    : rounds > 0
      ? "本地模型正在复核证据 · 第 " + rounds + " 轮"
      : r.state === "ANALYZING"
        ? "在独立目录里运行 pytest，核对生效规则…"
        : "正在新副本中执行原用例和独立检查…"
  const title = grade
    ? verification[grade.reason]
    : r.state === "DECLINED"
      ? "已拒绝此补丁，未执行复验。"
      : r.state === "STALE"
        ? "审批依据已变化，请重新诊断。"
        : r.state === "CANCELLED"
          ? "评审已停止。"
          : r.state === "FAILED"
            ? "运行未完成，请检查执行记录或重新诊断。"
            : r.state === "AWAITING_APPROVAL" && failed
              ? `输入 ${money(failed.amount, c)} 时，实际返回 ${money(failed.actual, c)}，有效条款与测试均要求 ${money(failed.expected, c)}。`
              : report?.explanation
  return (
    <>
      <div className="titleline">
        <div>
          <div className="overline">
            {domains[c.domain]} <i /> {c.rule_id} <i /> {dateTime(r.created_at)}
          </div>
          <h1>{c.title}</h1>
        </div>
        <div className="actions">
          {!active && (
            <a className="button" href={"/api/reviews/" + r.id + "/report"} download>
              <Download />
              导出报告
            </a>
          )}
          {active ? (
            <button disabled={busy || !!d.control} onClick={onCancel}>
              <Square />
              {d.control ? "正在停止" : "停止任务"}
            </button>
          ) : (
            <button disabled={busy} onClick={() => onStart(c.id)}>
              <RotateCw />
              重新诊断
            </button>
          )}
        </div>
      </div>
      <div className="columns">
        <div className="stack">
          <section className="panel lead">
            <Progress review={r} />
            <div className="summary" aria-live="polite">
              <div className="spread">
                <Status value={r.state} />
                <code className="tag">#{r.id.slice(0, 8)}</code>
              </div>
              {active ? (
                <p className="working">
                  <LoaderCircle className="spin" />
                  {statusText}
                </p>
              ) : (
                <>
                  <p>
                    {title} {d.error && <code>{d.error}</code>}
                  </p>
                  {!grade && failed && r.state === "AWAITING_APPROVAL" && (
                    <div className="measure">
                      <div>
                        <small>{c.unit === "分" ? "订单输入" : "累计积分"}</small>
                        <strong>{money(failed.amount, c)}</strong>
                      </div>
                      <div>
                        <small>测试预期</small>
                        <strong>{money(failed.expected, c)}</strong>
                      </div>
                      <div>
                        <small>实际返回</small>
                        <strong className="negative">{money(failed.actual, c)}</strong>
                      </div>
                      <div>
                        <small>差额</small>
                        <strong>{money(Math.abs(failed.actual - failed.expected), c)}</strong>
                      </div>
                    </div>
                  )}
                  {grade && (
                    <>
                      <div className="measure">
                        {[
                          ["原失败修复", grade.f2p],
                          ["原通过保留", grade.p2p],
                          ["独立检查", grade.probes],
                        ].map(([label, score]) => (
                          <div key={String(label)}>
                            <small>{label}</small>
                            <strong className={score[0] === score[1] ? "positive" : "negative"}>
                              {score[0]} / {score[1]}
                            </strong>
                          </div>
                        ))}
                        <div>
                          <small>规则一致</small>
                          <strong className={grade.rule_match ? "positive" : "negative"}>
                            {grade.rule_match ? "是" : "否"}
                          </strong>
                        </div>
                      </div>
                      {missed && (
                        <div className="notice bad">
                          <AlertTriangle />
                          输入 {money(missed.amount, c)} 时，应为 {money(missed.expected, c)}
                          ，副本实际返回 {money(missed.actual, c)}。
                        </div>
                      )}
                    </>
                  )}
                </>
              )}
            </div>
          </section>
          {choice && r.state !== "STALE" && (
            <Patch r={r} choice={choice} setChoice={select} busy={busy} decide={onDecide} />
          )}
          {witness && (
            <details
              className="panel counter"
              open={r.state === "REVIEW_COVERAGE" || r.state === "REJECTED"}
            >
              <summary>
                <span>
                  <FileCode2 /> 最小反例 · {money(witness.amount, c)}
                </span>
                <ChevronRight />
              </summary>
              <p>
                在支持的非负整数范围内，第一次与有效条款出现分歧的输入是 {money(witness.amount, c)}。
                {grade ? "候选补丁" : "当前实现"}返回 {money(witness.actual, c)}，应为{" "}
                {money(witness.expected, c)}。
              </p>
              <pre>
                assert payable({witness.amount}) == {witness.expected}
              </pre>
              <small>可复制到回归测试。仅显示建议，不自动改测试文件。</small>
            </details>
          )}
          {report && <Results baseline={report.baseline} after={grade?.after} c={c} />}
          {report && !choice && (
            <section className="panel patch">
              <div className="panelhead">
                <h2>
                  <FileCode2 />
                  受测源码
                </h2>
                <code>pricing.py</code>
              </div>
              <pre>{report.source}</pre>
            </section>
          )}
          {grade && (
            <p className="footnote">
              <ShieldCheck />
              本次复验只对上方受控样例和规则版本有效。原文件未被覆盖。
            </p>
          )}
        </div>
        <aside className="stack sidepanel">
          <section className="panel rules">
            <div className="panelhead">
              <h2>
                <BookOpen />
                业务依据
              </h2>
              <button className="link" onClick={onRules}>
                规则库
                <ArrowUpRight />
              </button>
            </div>
            <p className="ruledate">
              业务日期 <b>{c.as_of}</b>
            </p>
            {report?.rules.map((rule) => (
              <RuleBox rule={rule} key={rule.ref} />
            ))}
            {report && !report.rules.length && (
              <p className="empty">当天没有可用条款。请核实规则编号和适用时间。</p>
            )}
            {report && <Compare r={r} />}
            <div className="rulehint">
              {report?.location && (
                <span>
                  <FileCode2 /> {report.location.file}
                  <b>第 {report.location.line} 行</b>
                </span>
              )}
              <span>
                <History />
                数据来源
                <b>
                  {d.mode === "rules" ? "本地规则" : d.mode === "mlx" ? "规则 + 本地模型" : d.mode}
                </b>
              </span>
            </div>
            {d.model?.state === "FALLBACK" && (
              <p className="empty">已退回规则判断 · {d.model.reason}</p>
            )}
            {d.model?.answer && (
              <details className="modelNote">
                <summary>
                  模型引用与参数已核对
                  <ChevronRight />
                </summary>
                <p>{d.model.calls?.join(" → ")}</p>
                <p>以下文字未核验，不作为审批依据。</p>
                <p>{d.model.answer.analysis}</p>
              </details>
            )}
          </section>
          <Timeline r={r} />
          <Versions review={r} />
          {r.state === "VERIFIED" && c.id === "coupon" && (
            <button className="next" disabled={busy} onClick={() => onStart("sparse")}>
              挑战未覆盖的边界
              <ArrowRight />
            </button>
          )}
        </aside>
      </div>
    </>
  )
}
