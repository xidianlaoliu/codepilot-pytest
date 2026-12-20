"""评审是持久业务对象。诊断和复验各持有独立的运行句柄，等待审批不占用线程。"""

from __future__ import annotations

import logging
import secrets
import subprocess
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import BoundedSemaphore, Lock
from time import perf_counter

from execution_budget import BudgetExceeded, ExecutionBudget
from observability import event, span
from report_validation import EvidenceError
from run_control import RunCancelled, RunHandle, RunManager, checkpoint
from workspace import RunWorkspace

from .agent import Transport, diagnose
from .catalog import DATA, Case, Catalog, Condition
from .review import decide, grade, proposals, summarize
from .runner import Evidence, execute
from .store import RUNNING, Conflict, ReviewStore, make_engine


class ReviewService:
    """单进程工作台，适用于 CLI、同源本地 Web 和可重复的离线评测。"""

    def __init__(
        self,
        home: Path,
        *,
        database: str | None = None,
        catalog_root: Path = DATA,
        workers: int = 0,
        transport: Transport | None = None,
        mode: str = "rules",
    ):
        self.home = home.resolve()
        self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.store = ReviewStore(make_engine(self.home, database))
        self.catalog_root = catalog_root
        self._traces: dict[str, list[dict]] = {}
        self._lock = Lock()
        tmp = self.home / "work"
        tmp.mkdir(mode=0o700, exist_ok=True)
        self.manager = RunManager(tmp, self._trace)
        self._pool = (
            ThreadPoolExecutor(max_workers=workers, thread_name_prefix="codepilot")
            if workers
            else None
        )
        self._slots = BoundedSemaphore(max(2, workers * 3))
        self.transport = transport
        self.mode = mode if transport is not None else "rules"

    def close(self) -> None:
        if self._pool:
            self._pool.shutdown(wait=True)
        self.store.engine.dispose()

    def _trace(self, row: dict) -> None:
        # 只保留跟排障有关的白名单元数据，不收录任何提示词、回答、工具参数与路径。
        with self._lock:
            rows = self._traces.setdefault(row["trace_id"], [])
            if len(rows) < 256:
                rows.append({k: v for k, v in row.items() if k not in ("call_id",)})

    def read(self, owner: str, ident: str) -> dict:
        row = self.store.read(owner, ident)
        if row["state"] in RUNNING:
            with self._lock:
                row["data"]["progress"] = list(self._traces.get(row["data"]["run_id"], []))
        return row

    def catalog(self) -> Catalog:
        return Catalog.load(self.catalog_root)

    def _queue(self, row: dict, handle: RunHandle, operation: Callable) -> dict:
        if not self._pool:
            return self._work(row, handle, operation)
        if not self._slots.acquire(blocking=False):
            self.manager.cancel(row["owner"], handle.context.run_id)
            return self.store.transition(row, "FAILED", error="QUEUE_FULL")
        try:
            f = self._pool.submit(self._work, row, handle, operation)
        except RuntimeError:
            self._slots.release()
            self.manager.cancel(row["owner"], handle.context.run_id)
            return self.store.transition(row, "FAILED", error="SHUTDOWN")
        f.add_done_callback(lambda _: self._slots.release())
        return row

    def _work(self, row: dict, handle: RunHandle, operation: Callable) -> dict:
        start = perf_counter()
        budget = ExecutionBudget()
        ctx = handle.context
        phase = row["state"]
        result: dict = {}
        try:
            with self.manager.execute(handle) as work:
                end, result = operation(row, work, budget)
                checkpoint()
        except RunCancelled:
            end, result = "CANCELLED", {"error": "CANCELLED"}
        except BudgetExceeded as exc:
            end, result = "FAILED", {"error": exc.reason}
        except EvidenceError as exc:
            end, result = "BLOCKED" if phase == "ANALYZING" else "FAILED", {"error": exc.code}
        except subprocess.TimeoutExpired:
            end, result = "FAILED", {"error": "PYTEST_TIMEOUT"}
        except Exception as exc:  # noqa: BLE001  worker 必须保存失败终态
            # 错误分类保留，避免原始外部响应和平台路径泄露。
            logging.getLogger(__name__).error("run=%s %s", ctx.run_id, type(exc).__name__)
            end, result = "FAILED", {"error": type(exc).__name__}
        with self._lock:
            trace = self._traces.pop(ctx.run_id, [])
        metrics = {
            "run_id": ctx.run_id,
            "phase": phase,
            "duration_ms": round((perf_counter() - start) * 1000, 2),
            "rounds": budget.rounds,
            "retries": budget.retries,
            "tool_count": budget.tools_used,
            "tokens": budget.tokens_used if budget.usage_reports else None,
            "usage_reported": budget.usage_reports > 0
            and not any(x.get("estimated") for x in trace),
            "trace": trace,
        }
        return self.store.transition(
            row, end, **result, runs=[*row["data"].get("runs", []), metrics]
        )

    def start(
        self, owner: str, case_id: str, *, request_id: str | None = None, session_id: str = "main"
    ) -> dict:
        catalog = self.catalog()
        case = catalog.get(case_id)
        handle = self.manager.register(owner, session_id)
        ctx = handle.context
        try:
            row, created = self.store.create(
                owner,
                request_id or secrets.token_hex(16),
                ctx.run_id,
                case.id,
                {
                    "mode": self.mode,
                    "case": case.public(),
                    "run_id": ctx.run_id,
                    "session_id": session_id,
                    "fingerprint": catalog.fingerprint(case),
                    "runs": [],
                },
            )
        except Exception:
            self.manager.cancel(owner, ctx.run_id)
            raise
        if not created:
            self.manager.cancel(owner, ctx.run_id)
            if row["data"]["session_id"] != session_id:
                raise Conflict("请求所属会话不同")
            return row
        return self._queue(row, handle, self._inspect)

    def _current(self, row: dict) -> tuple[Catalog, Case]:
        catalog = self.catalog()
        case = catalog.get(row["case_id"])
        if catalog.fingerprint(case) != row["data"]["fingerprint"]:
            raise Conflict("源码、测试或生效规则已经变化")
        return catalog, case

    def _inspect(
        self, row: dict, work: RunWorkspace, budget: ExecutionBudget
    ) -> tuple[str, dict]:
        catalog, case = self._current(row)
        baseline = execute(case, case.condition, work, budget)
        with span("policy.resolve"):
            rules = catalog.resolve(case)
            report = summarize(case, rules, baseline)
            event("policy.decision", action=report["verdict"], reason=report["reason"])
        if report["verdict"] != "FIX_CODE":
            return report["verdict"], {
                "report": report,
                "options": [],
                "model": {"state": "SKIPPED"},
            }
        model = {"state": "RULE_ONLY"}
        if self.transport is not None:
            model = diagnose(case, rules[0], baseline, self.transport, budget)
        choices = proposals(
            row["id"], case, rules[0], row["data"]["fingerprint"], report["baseline"]
        )
        return "AWAITING_APPROVAL", {"report": report, "model": model, "options": choices}

    def compare_versions(self, owner: str, ident: str) -> list[dict]:
        """固定同一份已测源码和用例，只改变业务日。只读对照，不创建另一张审批凭证。"""
        row = self.store.read(owner, ident)
        if "report" not in row["data"]:
            raise Conflict("尚无可对照的初测证据")
        catalog, case = self._current(row)
        baseline = row["data"]["report"]["baseline"]
        evidence = Evidence(**{**baseline, "rows": tuple(baseline["rows"])})
        options = []
        for rule in catalog.rules:
            if rule.id != case.rule_id or rule.domain != case.domain:
                continue
            sample_day = (
                case.as_of if rule.from_date <= case.as_of < rule.until else rule.from_date
            )
            another = case.model_copy(update={"as_of": sample_day})
            active = catalog.resolve(another)
            finding = decide(another, active, evidence)
            options.append(
                {
                    "rule": rule.ref,
                    "text": rule.description,
                    "as_of": str(sample_day),
                    "verdict": finding.verdict,
                    "reason": finding.reason,
                    "value": rule.expected(case.checks[1 if len(case.checks) > 1 else 0][0]),
                    "input": case.checks[1 if len(case.checks) > 1 else 0][0],
                    "selected": sample_day == case.as_of,
                    "conflict": len(active) > 1,
                }
            )
        return options

    def _confirmed(self, row: dict, option: str) -> tuple[Case, Condition]:
        catalog, case = self._current(row)
        info = row["data"]
        baseline = info["report"]["baseline"]
        rules = catalog.resolve(case)
        if len(rules) != 1:
            raise Conflict("规则版本不唯一")
        fresh = proposals(row["id"], case, rules[0], catalog.fingerprint(case), baseline)
        if fresh != info["options"] or info["report"]["source"] != case.source:
            raise Conflict("候选差异与审批材料不一致")
        for entry in fresh:
            if entry["id"] == option:
                return case, tuple(entry["condition"])  # type: ignore[return-value]
        raise Conflict("未找到已展示的差异")

    def decide(self, owner: str, ident: str, revision: int, option: str, approve: bool) -> dict:
        row = self.store.read(owner, ident)
        info = row["data"]
        selection = {"revision": revision, "option": option, "approve": approve}
        if info.get("selection") == selection:
            return row
        if row["state"] != "AWAITING_APPROVAL" or revision != row["revision"]:
            raise Conflict("该版本已被处理或不再等待审批")
        if option not in {p["id"] for p in info["options"]}:
            raise Conflict("差异编号不匹配")
        if not approve:
            return self.store.transition(row, "DECLINED", selection=selection)
        try:
            self._confirmed(row, option)
        except (Conflict, KeyError, ValueError, OSError):
            return self.store.transition(row, "STALE", error="INPUT_CHANGED", selection=selection)
        handle = self.manager.register(owner, info["session_id"])
        try:
            next_row = self.store.transition(
                row, "VERIFYING", selection=selection, run_id=handle.context.run_id
            )
        except Conflict:
            self.manager.cancel(owner, handle.context.run_id)
            current = self.store.read(owner, ident)
            if current["data"].get("selection") == selection:
                return current
            raise
        except Exception:
            self.manager.cancel(owner, handle.context.run_id)
            raise
        return self._queue(next_row, handle, self._verify)

    def _verify(self, row: dict, work: RunWorkspace, budget: ExecutionBudget) -> tuple[str, dict]:
        # 绝不执行数据库传回的任意字符串。按固定规则重建候选，校验后只写任务副本。
        selected = row["data"]["selection"]["option"]
        try:
            case, condition = self._confirmed(row, selected)
            checkpoint()
            result = execute(case, condition, work, budget, extended=True)
            catalog, _ = self._current(row)
            rule = catalog.resolve(case)[0]
        except (Conflict, KeyError):
            return "STALE", {"error": "INPUT_CHANGED"}
        with span("patch.grade"):
            score = grade(row["data"]["report"]["baseline"], result, condition, rule)
            event("verification.result", passed=score["accepted"], reason=score["reason"])
        return ("VERIFIED" if score["accepted"] else "REJECTED"), {"grade": score}

    def cancel(self, owner: str, ident: str) -> dict:
        row = self.store.read(owner, ident)
        if row["state"] == "AWAITING_APPROVAL":
            return self.store.transition(row, "CANCELLED", error="CANCELLED")
        if row["state"] in RUNNING:
            try:
                state = self.manager.cancel(owner, row["data"]["run_id"])
            except KeyError:
                raise Conflict("该任务不属于当前进程，请刷新状态") from None
            row = self.read(owner, ident)
            if row["state"] in RUNNING:
                row["data"]["control"] = state
        return row
