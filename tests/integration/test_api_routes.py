"""Integration tests for FastAPI endpoints, SSE streaming, PNG previews, and double-resume guards."""

from __future__ import annotations

import json

import httpx

from invoice_auditor.api.main import create_app
from invoice_auditor.config import Settings
from tests.conftest import SAMPLE_DIR


async def test_fastapi_clean_and_hitl_resume_flow(isolated_settings: Settings) -> None:
    app = create_app(settings_override=isolated_settings, demo_mode=True)

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            health = await client.get("/health")
            assert health.status_code == 200
            assert health.json()["status"] == "ok"

            # 1. Clean invoice -> AUTO_APPROVED
            clean_bytes = (SAMPLE_DIR / "inv_01_clean.pdf").read_bytes()
            res_clean = await client.post(
                "/audit",
                files={"file": ("inv_01_clean.pdf", clean_bytes, "application/pdf")},
            )
            assert res_clean.status_code == 200
            body_clean = res_clean.json()
            assert body_clean["status"] == "completed"
            assert body_clean["final_decision"] == "AUTO_APPROVED"

            # 2. High-risk math error via SSE stream -> paused at interrupt()
            err_bytes = (SAMPLE_DIR / "inv_02_math_error.pdf").read_bytes()
            events: list[dict] = []
            async with client.stream(
                "POST",
                "/audit/stream",
                files={"file": ("inv_02_math_error.pdf", err_bytes, "application/pdf")},
            ) as stream_resp:
                assert stream_resp.status_code == 200
                async for line in stream_resp.aiter_lines():
                    if line.startswith("data:"):
                        events.append(json.loads(line[5:].strip()))

            assert events[0]["event"] == "started"
            assert any(e["event"] == "node_update" for e in events)
            paused_event = events[-1]
            assert paused_event["event"] == "paused"
            thread_id = paused_event["thread_id"]

            # 3. Preview PNG endpoint renders page 1
            page_resp = await client.get(f"/audits/{thread_id}/pages/1")
            assert page_resp.status_code == 200
            assert page_resp.content.startswith(b"\x89PNG")

            # 4. State hydration & pending history filter
            detail_resp = await client.get(f"/audits/{thread_id}")
            assert detail_resp.status_code == 200
            assert detail_resp.json()["status"] == "paused"

            pending_hist = await client.get("/history", params={"status": "PENDING_REVIEW"})
            assert pending_hist.status_code == 200
            assert any(r["thread_id"] == thread_id for r in pending_hist.json()["runs"])

            # 5. Resume via /resume/{thread_id}
            resume_resp = await client.post(
                f"/resume/{thread_id}",
                json={"decision": "APPROVE", "reviewer": "CFO", "notes": "Approved via test"},
            )
            assert resume_resp.status_code == 200
            assert resume_resp.json()["final_decision"] == "HUMAN_APPROVED"

            # 6. Double-resume guard returns 409 Conflict
            dup_resume = await client.post(
                f"/resume/{thread_id}",
                json={"decision": "REJECT", "reviewer": "CFO", "notes": "Late click"},
            )
            assert dup_resume.status_code == 409

            # 7. Invalid upload extension rejected with 400
            bad_ext = await client.post(
                "/audit",
                files={"file": ("malware.exe", b"MZ", "application/octet-stream")},
            )
            assert bad_ext.status_code == 400

            # 8. PO ledger returns seeded POs with cumulative spend
            pos_resp = await client.get("/pos")
            assert pos_resp.status_code == 200
            assert len(pos_resp.json()["purchase_orders"]) >= 5
