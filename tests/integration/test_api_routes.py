"""Integration tests for FastAPI /api/v1 endpoints, JWT AuthN, RBAC, SoD, SSE, and previews."""

from __future__ import annotations

import json

import httpx

from invoice_auditor.config import Settings
from invoice_auditor.domain.models import Role
from invoice_auditor.interfaces.api.main import create_app
from tests.conftest import SAMPLE_DIR, auth_headers_for


async def test_fastapi_auth_rbac_sod_sse_and_hitl_flow(isolated_settings: Settings) -> None:
    app = create_app(settings_override=isolated_settings, demo_mode=True)

    clerk_headers = auth_headers_for(isolated_settings, Role.AP_CLERK, "clerk@acme.local")
    reviewer_headers = auth_headers_for(isolated_settings, Role.FINANCE_REVIEWER, "rev@acme.local")
    vp_headers = auth_headers_for(isolated_settings, Role.VP_FINANCE, "vp@acme.local")
    other_tenant_headers = auth_headers_for(
        isolated_settings, Role.VP_FINANCE, "other@other.local", tenant_id="tenant-2"
    )

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 0. Health & Auth enforcement
            assert (await client.get("/health/live")).status_code == 200
            assert (await client.get("/api/v1/audits")).status_code == 401

            tok_resp = await client.post(
                "/api/v1/auth/dev-token",
                json={"email": "clerk2@acme.local", "role": "AP_CLERK"},
            )
            assert tok_resp.status_code == 200 and "access_token" in tok_resp.json()

            # 1. Clean invoice uploaded by AP_CLERK -> AUTO_APPROVED
            clean_bytes = (SAMPLE_DIR / "inv_01_clean.pdf").read_bytes()
            res_clean = await client.post(
                "/api/v1/audits",
                headers=clerk_headers,
                files={"file": ("inv_01_clean.pdf", clean_bytes, "application/pdf")},
            )
            assert res_clean.status_code == 200
            assert res_clean.json()["final_decision"] == "AUTO_APPROVED"

            # 2. High-risk math error uploaded by AP_CLERK via SSE stream -> paused at interrupt()
            err_bytes = (SAMPLE_DIR / "inv_02_math_error.pdf").read_bytes()
            events: list[dict] = []
            async with client.stream(
                "POST",
                "/api/v1/audits/stream",
                headers=clerk_headers,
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

            # 3. Preview PNG & cross-tenant isolation
            page_resp = await client.get(
                f"/api/v1/audits/{thread_id}/pages/1", headers=reviewer_headers
            )
            assert page_resp.status_code == 200
            assert page_resp.content.startswith(b"\x89PNG")

            assert (
                await client.get(f"/api/v1/audits/{thread_id}", headers=other_tenant_headers)
            ).status_code == 403

            # 4. RBAC: AP_CLERK cannot approve; FINANCE_REVIEWER (different user!) can approve <$10k
            clerk_resume = await client.post(
                f"/api/v1/audits/{thread_id}/resume",
                headers=clerk_headers,
                json={"decision": "APPROVE", "notes": "Self-approve attempt"},
            )
            assert clerk_resume.status_code == 403

            resume_resp = await client.post(
                f"/api/v1/audits/{thread_id}/resume",
                headers=reviewer_headers,
                json={"decision": "APPROVE", "notes": "Verified via API"},
            )
            assert resume_resp.status_code == 200
            assert resume_resp.json()["final_decision"] == "HUMAN_APPROVED"

            # 5. Double-resume guard -> 409 Conflict
            dup_resume = await client.post(
                f"/api/v1/audits/{thread_id}/resume",
                headers=vp_headers,
                json={"decision": "REJECT", "notes": "Late click"},
            )
            assert dup_resume.status_code == 409

            # 6. Separation of Duties: reviewer uploads policy violation and tries to self-approve -> 403
            pol_bytes = (SAMPLE_DIR / "inv_03_policy_violation.pdf").read_bytes()
            pol_res = await client.post(
                "/api/v1/audits",
                headers=vp_headers,
                files={"file": ("inv_03_policy_violation.pdf", pol_bytes, "application/pdf")},
            )
            pol_tid = pol_res.json()["thread_id"]
            self_approve = await client.post(
                f"/api/v1/audits/{pol_tid}/resume",
                headers=vp_headers,
                json={"decision": "APPROVE", "notes": "Self-approve"},
            )
            assert self_approve.status_code == 403

            # 7. Spoofed PDF magic bytes & invalid extension rejected with 400 RFC7807 problem+json
            spoofed_pdf = await client.post(
                "/api/v1/audits",
                headers=clerk_headers,
                files={"file": ("evil.pdf", b"MZ_NOT_A_PDF", "application/pdf")},
            )
            assert spoofed_pdf.status_code == 400
            assert "problem+json" in spoofed_pdf.headers.get("content-type", "")

            bad_ext = await client.post(
                "/api/v1/audits",
                headers=clerk_headers,
                files={"file": ("malware.exe", b"MZ", "application/octet-stream")},
            )
            assert bad_ext.status_code == 400

            # 8. PO ledger returns tenant POs
            pos_resp = await client.get("/api/v1/pos", headers=clerk_headers)
            assert pos_resp.status_code == 200
            assert len(pos_resp.json()["purchase_orders"]) >= 5
