"""保费迁移与年报经费复核接口。

固定前缀 /api/premium，必须在动态路由 /api/{module} 之前注册。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app.services import premium_migration as pm
from app.services.premium_parser import parse_amount

router = APIRouter(prefix="/api/premium", tags=["保费迁移"])


class CorrectionPayload(BaseModel):
    policy_id: int
    text: str = Field(min_length=1)


class BillPayload(BaseModel):
    policy_id: int
    text: str = Field(min_length=1)


class MigrationPayload(BaseModel):
    name: str = Field(min_length=1)
    policy_ids: list[int] | None = None


class ReportPayload(BaseModel):
    period: str = Field(min_length=1)


class SubmitPayload(BaseModel):
    simulate_failure: bool = False


def _guard(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc.args[0])) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/parse")
def parse_text(text: str = Query(...)) -> dict[str, Any]:
    """试解析混填金额：不足以确定币种或金额时返回待人工确认。"""
    return parse_amount(text)


@router.post("/corrections")
def create_correction(payload: CorrectionPayload) -> dict[str, Any]:
    """保险人员核正款项(迟到更正同样走此入口，按到达时点生效)。"""
    return _guard(pm.add_correction, payload.policy_id, payload.text)


@router.post("/bills")
def create_bill(payload: BillPayload) -> dict[str, Any]:
    """补录真实账单：只增不删，报表回滚不影响。"""
    return _guard(pm.add_bill, payload.policy_id, payload.text)


@router.get("/bills")
def list_bills() -> dict[str, Any]:
    return {"items": pm.list_rows("premium_bill")}


@router.get("/bills/{bill_id}/verify")
def verify_bill(bill_id: int) -> dict[str, Any]:
    """补来的真实账单继续核验：账单 → 凭据 → 报表明细。"""
    return _guard(pm.verify_bill, bill_id)


@router.post("/migrations")
def create_migration(payload: MigrationPayload) -> dict[str, Any]:
    """执行迁移批次：旧金额、已到达核正、真实账单、待核文字统一落凭据。"""
    return _guard(pm.run_migration, payload.name, payload.policy_ids)


@router.get("/vouchers")
def list_vouchers() -> dict[str, Any]:
    """迁移凭据列表：年报经费复核的凭据来源。"""
    return {"items": pm.list_rows("premium_voucher")}


@router.post("/reports")
def create_report(payload: ReportPayload) -> dict[str, Any]:
    """编制保费经费报表：消费迁移凭据，已核实/待人工确认分开列入。"""
    return _guard(pm.prepare_report, payload.period)


@router.get("/reports")
def list_reports() -> dict[str, Any]:
    return {"items": pm.list_rows("premium_report")}


@router.get("/reports/{report_id}")
def get_report(report_id: int) -> dict[str, Any]:
    """报表详情：合计按币种分列，已核实经费与待人工确认金额分开。"""
    return _guard(pm.report_view, report_id)


@router.get("/reports/{report_id}/trace")
def trace_report(report_id: int) -> dict[str, Any]:
    """逐项追溯：明细 → 凭据 → 原保单(原写法、币种、当时采用金额)。"""
    return _guard(pm.trace_report, report_id)


@router.get("/reports/{report_id}/check")
def check_report(report_id: int) -> dict[str, Any]:
    """核实同一报表的合计、采用明细、迁移凭据：同一币种、同期来源。"""
    problems = _guard(pm.check_report, report_id)
    return {"ok": not problems, "problems": problems}


@router.post("/reports/{report_id}/submit")
def submit_report(report_id: int, payload: SubmitPayload) -> dict[str, Any]:
    """提交报表；simulate_failure=true 模拟编制期内提交失败。"""
    return _guard(pm.submit_report, report_id, payload.simulate_failure)


@router.post("/reports/{report_id}/rollback")
def rollback_report(report_id: int) -> dict[str, Any]:
    """回滚未发布报表：只清本次明细，不动之后补进的真实账单。"""
    return _guard(pm.rollback_report, report_id)


@router.post("/reports/{report_id}/recalculate")
def recalculate_report(report_id: int) -> dict[str, Any]:
    """审核发布后按历史来源重新核算，结果追加到核算记录。"""
    return _guard(pm.recalculate_report, report_id)


@router.get("/events")
def list_events() -> dict[str, Any]:
    """迁移事件日志：核正、账单、批次、编制、回滚、重算的全时序。"""
    return {"items": pm.list_rows("premium_event")}
