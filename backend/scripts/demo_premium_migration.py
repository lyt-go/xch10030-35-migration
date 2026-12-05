#!/usr/bin/env python3
"""保费迁移与年报经费复核：完整场景演示。

时间线：
 1. 存量保单混填格式(元/万元/中文数字/美元/待核文字)解析
 2. 保险人员核正款项(迁移前到达)
 3. 迁移批次 B1：旧金额 + 已到核正 + 待核文字 → 迁移凭据
 4. 编制 2025 年度保费经费报表 v1(消费凭据，已核实/待确认分列)
 5. 编制期内补来真实账单
 6. 模拟提交失败 → 回滚(真实账单必须保留)
 7. 补充批次 B1s：真实账单落成凭据
 8. 重新编制并审核发布 2025 年度报表 v2(归档)
 9. 迟到更正到达(12.5万元 → 12.6万元)
10. 迁移批次 B2 落凭据，编制发布 2026 年度报表
11. 发布后按历史来源重新核算两期报表
12. 两期年报逐项追溯到原保单，真实账单继续核验

运行：cd backend && .venv/bin/python scripts/demo_premium_migration.py
(使用独立的临时数据库，不影响运行数据)
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ["WORKBENCH_DB"] = os.path.join(tempfile.mkdtemp(prefix="premium_demo_"), "demo.sqlite3")

from app.services import premium_migration as pm  # noqa: E402
from app.services.premium_parser import parse_amount  # noqa: E402
from app.store import store  # noqa: E402

OUT = print


def show_totals(report_id: int) -> None:
    view = pm.report_view(report_id)
    report = view["report"]
    parts = [f"{ccy}: 已核实 {t['已核实']}, 待人工确认 {t['待人工确认']} 笔"
             for ccy, t in sorted(view["totals"].items())]
    OUT(f"   报表#{report_id} {report['报告期间']} v{report['版本']} [{report['status']}] "
        + ("; ".join(parts) if parts else "(无明细)"))


def show_trace(report_id: int) -> None:
    trace = pm.trace_report(report_id)
    report = trace["report"]
    OUT(f"   报表#{report_id} {report['报告期间']} v{report['版本']} [{report['status']}]")
    for item in trace["items"]:
        OUT(f"     保单#{item['保单id']} {item['关联文物']}: 原写法「{item['原写法']}」 "
            f"币种 {item['币种']} 当时采用 {item['当时采用金额']} [{item['status']}] "
            f"凭据#{item['凭据id']}({item['凭据来源']}) 快照「{item['凭据快照']}」")


def main() -> None:
    OUT("── 1. 存量保单混填格式解析(兼容原保单) ──")
    for policy in store.rows("insurance_policy"):
        parsed = parse_amount(policy["保费金额"])
        OUT(f"   保单#{policy['id']} 原写法「{policy['保费金额']}」 → {parsed['status']} "
            f"{parsed['currency'] or ''} {parsed['amount'] if parsed['amount'] is not None else ''} "
            f"{parsed['note']}".rstrip())

    OUT("── 2. 保险人员核正(迁移前到达): 保单#1 8000元 → 8200元 ──")
    pm.add_correction(1, "8200元")

    OUT("── 3. 迁移批次 B1: 旧金额 + 已到核正 + 待核文字 ──")
    result = pm.run_migration("B1")
    for voucher in result["vouchers"]:
        OUT(f"   凭据#{voucher['id']} 保单#{voucher['保单id']} 来源 {voucher['来源类型']} "
            f"快照「{voucher['原写法']}」 → {voucher['status']} "
            f"{voucher['币种'] or ''} {voucher['采用金额'] if voucher['采用金额'] is not None else ''}".rstrip())

    OUT("── 4. 编制 2025 年度报表 v1(消费迁移凭据) ──")
    r1v1 = pm.prepare_report("2025年度")["report"]["id"]
    show_totals(r1v1)

    OUT("── 5. 编制期内补来真实账单: 保单#7 「18200元」 ──")
    bill = pm.add_bill(7, "18200元")

    OUT("── 6. 模拟提交失败 → 回滚(真实账单必须保留) ──")
    pm.submit_report(r1v1, simulate_failure=True)
    pm.rollback_report(r1v1)
    kept = len(pm.list_rows("premium_bill"))
    OUT(f"   回滚完成，真实账单仍有 {kept} 条(账单#{bill['id']} 保留)")

    OUT("── 7. 补充迁移批次 B1s: 真实账单落成凭据 ──")
    pm.run_migration("B1s", [7])

    OUT("── 8. 重新编制并审核发布 2025 年度报表 v2(归档) ──")
    r1 = pm.prepare_report("2025年度")["report"]["id"]
    pm.submit_report(r1)
    show_totals(r1)

    OUT("── 9. 迟到更正: 保单#5 「12.5万元」→「12.6万元」(2025 年报归档后到达) ──")
    pm.add_correction(5, "12.6万元")

    OUT("── 10. 迁移批次 B2 落凭据，编制发布 2026 年度报表 ──")
    pm.run_migration("B2", [5])
    r2 = pm.prepare_report("2026年度")["report"]["id"]
    pm.submit_report(r2)
    show_totals(r2)

    OUT("── 11. 发布后按历史来源重新核算 ──")
    for report_id in (r1, r2):
        for row in pm.recalculate_report(report_id)["results"]:
            mark = "✓" if row["是否一致"] else "✗"
            OUT(f"   报表#{report_id} {row['币种']}: 重算 {row['重算值']} vs 报表 {row['报表值']} {mark}")

    OUT("── 12. 两期年报逐项追溯到原保单 ──")
    show_trace(r1)
    show_trace(r2)

    OUT("── 13. 补来的真实账单继续核验 ──")
    chain = pm.verify_bill(bill["id"])
    OUT(f"   账单#{bill['id']} 「{chain['bill']['写法']}」 → 凭据 "
        f"{[v['id'] for v in chain['vouchers']]} → 报表 {chain['report_ids']} "
        f"问题: {chain['problems'] or '无'}")

    OUT("── 14. 同一币种、同期来源一致性核实 ──")
    for report_id in (r1, r2):
        problems = pm.check_report(report_id)
        OUT(f"   报表#{report_id}: {'无问题 ✓' if not problems else problems}")

    # 关键不变式断言
    assert len(pm.list_rows("premium_bill")) == 1, "回滚不得抹掉真实账单"
    assert not pm.check_report(r1) and not pm.check_report(r2)
    assert all(row["是否一致"] for row in pm.recalculate_report(r1)["results"])
    assert all(row["是否一致"] for row in pm.recalculate_report(r2)["results"])
    assert not chain["problems"]
    OUT("\n全部校验通过 ✓")


if __name__ == "__main__":
    main()
