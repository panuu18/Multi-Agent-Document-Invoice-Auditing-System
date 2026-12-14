"""Evaluation benchmark runner against data/sample_invoices/ground_truth.json."""

from __future__ import annotations

import asyncio
import json
import statistics
import tempfile
import time
from pathlib import Path
from typing import Any

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command

from invoice_auditor.config import get_settings
from invoice_auditor.graph.workflow import build_audit_graph
from invoice_auditor.services.database import init_database
from invoice_auditor.services.policy_rag import PolicyVectorStore


async def run_benchmark(use_live_api: bool = False) -> dict[str, Any]:
    settings = get_settings()
    samples_dir = settings.resolve_path(settings.data_dir) / "sample_invoices"
    gt_items = json.loads((samples_dir / "ground_truth.json").read_text(encoding="utf-8"))

    results: list[dict[str, Any]] = []
    latencies_ms: list[float] = []
    exact_field_hits = 0
    total_fields = 0
    clean_total = 0
    clean_false_positives = 0
    risky_total = 0
    risky_detected = 0

    for idx, spec in enumerate(gt_items, 1):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            db_path = tmp_path / "eval_audit.db"
            ckpt_path = tmp_path / "eval_ckpt.db"
            init_database(db_path, seed_if_empty=True)
            store = PolicyVectorStore(
                policy_pdf_path=settings.resolve_path(settings.policy_pdf_path),
                index_dir=tmp_path / "idx",
                api_key=settings.resolved_api_key if use_live_api else "",
                embedding_model=settings.gemini_embedding_model,
                embedding_dim=settings.gemini_embedding_dim,
                use_live_embeddings=use_live_api,
            )
            store.ensure_loaded()

            async with AsyncSqliteSaver.from_conn_string(str(ckpt_path)) as saver:
                graph = build_audit_graph(
                    settings=settings,
                    db_path=db_path,
                    policy_store=store,
                    checkpointer=saver,
                    demo_mode=not use_live_api,
                )
                tid = f"eval-{idx}"
                cfg = {"configurable": {"thread_id": tid}}
                t0 = time.perf_counter()
                out = await graph.ainvoke(
                    {
                        "thread_id": tid,
                        "filename": spec["filename"],
                        "file_path": str(samples_dir / spec["filename"]),
                    },
                    config=cfg,
                )
                snap = await graph.aget_state(cfg)
                if snap.next:
                    out = await graph.ainvoke(
                        Command(
                            resume={
                                "decision": "REJECT",
                                "reviewer": "Eval Harness",
                                "notes": "Automated eval resolution",
                            }
                        ),
                        config=cfg,
                    )
                elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
                latencies_ms.append(elapsed_ms)

                ext = out.get("extracted_invoice") or {}
                checks = [
                    ext.get("vendor_name") == spec["vendor_name"],
                    ext.get("invoice_id") == spec["invoice_id"],
                    (ext.get("po_number") or None) == spec["po_number"],
                    f"{float(ext.get('total', 0)):.2f}" == f"{float(spec['total']):.2f}",
                    len(ext.get("line_items") or []) == len(spec["line_items"]),
                ]
                exact_field_hits += sum(1 for c in checks if c)
                total_fields += len(checks)

                actual_risk = (out.get("risk_assessment") or {}).get("risk_level")
                if spec["expected_risk"] == "LOW":
                    clean_total += 1
                    if actual_risk != "LOW":
                        clean_false_positives += 1
                else:
                    risky_total += 1
                    if actual_risk == "HIGH":
                        risky_detected += 1

                results.append(
                    {
                        "filename": spec["filename"],
                        "expected_risk": spec["expected_risk"],
                        "actual_risk": actual_risk,
                        "triggers": (out.get("risk_assessment") or {}).get("hard_stop_triggers", []),
                        "field_accuracy_pct": round(100 * sum(checks) / len(checks), 1),
                        "latency_ms": elapsed_ms,
                    }
                )

    return {
        "mode": "live_gemini" if use_live_api else "offline_deterministic_demo",
        "documents_evaluated": len(results),
        "extraction_field_accuracy_pct": round(100 * exact_field_hits / max(1, total_fields), 1),
        "clean_false_positive_rate_pct": round(100 * clean_false_positives / max(1, clean_total), 1),
        "high_risk_recall_pct": round(100 * risky_detected / max(1, risky_total), 1),
        "avg_latency_ms": round(statistics.mean(latencies_ms), 2),
        "p95_latency_ms": round(max(latencies_ms), 2),
        "per_document": results,
    }


if __name__ == "__main__":
    s = get_settings()
    report = asyncio.run(run_benchmark(use_live_api=s.is_live_llm_enabled))
    print(json.dumps(report, indent=2))
