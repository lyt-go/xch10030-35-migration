"""保费迁移与年报经费复核领域服务。

把存量保单的混填保费(元/万元/中文数字/外币)迁移成统一凭据，供年报经费复核消费：
- 迁移凭据(premium_voucher)是不可改的快照：原写法、币种、当时采用的金额；
- 真实账单(premium_bill)只增不删，报表回滚绝不清账单；
- 已发布报表不可改，发布后按历史来源重新核算，只追加核算记录(premium_recalc)；
- 同一张报表的合计、采用明细、迁移凭据按同一币种、同期来源核实；
- 格式不足以确定币种或金额的款项保持「待人工确认」，留给人员核对。

时序用 premium_event 的自增 id 作为全局时点(seq)，迟到更正视作
晚于报表截止时点到达的核正记录，重算时按截止 seq 自然排除。
"""
from __future__ import annotations

from typing import Any

from app.services.premium_parser import PARSED, parse_amount
from app.store import store

# 领域数据表(store 模块键)，同一写事务内联动更新
TABLES = [
    "premium_event", "premium_correction", "premium_bill", "premium_batch",
    "premium_voucher", "premium_report", "premium_report_line", "premium_recalc",
]

# 报表状态流转：编制中 → (提交) → 已发布；编制中/提交失败 → 已回滚
REPORT_DRAFT = "编制中"
REPORT_SUBMIT_FAILED = "提交失败"
REPORT_ROLLED_BACK = "已回滚"
REPORT_PUBLISHED = "已发布"

# 凭据 / 明细状态
VERIFIED = "已核实"
PENDING = "待人工确认"
UNKNOWN_CCY = "(未确定币种)"

# 款项来源
SOURCE_POLICY = "原保单"
SOURCE_CORRECTION = "款项核正"
SOURCE_BILL = "真实账单"


def _next_id(rows: list[dict]) -> int:
    return max((int(row.get("id", 0)) for row in rows), default=0) + 1


def _log(state: dict, kind: str, detail: str = "") -> int:
    seq = _next_id(state["premium_event"])
    state["premium_event"].append({"id": seq, "kind": kind, "detail": detail})
    return seq


def _find(rows: list[dict], row_id: int) -> dict | None:
    return next((row for row in rows if row.get("id") == row_id), None)


def _policy(policy_id: int) -> dict | None:
    return store.find("insurance_policy", int(policy_id))


def _snapshot() -> dict[str, list[dict]]:
    return {name: store.rows(name) for name in TABLES}


def _effective_source(state: dict, policy_id: int, cutoff_seq: int) -> dict:
    """某截止时点上款项的有效来源：保单原写法 < 核正 < 真实账单(同时点账单优先)。"""
    policy = _policy(policy_id)
    if policy is None:
        raise KeyError(f"保单 {policy_id} 不存在")
    parsed = parse_amount(policy.get("保费金额"))
    best = {
        "来源类型": SOURCE_POLICY, "来源id": int(policy_id),
        "写法": policy.get("保费金额"), "币种": parsed["currency"],
        "金额": parsed["amount"], "解析状态": parsed["status"], "seq": 0,
    }
    for table, kind in (("premium_correction", SOURCE_CORRECTION),
                        ("premium_bill", SOURCE_BILL)):
        for row in state[table]:
            if (row["保单id"] == int(policy_id)
                    and row["seq"] <= cutoff_seq
                    and row["seq"] >= best["seq"]):
                best = {
                    "来源类型": kind, "来源id": row["id"],
                    "写法": row["写法"], "币种": row["币种"],
                    "金额": row["金额"], "解析状态": row["解析状态"], "seq": row["seq"],
                }
    return best


# ── 来源数据：款项核正 / 真实账单 ─────────────────────────────────


def add_correction(policy_id: int, text: str) -> dict:
    """保险人员核正款项：只追加核正记录，不改原保单写法。"""
    with store.edit_many(TABLES) as state:
        if _policy(policy_id) is None:
            raise KeyError(f"保单 {policy_id} 不存在")
        parsed = parse_amount(text)
        seq = _log(state, "款项核正", f"保单#{policy_id} 「{text}」")
        row = {"id": _next_id(state["premium_correction"]), "保单id": int(policy_id),
               "写法": text, "币种": parsed["currency"], "金额": parsed["amount"],
               "解析状态": parsed["status"], "说明": parsed["note"], "seq": seq}
        state["premium_correction"].append(row)
        return row


