import { useState } from "react"
import { FolderSearch, ChevronRight } from "lucide-react"
import { Bench } from "./model"

type PathRank = { rank: number | null; all3: boolean; top5: string[] }
type Strategy = "body_plain" | "title_plain" | "body_symbols" | "title_symbols" | "fusion"
type Entry = Record<Strategy, PathRank> & {
  id: string
  commit: string
  indexed: number
  targets: string[]
}
export type SearchResult = { repo: string; rows: Entry[] }
const names: Record<Strategy, string> = {
  body_plain: "正文 BM25",
  body_symbols: "正文 + 路径与符号",
  title_plain: "标题 BM25",
  title_symbols: "标题 + 路径与符号",
  fusion: "四路 RRF",
}
const strategies = Object.keys(names) as Strategy[]

export function Localization({ b }: { b: Bench }) {
  const datasets = [b.localization, b["localization-xarray"], b["localization-sphinx"]].filter(
    (item): item is SearchResult => !!item,
  )
  const [repo, choose] = useState("")
  const [method, rank] = useState<Strategy>("title_symbols")
  const [onlyMissing, missed] = useState(false)
  const rows = datasets
    .filter((item) => !repo || item.repo === repo)
    .flatMap((item) => item.rows.map((row) => ({ ...row, repo: item.repo })))
  if (!rows.length) return null
  const examples = rows.filter((row) => !onlyMissing || (row[method].rank ?? 999) > 3)
  return (
    <section className="panel card full loc">
      <div className="spread">
        <h2>
          <FolderSearch />
          公开仓库 · 文件定位
        </h2>
        <select value={repo} onChange={(e) => choose(e.target.value)} aria-label="选择定位实验仓库">
          <option value="">全部仓库</option>
          {datasets.map((item) => (
            <option key={item.repo}>{item.repo}</option>
          ))}
        </select>
      </div>
      <p>
        SWE-bench Verified 中的 {rows.length}{" "}
        个任务。只读取修复前的源码，按用户问题查找候选文件。这里不运行上游测试，不计官方解决率。
      </p>
      <div className="overflow">
        <table>
          <thead>
            <tr>
              <th>方案</th>
              <th>首位命中</th>
              <th>前三命中</th>
              <th>前五命中</th>
              <th>前三覆盖全部目标</th>
              <th>MRR</th>
            </tr>
          </thead>
          <tbody>
            {strategies.map((methodId) => {
              const positions = rows.map((r) => r[methodId].rank ?? Infinity)
              const hits = (k: number) => positions.filter((n) => n <= k).length
              return (
                <tr key={methodId} className={methodId === method ? "picked" : ""}>
                  <td>
                    <button
                      type="button"
                      className="link"
                      aria-pressed={method === methodId}
                      onClick={() => rank(methodId)}
                    >
                      {names[methodId]}
                    </button>
                  </td>
                  <td>
                    {hits(1)}/{rows.length}
                  </td>
                  <td>
                    {hits(3)}/{rows.length}
                  </td>
                  <td>
                    {hits(5)}/{rows.length}
                  </td>
                  <td>
                    {rows.filter((row) => row[methodId].all3).length}/{rows.length}
                  </td>
                  <td>{(positions.reduce((acc, n) => acc + 1 / n, 0) / rows.length).toFixed(4)}</td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
      <div className="benchFoot">
        至少命中一个开发者修改的 Python 文件即算命中。点击表格中的方案名，在下方核对排名和漏查。
      </div>
      <details className="sampleList">
        <summary>
          <b>查看逐题结果 · {names[method]}</b>
          <ChevronRight />
        </summary>
        <label>
          <input
            type="checkbox"
            checked={onlyMissing}
            onChange={(e) => missed(e.currentTarget.checked)}
          />
          只看前三漏查（当前 {examples.length} 条）
        </label>
        <div className="sampleBody">
          {examples.map((row) => (
            <details key={row.id}>
              <summary>
                <code>{row.id}</code>
                <span className={(row[method].rank ?? 999) <= 3 ? "positive" : "negative"}>
                  首个目标 · {row[method].rank ?? "未命中"}
                </span>
              </summary>
              <p>
                参考补丁修改 <code>{row.targets.join("、")}</code>
                <br />
                索引 {row.indexed} 个文件 · 修复前版本 <code>{row.commit.slice(0, 10)}</code>
              </p>
              <ol>
                {row[method].top5.map((f) => (
                  <li key={f} className={row.targets.includes(f) ? "positive" : ""}>
                    <code>{f}</code>
                  </li>
                ))}
              </ol>
            </details>
          ))}
        </div>
      </details>
    </section>
  )
}
