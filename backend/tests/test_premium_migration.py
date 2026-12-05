"""保费迁移与年报经费复核测试。

运行：cd backend && .venv/bin/python -m unittest discover tests -v
(使用独立临时数据库，不影响运行数据)
"""
from __future__ import annotations

import os
import tempfile
import unittest

os.environ["WORKBENCH_DB"] = os.path.join(tempfile.mkdtemp(prefix="premium_test_"), "test.sqlite3")

from app.services import premium_migration as pm  # noqa: E402
from app.services.premium_parser import NEEDS_REVIEW, PARSED, parse_amount  # noqa: E402


class ParserTest(unittest.TestCase):
    """混填格式解析：能确定的解析，不能确定的留人工核对。"""

    def assertParsed(self, raw, currency, amount):
        result = parse_amount(raw)
        self.assertEqual(result["status"], PARSED, raw)
        self.assertEqual(result["currency"], currency, raw)
        self.assertEqual(result["amount"], amount, raw)

    def assertReview(self, raw):
        result = parse_amount(raw)
        self.assertEqual(result["status"], NEEDS_REVIEW, raw)
        self.assertIsNone(result["amount"], raw)

    def test_wanyuan(self):
        self.assertParsed("12.5万元", "CNY", 125000)

    def test_yuan(self):
        self.assertParsed("8000元", "CNY", 8000)

    def test_wan_with_prefix(self):
        self.assertParsed("人民币3万元", "CNY", 30000)

    def test_commas_and_symbol(self):
        self.assertParsed("￥3,600元", "CNY", 3600)

    def test_usd(self):
        self.assertParsed("3000美元", "USD", 3000)
        self.assertParsed("USD 2000", "USD", 2000)
        self.assertParsed("2万美元", "USD", 20000)

    def test_chinese_numeral(self):
        self.assertParsed("贰万元整", "CNY", 20000)
        self.assertParsed("拾贰万伍仟元整", "CNY", 125000)

    def test_legacy_number_compatible(self):
        self.assertParsed(5000.0, "CNY", 5000)
        self.assertParsed(0, "CNY", 0)

    def test_approx_text_review(self):
        result = parse_amount("约1.8万元")
        self.assertEqual(result["status"], NEEDS_REVIEW)
        self.assertIsNone(result["amount"])
        self.assertEqual(result["currency"], "CNY")   # 币种可定、金额待核

    def test_unreadable_text_review(self):
        self.assertReview("待保险公司报价")

    def test_bare_wan_review(self):
        self.assertReview("12.5万")

    def test_bare_number_text_review(self):
        self.assertReview("125000")

    def test_dollar_sign_ambiguous(self):
        self.assertReview("$100")

    def test_empty_review(self):
        self.assertReview("")
        self.assertReview(None)


