"""只测追踪生命周期，无需模型、凭据或网络。"""

import asyncio
import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

from observability import event, jsonl_sink, run, span, submit_with_context
from observability.__main__ import render


class Tracing(unittest.IsolatedAsyncioTestCase):
    async def test_interleaved_runs_and_thread_context(self):
        rows = []

        @span("worker")
        def work(i):
            event("checked", round=i)

        async def task(i, pool):
            with run(rows.append) as trace_id:
                with span("parent"):
                    await asyncio.sleep(0)
                    await asyncio.to_thread(work, i)
                    await asyncio.wrap_future(submit_with_context(pool, work, i))
                event("back")
                return trace_id

        with ThreadPoolExecutor(max_workers=1) as pool:
            ids = await asyncio.gather(*(task(i, pool) for i in range(8)))
            before = len(rows)
            pool.submit(work, 999).result()
            self.assertEqual(len(rows), before)
        self.assertEqual(len(set(ids)), 8)
        for i, trace_id in enumerate(ids):
            group = [r for r in rows if r["trace_id"] == trace_id]
            starts = [r for r in group if r["kind"] == "start"]
            ends = [r for r in group if r["kind"] == "end"]
            self.assertEqual(len(starts), 4)
            self.assertCountEqual(
                [r["span_id"] for r in starts], [r["span_id"] for r in ends]
            )
            self.assertEqual(
                [r["parent_id"] for r in starts[2:]], [starts[1]["span_id"]] * 2
            )
            self.assertEqual([r["round"] for r in group if "round" in r], [i, i])
            self.assertEqual(group[-2]["span_id"], group[0]["span_id"])

    async def test_cancel_closes_child_and_root(self):
        rows = []
        ready = asyncio.Event()

        async def worker():
            with run(rows.append):
                with span("wait"):
                    ready.set()
                    await asyncio.sleep(60)

        job = asyncio.create_task(worker())
        await ready.wait()
        job.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await job
        self.assertEqual(
            [r["status"] for r in rows if r["kind"] == "end"], ["cancelled"] * 2
        )

    def test_jsonl_and_privacy(self):
        with TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                with run(jsonl_sink(Path(directory))):
                    event(
                        "safe",
                        prompt="DO_NOT_EXPORT",
                        key="DO_NOT_EXPORT",
                        passed=False,
                    )
                    raise ValueError("DO_NOT_EXPORT")
            (file,) = Path(directory).glob("*.jsonl")
            raw = file.read_text(encoding="utf-8")
            self.assertNotIn("DO_NOT_EXPORT", raw)
            start, info, end = map(json.loads, raw.splitlines())
            self.assertIsNone(start["parent_id"])
            self.assertFalse(info["passed"])
            self.assertEqual(end["error_type"], "ValueError")
            self.assertGreaterEqual(end["duration_ns"], 0)

    def test_render_round_failure_and_unfinished_root(self):
        with TemporaryDirectory() as directory:
            with run(jsonl_sink(Path(directory))) as trace_id:
                path = Path(directory) / (trace_id + ".jsonl")
                with self.assertRaises(TimeoutError):
                    with span("model.call", round=2):
                        raise TimeoutError()
                tree = render(path)
                self.assertIn("experiment.run  未收尾", tree)
                self.assertIn("  model.call round=2  error", tree)
                self.assertIn("TimeoutError", tree)
            self.assertNotIn("未收尾", render(path))

    def test_export_failure_does_not_change_result(self):
        def unavailable(row):
            raise OSError("disk")

        with (
            self.assertLogs("observability.tracing", level="WARNING"),
            run(unavailable),
        ):
            with span("read"):
                event("done")
