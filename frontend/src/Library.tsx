import { Localization } from "./Localization"
import { useEffect, useState } from "react"
import {
  Search,
  ArrowRight,
  BookMarked,
  CheckCircle2,
  Layers,
  FlaskConical,
  ArrowUpRight,
} from "lucide-react"
import { Bench, Catalog, ReviewItem, api, domains, dateTime, Domain } from "./model"
import { RuleBox, Status } from "./visuals"

function Heading({ label, title, text }: { label: string; title: string; text: string }) {
  return (
    <div className="libraryTitle">
      <div className="overline">{label}</div>
      <h1>{title}</h1>
      <p>{text}</p>
    </div>
  )
}

export function HistoryView({
  list,
  open,
  catalog,
}: {
  list: ReviewItem[]
  open: (id: string) => void
  catalog: Catalog
}) {
  const [text, setText] = useState("")
  const name = (id: string) => catalog.cases.find((c) => c.id === id)?.title || id
  const docs = list.filter((item) =>
    (name(item.case_id) + item.id).toLowerCase().includes(text.toLowerCase().trim()),
  )
  return (
    <>
      <Heading
        label="REVIEWS"
        title="评审记录"
        text="这里保留当前浏览器最近的 40 条评审。等待审批的记录可以继续处理。"
      />
      <section className="panel">
        <div className="filterbar">
          <label className="field">
            <Search />
            <input
              aria-label="搜索评审"
              placeholder="搜索案例名或评审编号"
              value={text}
              onChange={(e) => setText(e.target.value)}
            />
          </label>
          <span className="tiny">{docs.length} 条记录</span>
        </div>
        {docs.length ? (
          docs.map((r) => (
            <button key={r.id} className="historyItem" onClick={() => open(r.id)}>
              <code>#{r.id.slice(0, 8)}</code>
              <b>{name(r.case_id)}</b>
              <Status value={r.state} />
              <small>{dateTime(r.created_at)}</small>
              <ArrowRight />
            </button>
          ))
        ) : (
          <p className="empty">没有匹配的记录。</p>
        )}
      </section>
    </>
  )
}

export function Library({ catalog }: { catalog: Catalog }) {
  const [domain, setDomain] = useState<Domain>("coupon")
  const [query, setQuery] = useState("")
  const [day, choose] = useState("2026-12-15")
  const [ids, setIds] = useState<string[]>([])
  const [error, setError] = useState("")
  useEffect(() => {
    let ok = true
    setIds([])
    setError("")
    const task = setTimeout(() => {
      if (query.trim() && day)
        api<string[]>("search?" + new URLSearchParams({ domain, q: query, as_of: day }))
          .then((xs) => {
            if (ok) setIds(xs)
          })
          .catch((e) => {
            if (ok) setError(e.message)
          })
    }, 200)
    return () => {
      ok = false
      clearTimeout(task)
    }
  }, [domain, query, day])
  const items = catalog.rules
    .filter(
      (r) =>
        r.domain === domain && r.from_date <= day && day < r.until && (!query || ids.includes(r.ref)),
    )
    .sort((a, b) => ids.indexOf(a.ref) - ids.indexOf(b.ref))
  return (
    <>
      <Heading
        label="RULE CATALOG"
        title="规则库"
        text={
          "先按业务域和日期过滤，再用 " +
          (catalog.retrieval === "bm25"
            ? "BM25"
            : catalog.retrieval === "rrf"
              ? "BM25 + 本地 BGE"
              : "BM25 + pgvector") +
          " 搜索候选。审批只认编号对应的唯一生效条款。"
        }
      />
      <section className="panel">
        <div className="filterbar">
          <label className="field">
            <Search />
            <input
              aria-label="搜索条款"
              placeholder="试试“满减”或 CPN-100"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
          </label>
          <select
            aria-label="业务域"
            value={domain}
            onChange={(e) => setDomain(e.target.value as Domain)}
          >
            {Object.entries(domains).map(([k, v]) => (
              <option value={k} key={k}>
                {v}
              </option>
            ))}
          </select>
          <input
            aria-label="业务日"
            type="date"
            value={day}
            onChange={(e) => choose(e.target.value)}
          />
        </div>
        <div className="rulegrid">
          {items.map((r) => (
            <div key={r.ref}>
              <RuleBox rule={r} />
              <div className="codeRule">
                <BookMarked /> amount {r.condition[0]} {r.condition[1]} <ArrowRight />{" "}
                {r.condition[2] > 0 ? "+" : ""}
                {r.condition[2]}
              </div>
            </div>
          ))}
        </div>
        {!items.length && (
          <p className="empty">{error || "没有匹配的有效条款。请检查日期和关键词。"}</p>
        )}
      </section>
    </>
  )
}

