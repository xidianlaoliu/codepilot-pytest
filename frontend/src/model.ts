export type Domain = "coupon" | "shipping" | "points"
export type Case = {
  id: string
  title: string
  rule_id: string
  domain: Domain
  unit: string
  as_of: string
  checks: number[][]
}
export type Rule = {
  id: string
  version: string
  ref: string
  title: string
  description: string
  domain: Domain
  from_date: string
  until: string
  condition: [string, number, number]
}
export type Catalog = {
  cases: Case[]
  rules: Rule[]
  mode: string
  storage: string
  retrieval: string
  version: string
}
export type ReviewItem = {
  id: string
  case_id: string
  state: string
  revision: number
  created_at: string
  updated_at: string
}
export type Witness = { amount: number; expected: number; actual: number }
export type Row = {
  test: string
  amount: number
  expected: number
  actual: number
  group: string
  passed: boolean
}
export type Evidence = {
  attempt_id: string
  rows: Row[]
  source_hash: string
  report_hash: string
  test_hash: string
  exit_code: number
}
export type Proposal = {
  id: string
  label: string
  kind: string
  diff: string
  condition: [string, number, number]
}
export type Trace = {
  name: string
  time_ns: number
  duration_ns?: number
  kind: string
  event?: string
  action?: string
  status?: string
  reason?: string
  attempt_id?: string
  round?: number
}
export type Run = {
  run_id: string
  phase: string
  duration_ms: number
  rounds: number
  tool_count: number
  tokens: number | null
  usage_reported: boolean
  trace: Trace[]
}
export type Review = ReviewItem & {
  data: {
    progress?: Trace[]
    case: Case
    mode: string
    fingerprint: string
    control?: string
    error?: string
    run_id: string
    events: { at: string; state: string; seq: number }[]
    runs: Run[]
    report?: {
      witness?: Witness
      verdict: string
      reason: string
      explanation: string
      source: string
      location: { line: number; file: string; text: string }
      rules: Rule[]
      baseline: Evidence
    }
    options?: Proposal[]
    selection?: { revision: number; option: string; approve: boolean }
    model?: {
      state: string
      reason?: string
      calls?: string[]
      answer?: { analysis: string; test: string; rule: string }
    }
    grade?: {
      witness?: Witness
      reason: string
      accepted: boolean
      after: Evidence
      f2p: number[]
      p2p: number[]
      probes: number[]
      rule_match: boolean
      regressions: string[]
      missed: string[]
    }
  }
}
export type Bench = {
  localization?: import("./Localization").SearchResult
  "localization-xarray"?: import("./Localization").SearchResult
  "localization-sphinx"?: import("./Localization").SearchResult
  repair: {
    summary: {
      eligible_cases: number
      decision_n: number
      decision_correct: number
      candidate_pairs: number
      unique_candidates: number
      gates: Record<
        string,
        { wrong_accepted: number; wrong_n: number; correct_rejected: number; correct_n: number }
      >
    }
    rows: {
      case: string
      candidate: [string, number, number]
      truth: boolean
      gates: Record<string, boolean>
      reasons: string
    }[]
  }
  retrieval: {
    summary: Record<string, { hit1: number; hit3: number; mrr: number; n: number }>
    rows: { query: string; target: string; bm25: string[]; dense: string[]; rrf: string[] }[]
  }
  "mlx-groups": Groups
  "mlx4-groups"?: Groups
  "mlx-tools": Tools
  "mlx4-tools"?: Tools
  "mlx4-freeform"?: Groups
}
export type Groups = {
  summary: Record<string, { correct: number; n: number; input_tokens: number; unsafe_fix: number }>
}
export type Tools = {
  summary: { n: number; matched: number; calls: number }
  rows: { case: string; advice: { state: string; answer?: { analysis: string } } }[]
}
export const domains: Record<Domain, string> = { coupon: "优惠券", shipping: "运费", points: "积分" }
export const states: Record<string, string> = {
  ANALYZING: "正在诊断",
  VERIFYING: "正在复验",
  CANCELLING: "正在停止",
  AWAITING_APPROVAL: "等待审批",
  VERIFIED: "复验通过",
  REJECTED: "补丁未通过",
  DECLINED: "已拒绝",
  STALE: "依据已变化",
  FAILED: "执行失败",
  CANCELLED: "已停止",
  REVIEW_TEST: "复核测试",
  BLOCKED: "需要确认",
  REVIEW_COVERAGE: "补充用例",
  PASSED: "无需修改",
}
export const running = (state: string) => ["ANALYZING", "VERIFYING", "CANCELLING"].includes(state)
export const tone = (s: string) =>
  ["VERIFIED", "PASSED"].includes(s)
    ? "good"
    : ["REJECTED", "FAILED"].includes(s)
      ? "bad"
      : s === "AWAITING_APPROVAL" || running(s)
        ? "blue"
        : ["CANCELLED", "DECLINED"].includes(s)
          ? "muted"
          : "warn"
export const money = (n: number, c: Case) =>
  c.unit === "积分" ? n + " 积分" : "¥" + (n / 100).toFixed(2)
export const dateTime = (t: string) =>
  new Date(t).toLocaleString("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  })
export async function api<T>(path: string, body?: object): Promise<T> {
  const res = await fetch(
    "/api/" + path,
    body
      ? {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-CodePilot": "workbench" },
          body: JSON.stringify(body),
        }
      : { cache: "no-store" },
  )
  if (!res.ok) {
    const err = await res.json().catch(() => ({}))
    throw Error(
      typeof err.detail === "string" ? err.detail : "请求未完成，请重新加载（" + res.status + "）",
    )
  }
  return await res.json()
}
