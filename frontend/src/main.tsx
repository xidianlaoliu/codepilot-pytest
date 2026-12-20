import { useEffect, useState, useRef } from "react"
import { createRoot } from "react-dom/client"
import {
  Plus,
  PanelLeft,
  BookOpen,
  History,
  FlaskConical,
  LayoutDashboard,
  ChevronRight,
  ChevronDown,
  ShieldCheck,
  GitBranch,
  X,
  Search,
  ArrowUpRight,
  LoaderCircle,
} from "lucide-react"
import { api, Catalog, ReviewItem, Review, running, domains, tone } from "./model"
import { Workspace } from "./Workspace"
import { Evaluation, Library, HistoryView } from "./Library"
import "./style.css"

const tabs = { desk: "评审工作台", history: "评审记录", rules: "规则库", bench: "评测实验室" }
type Tab = keyof typeof tabs
const icons = { desk: LayoutDashboard, history: History, rules: BookOpen, bench: FlaskConical }

function Picker({
  catalog,
  close,
  start,
}: {
  catalog: Catalog
  close: () => void
  start: (id: string) => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [filter, set] = useState("")
  useEffect(() => {
    dialog.current?.showModal()
  }, [])
  const items = catalog.cases.filter((c) =>
    (domains[c.domain] + c.title + c.id + c.rule_id)
      .toLowerCase()
      .includes(filter.toLowerCase().trim()),
  )
  return (
    <dialog
      ref={dialog}
      aria-labelledby="pickerTitle"
      onCancel={close}
      onClick={(e) => {
        if (e.target === dialog.current) close()
      }}
    >
      <section>
        <div className="spread">
          <h2 id="pickerTitle">选择要诊断的场景</h2>
          <button className="icon" aria-label="关闭" onClick={close}>
            <X />
          </button>
        </div>
        <p>将在隔离副本中执行真实 pytest。不会改动原文件。</p>
        <label className="field">
          <Search />
          <input
            placeholder="搜索业务场景或规则编号"
            aria-label="搜索场景"
            value={filter}
            onChange={(e) => set(e.target.value)}
            autoFocus
          />
        </label>
        <div className="picklist">
          {items.map((c) => (
            <button key={c.id} onClick={() => start(c.id)}>
              <small>{domains[c.domain]}</small>
              <span>{c.title}</span>
              <code>{c.rule_id}</code>
              <ChevronRight />
            </button>
          ))}
          {items.length === 0 && <p>没有匹配的场景</p>}
        </div>
      </section>
    </dialog>
  )
}

function App() {
  const [tab, show] = useState<Tab>("desk")
  const [catalog, save] = useState<Catalog>()
  const [recent, update] = useState<ReviewItem[]>([])
  const [current, focus] = useState<Review>()
  const [busy, lock] = useState(false)
  const [picker, pick] = useState(false)
  const [menu, toggle] = useState(false)
  const [error, setError] = useState("")
  const seq = useRef(0)
  const inFlight = useRef(false)
  const refresh = async () => update(await api<ReviewItem[]>("reviews"))
  const load = async (fn: () => Promise<Review>) => {
    if (inFlight.current) return
    inFlight.current = true
    const token = ++seq.current
    lock(true)
    show("desk")
    toggle(false)
    pick(false)
    setError("")
    try {
      const r = await fn()
      if (token === seq.current) {
        focus(r)
        await refresh()
      }
    } catch (e) {
      setError((e as Error).message)
      if (current)
        try {
          focus(await api<Review>("reviews/" + current.id))
        } catch {
          /* 保留首次异常 */
        }
    } finally {
      lock(false)
      inFlight.current = false
    }
  }
  const open = (id: string) => load(() => api<Review>("reviews/" + id))
  const start = (id: string) =>
    load(() => api<Review>("reviews", { case_id: id, request_id: crypto.randomUUID() }))
  useEffect(() => {
    async function init() {
      const catalog = await api<Catalog>("catalog")
      save(catalog)
      const list = await api<ReviewItem[]>("reviews")
      update(list)
      if (list.length) await open(list[0].id)
      else await start("coupon")
    }
    init().catch((e) => setError(e.message))
  }, [])
  useEffect(() => {
    if (!current || !running(current.state) || busy) return
    const token = seq.current
    let done = false
    let retry: number | undefined
    const stream = new EventSource("/api/reviews/" + current.id + "/events")
    function receive(r: Review) {
      if (done || token !== seq.current) return
      focus((prev) =>
        prev?.id === r.id && r.revision >= prev.revision
          ? prev.data.control && running(r.state)
            ? { ...r, data: { ...r.data, control: prev.data.control } }
            : r
          : prev,
      )
      if (!running(r.state)) {
        stream.close()
        refresh().catch((e) => setError(e.message))
      }
    }
    stream.onmessage = (msg) => receive(JSON.parse(msg.data))
    // 某些代理不支持长连接。退回 GET，仍以服务端版本为准。
    stream.onerror = () => {
      stream.close()
      const fallback = async () => {
        if (done || token !== seq.current) return
        try {
          const r = await api<Review>("reviews/" + current.id)
          receive(r)
          if (running(r.state) && !done) retry = window.setTimeout(fallback, 750)
        } catch (e) {
          if (!done) setError((e as Error).message)
        }
      }
      if (!done) retry = window.setTimeout(fallback, 350)
    }
    return () => {
      done = true
      stream.close()
      clearTimeout(retry)
    }
  }, [current?.id, current?.state, busy])
  useEffect(() => {
    window.scrollTo({ top: 0 })
  }, [tab, current?.id])
  const navigate = (t: Tab) => {
    show(t)
    toggle(false)
    setError("")
    if (t === "history") refresh().catch((e) => setError(e.message))
  }
  return (
    <div className="shell">
      {menu && <button aria-label="关闭侧栏" className="shade" onClick={() => toggle(false)} />}
      <aside className={"nav" + (menu ? " expanded" : "")}>
        <div className="brand">
          <img src="/mark.svg" alt="" /> CodePilot
        </div>
        <button
          className="new"
          disabled={!catalog || busy}
          onClick={() => {
            toggle(false)
            pick(true)
          }}
        >
          <Plus />
          新建评审
        </button>
        <nav>
          {(Object.keys(tabs) as Tab[]).map((k) => {
            const I = icons[k]
            return (
              <button
                key={k}
                className={tab === k ? "active" : ""}
                aria-current={tab === k ? "page" : undefined}
                onClick={() => navigate(k)}
              >
                <I />
                {tabs[k]}
              </button>
            )
          })}
        </nav>
        <div className="recents">
          <div className="navlabel">最近评审</div>
          {recent.slice(0, 6).map((r) => (
            <button
              key={r.id}
              disabled={busy}
              onClick={() => open(r.id)}
              className={current?.id === r.id && tab === "desk" ? "viewing" : ""}
            >
              <i className={tone(r.state)} />
              <span>{catalog?.cases.find((c) => c.id === r.case_id)?.title || r.case_id}</span>
            </button>
          ))}
        </div>
        <div className="navfoot">
          <ShieldCheck />
          <span>
            <strong>本地隔离环境</strong>
            <small>
              {catalog?.storage === "sqlite" ? "SQLite" : "PostgreSQL"} · v{catalog?.version}
            </small>
          </span>
        </div>
      </aside>
      <main>
        <header className="top">
          <button className="icon hamburger" aria-label="展开菜单" onClick={() => toggle(true)}>
            <PanelLeft />
          </button>
          <div className="crumb">
            <GitBranch />
            codepilot-pytest
            <ChevronRight />
            <strong>{tabs[tab]}</strong>
          </div>
          <div className="topright">
            <span className="env">
              <i />
              {catalog?.mode === "mlx" ? "本地模型复核" : "本地规则模式"}
            </span>
            <button disabled={!catalog || busy} className="pick" onClick={() => pick(true)}>
              切换场景
              <ChevronDown />
            </button>
          </div>
        </header>
        <div className="canvas">
          {error && (
            <div className="notice bad" role="alert">
              {error}
              <button className="link" onClick={() => location.reload()}>
                刷新页面
              </button>
            </div>
          )}
          {!catalog ? (
            <div className="loading">
              <LoaderCircle className="spin" />
              连接本地服务
            </div>
          ) : tab === "rules" ? (
            <Library catalog={catalog} />
          ) : tab === "bench" ? (
            <Evaluation start={start} />
          ) : tab === "history" ? (
            <HistoryView list={recent} catalog={catalog} open={open} />
          ) : current ? (
            <Workspace
              key={current.id}
              review={current}
              busy={busy}
              onStart={start}
              onRules={() => navigate("rules")}
              onDecide={(proposal, approve) =>
                load(() =>
                  api<Review>("reviews/" + current.id + "/decision", {
                    revision: current.revision,
                    proposal_id: proposal,
                    approve,
                  }),
                )
              }
              onCancel={() => load(() => api<Review>("reviews/" + current.id + "/cancel", {}))}
            />
          ) : (
            <div className="loading">
              <LoaderCircle className="spin" />
              运行首个本地示例…
            </div>
          )}
          <footer>
            <span>CodePilot · Python 业务规则评审</span>
            <button className="link" onClick={() => navigate("bench")}>
              查看评测依据 <ArrowUpRight />
            </button>
          </footer>
        </div>
      </main>
      {picker && catalog && <Picker catalog={catalog} start={start} close={() => pick(false)} />}
    </div>
  )
}
createRoot(document.getElementById("root")!).render(<App />)