const gates: Record<string, string> = {
  original: "只看原失败项",
  visible: "全部可见测试",
  extended: "增加独立探针",
  policy: "再核对规则",
}
export function Evaluation({ start }: { start: (id: string) => void }) {
  const [b, setB] = useState<Bench>()
  const [error, err] = useState("")
  useEffect(() => {
    api<Bench>("benchmarks")
      .then(setB)
      .catch((e) => err(e.message))
  }, [])
  if (!b?.repair || !b.retrieval)
    return <p className="empty">{error || "正在读取随版本保存的评测数据…"}</p>
  const m = b.repair.summary
  const bad = b.repair.rows.filter((r) => !r.truth && r.gates.visible)
  const misses = b.retrieval.rows.filter((x) => x.rrf[0] !== x.target)
  const models = [
    { id: "1.7B · 单选", g: b["mlx-groups"] },
    { id: "4B · 单选", g: b["mlx4-groups"] },
    { id: "4B · 短 JSON（追加）", g: b["mlx4-freeform"] },
  ]
  return (
    <>
      <Heading
        label="EVALUATION"
        title="评测实验室"
        text="结果按工作负载分开记录。自建规则案例、公开仓库定位与真实模型回放各有独立分母。"
      />
      <div className="benchgrid">
        <section className="panel card">
          <h2>
            <Layers />
            错误补丁放行数
          </h2>
          <p>
            {m.eligible_cases ?? 7} 个可修复场景生成 {m.candidate_pairs} 个案例与候选组合，共{" "}
            {m.unique_candidates} 种候选源码。越少越好。
          </p>
          {Object.entries(m.gates).map(([id, g]) => (
            <div className="barrow" key={id}>
              <span>{gates[id]}</span>
              <div>
                <i style={{ width: (g.wrong_accepted / g.wrong_n) * 100 + "%" }} />
              </div>
              <b>
                {g.wrong_accepted} / {g.wrong_n}
              </b>
            </div>
          ))}
          <p className="positive">
            <CheckCircle2 />
            完整流程误拒正确候选 {m.gates.policy.correct_rejected} / {m.gates.policy.correct_n}
          </p>
          <div className="benchFoot">候选由程序生成，未测量大模型修复率。</div>
        </section>
        <section className="panel card">
          <h2>
            <BookMarked />
            有效规则排在首位
          </h2>
          <p>固定业务日期和领域，比较同一组中文问句的首位命中与平均倒数排名。</p>
          <table>
            <thead>
              <tr>
                <th>检索策略</th>
                <th>Hit@1</th>
                <th>MRR</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(b.retrieval.summary).map(([id, g]) => (
                <tr key={id}>
                  <td>
                    {
                      (
                        { bm25: "关键词 BM25", dense: "向量 BGE", rrf: "融合 RRF" } as Record<
                          string,
                          string
                        >
                      )[id]
                    }
                  </td>
                  <td>
                    {g.hit1} / {g.n}
                  </td>
                  <td>{g.mrr.toFixed(3)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {misses.length > 0 && (
            <div className="benchFoot">
              融合仍漏掉的首位结果 · {misses[0].query}，目标 {misses[0].target}
            </div>
          )}
        </section>
        <Localization b={b} />
        <section className="panel card full">
          <h2>
            <FlaskConical />
            真实本地模型 · 评审分流
          </h2>
          <p>
            按任务计五类决策的正确数。对同一批场景逐步提供材料。模型选择前不会看到程序的判定或独立探针。
          </p>
          <div className="overflow">
            <table>
              <thead>
                <tr>
                  <th>本地 Qwen3</th>
                  <th>A 失败摘要</th>
                  <th>B 加可见报告</th>
                  <th>C 再加检索条款</th>
                  <th>D 改用精确条款</th>
                </tr>
              </thead>
              <tbody>
                {models.map(
                  ({ id, g }) =>
                    g && (
                      <tr key={id}>
                        <td>{id}</td>
                        {["A", "B", "C", "D"].map((k) => (
                          <td key={k}>
                            {g.summary[k].correct} / {g.summary[k].n}
                          </td>
                        ))}
                      </tr>
                    ),
                )}
              </tbody>
            </table>
          </div>
          <div className="benchFoot">
            1.7B
            的四组输出都选择了第一项。规则冲突与改动授权由程序判定。多轮引用核对另计，字段正确也可能伴随错误解释。
          </div>
        </section>
        <section className="panel card full">
          <h2>
            <FlaskConical />
            模型填对了字段，解释就可靠吗？
          </h2>
          <p>
            对需要修复的场景，模型从三个可用工具中逐步选择，检查引用行号、测试、条款编号和修正参数。点击查看保存的本地模型原文。
          </p>
          <div className="modelGrid">
            {[b["mlx-tools"], b["mlx4-tools"]].map(
              (exp, i) =>
                exp && (
                  <div key={i}>
                    <b>
                      Qwen3 · {i ? "4B" : "1.7B"}　字段通过 {exp.summary.matched}/{exp.summary.n}
                    </b>
                    {exp.rows.map((row) => (
                      <details key={row.case}>
                        <summary>
                          {row.case}
                          <span className={row.advice.answer ? "positive" : "negative"}>
                            {row.advice.answer ? "字段相符" : "退回规则"}
                          </span>
                        </summary>
                        <p>{row.advice.answer?.analysis || "未通过结构化输出校验。"}</p>
                      </details>
                    ))}
                  </div>
                ),
            )}
          </div>
          <div className="benchFoot">
            对照 shipping · 4,900 并不小于
            4,900。若模型的解释声称条件成立，即使参数正确，也应以执行结果为准。
          </div>
        </section>
        <section className="panel card full">
          <h2>
            <FlaskConical />
            复盘可见测试漏掉的错误
          </h2>
          {bad.map((r) => (
            <button
              className="historyItem"
              key={r.case + r.candidate.join("")}
              onClick={() => start(r.case)}
            >
              <code>{r.case}</code>
              <b>
                amount {r.candidate[0]} {r.candidate[1]} · 增量 {r.candidate[2]}
              </b>
              <span className="negative">独立复验拒绝</span>重跑案例
              <ArrowUpRight />
            </button>
          ))}
        </section>
      </div>
    </>
  )
}