class ScenarioTest(unittest.TestCase):
    """完整场景：旧金额 + 迟到更正 + 待核文字迁移，提交失败回滚，两期年报追溯。"""

    @classmethod
    def setUpClass(cls):
        # 2. 保险人员核正(迁移前到达)
        cls.correction1 = pm.add_correction(1, "8200元")
        # 3. 迁移批次 B1：全部存量保单
        cls.batch1 = pm.run_migration("B1")
        # 4. 编制 2025 年度报表 v1
        cls.r1v1 = pm.prepare_report("2025年度")["report"]["id"]
        # 5. 编制期内补来真实账单
        cls.bill = pm.add_bill(7, "18200元")
        # 6. 模拟提交失败 → 回滚
        pm.submit_report(cls.r1v1, simulate_failure=True)
        pm.rollback_report(cls.r1v1)
        # 7. 补充批次：真实账单落凭据
        pm.run_migration("B1s", [7])
        # 8. 重新编制并发布 2025 年度报表 v2
        cls.r1 = pm.prepare_report("2025年度")["report"]["id"]
        pm.submit_report(cls.r1)
        # 9. 迟到更正(2025 年报归档后到达)
        cls.correction2 = pm.add_correction(5, "12.6万元")
        # 10. 迟到更正落凭据，编制发布 2026 年度报表
        pm.run_migration("B2", [5])
        cls.r2 = pm.prepare_report("2026年度")["report"]["id"]
        pm.submit_report(cls.r2)

    # ── 迁移凭据 ──

    def test_b1_voucher_old_amount(self):
        vouchers = {v["保单id"]: v for v in self.batch1["vouchers"]}
        self.assertEqual(vouchers[5]["采用金额"], 125000)          # 旧金额 12.5万元
        self.assertEqual(vouchers[5]["来源类型"], "原保单")
        self.assertEqual(vouchers[5]["原写法"], "12.5万元")

    def test_b1_voucher_correction_applied(self):
        vouchers = {v["保单id"]: v for v in self.batch1["vouchers"]}
        self.assertEqual(vouchers[1]["采用金额"], 8200)            # 已到核正
        self.assertEqual(vouchers[1]["来源类型"], "款项核正")

    def test_b1_voucher_pending_text(self):
        vouchers = {v["保单id"]: v for v in self.batch1["vouchers"]}
        self.assertEqual(vouchers[7]["status"], "待人工确认")      # 约1.8万元
        self.assertIsNone(vouchers[7]["采用金额"])
        self.assertEqual(vouchers[2]["status"], "待人工确认")      # 待保险公司报价

    def test_b1_voucher_mixed_formats(self):
        vouchers = {v["保单id"]: v for v in self.batch1["vouchers"]}
        self.assertEqual((vouchers[3]["采用金额"], vouchers[3]["币种"]), (30000, "CNY"))   # 3万元
        self.assertEqual((vouchers[4]["采用金额"], vouchers[4]["币种"]), (5000, "CNY"))    # 数值兼容
        self.assertEqual((vouchers[6]["采用金额"], vouchers[6]["币种"]), (3000, "USD"))    # 美元
        self.assertEqual((vouchers[8]["采用金额"], vouchers[8]["币种"]), (20000, "CNY"))   # 贰万元整

    # ── 回滚 ──

    def test_rollback_keeps_real_bill(self):
        bills = pm.list_rows("premium_bill")
        self.assertEqual(len(bills), 1)
        self.assertEqual(bills[0]["金额"], 18200)

    def test_rollback_clears_only_draft_lines(self):
        view = pm.report_view(self.r1v1)
        self.assertEqual(view["report"]["status"], "已回滚")
        self.assertEqual(view["lines"], [])
        self.assertEqual(view["totals"], {})

    def test_rollback_rejects_published(self):
        with self.assertRaises(ValueError):
            pm.rollback_report(self.r1)

    def test_events_logged(self):
        kinds = [row["kind"] for row in pm.list_rows("premium_event")]
        for expected in ("款项核正", "迁移批次", "编制报表", "真实账单",
                         "提交失败", "报表回滚", "审核发布"):
            self.assertIn(expected, kinds)

    # ── 报表合计：已核实 / 待人工确认分开 ──

    def test_report1_totals(self):
        totals = pm.report_view(self.r1)["totals"]
        self.assertEqual(totals["CNY"]["已核实"], 206400)   # 8200+30000+5000+125000+18200+20000
        self.assertEqual(totals["CNY"]["待人工确认"], 0)
        self.assertEqual(totals["(未确定币种)"]["待人工确认"], 1)   # 保单#2 待报价
        self.assertEqual(totals["USD"]["已核实"], 3000)

    def test_report2_totals(self):
        totals = pm.report_view(self.r2)["totals"]
        self.assertEqual(totals["CNY"]["已核实"], 207400)   # 迟到更正 +1000
        self.assertEqual(totals["CNY"]["待人工确认"], 0)
        self.assertEqual(totals["(未确定币种)"]["待人工确认"], 1)
        self.assertEqual(totals["USD"]["已核实"], 3000)

    # ── 迟到更正只影响后期报表，归档报表保持当时采用金额 ──

    def test_late_correction_only_in_report2(self):
        trace1 = {row["保单id"]: row for row in pm.trace_report(self.r1)["items"]}
        trace2 = {row["保单id"]: row for row in pm.trace_report(self.r2)["items"]}
        self.assertEqual(trace1[5]["当时采用金额"], 125000)   # 归档值不变
        self.assertEqual(trace2[5]["当时采用金额"], 126000)   # 迟到更正进入下期
        # 两期都可回查原写法与币种
        self.assertEqual(trace1[5]["原写法"], "12.5万元")
        self.assertEqual(trace2[5]["原写法"], "12.5万元")
        self.assertEqual(trace1[5]["币种"], "CNY")
        self.assertEqual(trace2[5]["凭据来源"], f"款项核正#{self.correction2['id']}")

    def test_original_policy_text_untouched(self):
        from app.store import store
        policy = store.find("insurance_policy", 5)
        self.assertEqual(policy["保费金额"], "12.5万元")      # 核正不改原保单

    # ── 同一币种、同期来源核实 ──

    def test_check_reports_clean(self):
        self.assertEqual(pm.check_report(self.r1), [])
        self.assertEqual(pm.check_report(self.r2), [])

    # ── 发布后按历史来源重新核算 ──

    def test_recalculate_report1_matches(self):
        results = pm.recalculate_report(self.r1)["results"]
        self.assertTrue(all(row["是否一致"] for row in results), results)
        by_ccy = {row["币种"]: row for row in results}
        self.assertEqual(by_ccy["CNY"]["重算值"], 206400)     # 迟到更正被截止时点排除

    def test_recalculate_report2_matches(self):
        results = pm.recalculate_report(self.r2)["results"]
        self.assertTrue(all(row["是否一致"] for row in results), results)
        by_ccy = {row["币种"]: row for row in results}
        self.assertEqual(by_ccy["CNY"]["重算值"], 207400)

    def test_recalculate_rejects_unpublished(self):
        with self.assertRaises(ValueError):
            pm.recalculate_report(self.r1v1)

    # ── 真实账单继续核验 ──

    def test_bill_chain_verifiable(self):
        chain = pm.verify_bill(self.bill["id"])
        self.assertEqual(chain["problems"], [])
        self.assertEqual(chain["report_ids"], [self.r1, self.r2])
        self.assertEqual(chain["vouchers"][0]["采用金额"], 18200)


if __name__ == "__main__":
    unittest.main()