def add_bill(policy_id: int, text: str) -> dict:
    """补进的真实账单：只增不删，报表回滚不得抹掉。"""
    with store.edit_many(TABLES) as state:
        if _policy(policy_id) is None:
            raise KeyError(f"保单 {policy_id} 不存在")
        parsed = parse_amount(text)
        seq = _log(state, "真实账单", f"保单#{policy_id} 「{text}」")
        row = {"id": _next_id(state["premium_bill"]), "保单id": int(policy_id),
               "写法": text, "币种": parsed["currency"], "金额": parsed["amount"],
               "解析状态": parsed["status"], "说明": parsed["note"], "seq": seq}
        state["premium_bill"].append(row)
        return row


# ── 迁移批次与凭据 ────────────────────────────────────────────────


def run_migration(name: str, policy_ids: list[int] | None = None) -> dict:
    """执行迁移批次：按当前有效来源(旧金额/已到达核正/真实账单/待核文字)落凭据。"""
    with store.edit_many(TABLES) as state:
        seq = _log(state, "迁移批次", name)
        batch = {"id": _next_id(state["premium_batch"]), "名称": name,
                 "status": "已确认", "seq": seq}
        state["premium_batch"].append(batch)
        if policy_ids is None:
            policy_ids = [row["id"] for row in store.rows("insurance_policy")]
        vouchers = []
        for policy_id in policy_ids:
            src = _effective_source(state, int(policy_id), seq)
            status = VERIFIED if (src["解析状态"] == PARSED and src["金额"] is not None) else PENDING
            voucher = {"id": _next_id(state["premium_voucher"]), "批次id": batch["id"],
                       "保单id": int(policy_id), "来源类型": src["来源类型"], "来源id": src["来源id"],
                       "原写法": src["写法"], "币种": src["币种"], "采用金额": src["金额"],
                       "status": status, "seq": seq}
            state["premium_voucher"].append(voucher)
            vouchers.append(voucher)
        return {"batch": batch, "vouchers": vouchers}


def _latest_vouchers(state: dict, cutoff_seq: int) -> list[dict]:
    latest: dict[int, dict] = {}
    for voucher in state["premium_voucher"]:
        if voucher["seq"] <= cutoff_seq:
            current = latest.get(voucher["保单id"])
            if current is None or voucher["id"] > current["id"]:
                latest[voucher["保单id"]] = voucher
    return [latest[key] for key in sorted(latest)]


# ── 保费经费报表(年报经费复核) ────────────────────────────────────


def prepare_report(period: str) -> dict:
    """编制报表：消费最新迁移凭据，已核实经费与待人工确认金额分开列入。"""
    with store.edit_many(TABLES) as state:
        seq = _log(state, "编制报表", period)
        version = sum(1 for row in state["premium_report"] if row["报告期间"] == period) + 1
        report = {"id": _next_id(state["premium_report"]), "报告期间": period, "版本": version,
                  "status": REPORT_DRAFT, "截止seq": seq, "seq": seq, "发布seq": None}
        state["premium_report"].append(report)
        lines = []
        for voucher in _latest_vouchers(state, seq):
            line = {"id": _next_id(state["premium_report_line"]), "报表id": report["id"],
                    "保单id": voucher["保单id"], "凭据id": voucher["id"],
                    "币种": voucher["币种"], "金额": voucher["采用金额"],
                    "status": voucher["status"], "seq": seq}
            state["premium_report_line"].append(line)
            lines.append(line)
        return {"report": report, "lines": lines}


def submit_report(report_id: int, simulate_failure: bool = False) -> dict:
    """提交报表：simulate_failure 用于编制期内模拟提交失败。"""
    with store.edit_many(TABLES) as state:
        report = _find(state["premium_report"], int(report_id))
        if report is None:
            raise KeyError(f"报表 {report_id} 不存在")
        if report["status"] != REPORT_DRAFT:
            raise ValueError(f"只有编制中的报表可以提交，当前状态：{report['status']}")
        if simulate_failure:
            _log(state, "提交失败", f"报表#{report_id}")
            report["status"] = REPORT_SUBMIT_FAILED
        else:
            seq = _log(state, "审核发布", f"报表#{report_id} {report['报告期间']}v{report['版本']}")
            report["status"] = REPORT_PUBLISHED
            report["发布seq"] = seq
        return report


def rollback_report(report_id: int) -> dict:
    """回滚未发布的报表：只清理本次编制的明细行，凭据、核正、真实账单一律保留。"""
    with store.edit_many(TABLES) as state:
        report = _find(state["premium_report"], int(report_id))
        if report is None:
            raise KeyError(f"报表 {report_id} 不存在")
        if report["status"] not in (REPORT_DRAFT, REPORT_SUBMIT_FAILED):
            raise ValueError(f"只有编制中或提交失败的报表可以回滚，当前状态：{report['status']}")
        _log(state, "报表回滚", f"报表#{report_id}")
        state["premium_report_line"] = [
            line for line in state["premium_report_line"] if line["报表id"] != int(report_id)
        ]
        report["status"] = REPORT_ROLLED_BACK
        return report


def recalculate_report(report_id: int) -> dict:
    """审核发布后按历史来源重新核算：以报表截止时点重算并与归档值比对，只追加核算记录。"""
    with store.edit_many(TABLES) as state:
        report = _find(state["premium_report"], int(report_id))
        if report is None:
            raise KeyError(f"报表 {report_id} 不存在")
        if report["status"] != REPORT_PUBLISHED:
            raise ValueError(f"只有已发布的报表需要重新核算，当前状态：{report['status']}")
        cutoff = report["截止seq"]
        expected: dict[str, Any] = {}
        expected_pending = 0
        for policy in store.rows("insurance_policy"):
            src = _effective_source(state, policy["id"], cutoff)
            if src["解析状态"] == PARSED and src["金额"] is not None:
                ccy = src["币种"] or UNKNOWN_CCY
                expected[ccy] = expected.get(ccy, 0) + src["金额"]
            else:
                expected_pending += 1
        actual: dict[str, Any] = {}
        actual_pending = 0
        for line in state["premium_report_line"]:
            if line["报表id"] != int(report_id):
                continue
            if line["status"] == VERIFIED:
                ccy = line["币种"] or UNKNOWN_CCY
                actual[ccy] = actual.get(ccy, 0) + line["金额"]
            else:
                actual_pending += 1
        seq = _log(state, "重新核算", f"报表#{report_id}")
        results = []
        for ccy in sorted(set(expected) | set(actual)):
            row = {"id": _next_id(state["premium_recalc"]), "报表id": int(report_id),
                   "币种": ccy, "重算值": expected.get(ccy, 0), "报表值": actual.get(ccy, 0),
                   "是否一致": expected.get(ccy, 0) == actual.get(ccy, 0), "seq": seq}
            state["premium_recalc"].append(row)
            results.append(row)
        row = {"id": _next_id(state["premium_recalc"]), "报表id": int(report_id),
               "币种": "(待人工确认笔数)", "重算值": expected_pending, "报表值": actual_pending,
               "是否一致": expected_pending == actual_pending, "seq": seq}
        state["premium_recalc"].append(row)
        results.append(row)
        return {"report": report, "results": results}


# ── 查询：合计 / 核实 / 追溯 / 账单核验 ────────────────────────────


def report_view(report_id: int) -> dict:
    """报表详情：合计按币种分列，已核实经费与待人工确认金额分开。"""
    state = _snapshot()
    report = _find(state["premium_report"], int(report_id))
    if report is None:
        raise KeyError(f"报表 {report_id} 不存在")
    lines = [row for row in state["premium_report_line"] if row["报表id"] == int(report_id)]
    totals: dict[str, dict] = {}
    for line in lines:
        ccy = line["币种"] or UNKNOWN_CCY
        bucket = totals.setdefault(ccy, {"已核实": 0, "待人工确认": 0})
        if line["status"] == VERIFIED:
            bucket["已核实"] += line["金额"]
        else:
            bucket["待人工确认"] += 1
    return {"report": report, "lines": lines, "totals": totals}


def check_report(report_id: int) -> list[str]:
    """核实同一报表的合计、采用明细与迁移凭据：同一币种、同期来源。"""
    state = _snapshot()
    report = _find(state["premium_report"], int(report_id))
    if report is None:
        raise KeyError(f"报表 {report_id} 不存在")
    vouchers = {row["id"]: row for row in state["premium_voucher"]}
    problems = []
    for line in state["premium_report_line"]:
        if line["报表id"] != int(report_id):
            continue
        voucher = vouchers.get(line["凭据id"])
        if voucher is None:
            problems.append(f"明细#{line['id']}: 迁移凭据#{line['凭据id']} 缺失")
            continue
        if voucher["seq"] > report["截止seq"]:
            problems.append(f"明细#{line['id']}: 凭据#{voucher['id']} 晚于报表截止时点，非同期来源")
        if voucher["币种"] != line["币种"]:
            problems.append(f"明细#{line['id']}: 币种与凭据不一致({line['币种']} != {voucher['币种']})")
        if voucher["采用金额"] != line["金额"]:
            problems.append(
                f"明细#{line['id']}: 采用金额与迁移凭据不一致({line['金额']} != {voucher['采用金额']})")
    return problems


def trace_report(report_id: int) -> dict:
    """逐项追溯：报表明细 → 迁移凭据 → 原保单(原写法、币种、当时采用的金额)。"""
    state = _snapshot()
    report = _find(state["premium_report"], int(report_id))
    if report is None:
        raise KeyError(f"报表 {report_id} 不存在")
    vouchers = {row["id"]: row for row in state["premium_voucher"]}
    items = []
    for line in state["premium_report_line"]:
        if line["报表id"] != int(report_id):
            continue
        voucher = vouchers.get(line["凭据id"], {})
        policy = _policy(line["保单id"]) or {}
        items.append({
            "明细id": line["id"],
            "保单id": line["保单id"],
            "关联文物": policy.get("关联文物"),
            "原写法": policy.get("保费金额"),
            "币种": line["币种"] or UNKNOWN_CCY,
            "当时采用金额": line["金额"],
            "status": line["status"],
            "凭据id": voucher.get("id"),
            "凭据批次": voucher.get("批次id"),
            "凭据来源": f"{voucher.get('来源类型')}#{voucher.get('来源id')}",
            "凭据快照": voucher.get("原写法"),
        })
    items.sort(key=lambda row: row["明细id"])
    return {"report": report, "items": items}


def verify_bill(bill_id: int) -> dict:
    """补来的真实账单继续核验：账单 → 凭据 → 报表明细 全链比对。"""
    state = _snapshot()
    bill = _find(state["premium_bill"], int(bill_id))
    if bill is None:
        raise KeyError(f"账单 {bill_id} 不存在")
    vouchers = [row for row in state["premium_voucher"]
                if row["来源类型"] == SOURCE_BILL and row["来源id"] == int(bill_id)]
    problems = []
    for voucher in vouchers:
        if voucher["采用金额"] != bill["金额"]:
            problems.append(f"凭据#{voucher['id']} 金额 {voucher['采用金额']} 与账单 {bill['金额']} 不符")
        if voucher["币种"] != bill["币种"]:
            problems.append(f"凭据#{voucher['id']} 币种 {voucher['币种']} 与账单 {bill['币种']} 不符")
    voucher_ids = {row["id"] for row in vouchers}
    report_ids = sorted({row["报表id"] for row in state["premium_report_line"]
                         if row["凭据id"] in voucher_ids})
    return {"bill": bill, "vouchers": vouchers, "report_ids": report_ids, "problems": problems}


# ── 列表查询 ──────────────────────────────────────────────────────


def list_rows(table: str) -> list[dict]:
    if table not in TABLES:
        raise KeyError(f"未知数据表：{table}")
    return store.rows(table)
