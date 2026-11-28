"""验收签收与交场门禁修复场景测试。

覆盖任务书中的完整业务故事：
1. 验收清单/交场工作台都必须按“所属展位”关联，错用负责班组/遗留事项字段会漏检；
2. BOOT-A02 的负责班组写成班组名后，未通过巡检仍能挡住签收（修复误放行）；
3. A01/A02 同名班组按展位分别检验，A01 欠本展位巡检时签收被挡；
4. 字段改名前的旧票可按原登记编号核对当时展位与已通过检查点；
5. 重新交场单与撤展区交场单各需一票，同一回执不能核销两次；
6. 变更回退后释放回执，重新签收的票才能用于重新交场；
7. 交场门禁按旧验收项 + 所属展位巡检查验收回执，缺验收时第二笔交场被挡。
"""
import copy
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.seed import SEED_ROWS
from app.services import exhibition, service_for
from app.store import store


def _pristine_baseline() -> dict:
    """从种子数据构建一份未被任何测试污染的基线（既有测试会就地改全局仓库且不还原）。"""
    return {
        "tables": copy.deepcopy({
            name: [dict(row) for row in rows] for name, rows in SEED_ROWS.items()
        }),
        "events": [],
        "vouchers": {},
    }


PRISTINE = _pristine_baseline()


class GateTestBase(unittest.TestCase):
    """每个用例前恢复种子基线、用后再还原，避免用例间及与旧用例的状态污染。"""

    def _restore_pristine(self) -> None:
        store._tables = copy.deepcopy(PRISTINE["tables"])
        store._id_counters = {
            name: max((int(row.get("id", 0)) for row in rows), default=0)
            for name, rows in store._tables.items()
        }
        store.event_log.entries = []
        store._redeemed_vouchers = {}
        store.rebuild_indices()

    def setUp(self):
        self._restore_pristine()

    # ---- 辅助操作 ----

    def _signoff(self, checklist_id: int) -> dict:
        """走与路由一致的签收路径（含回执凭据固化）。"""
        validation = exhibition.validate_checklist_signoff(checklist_id)
        if not validation["ok"]:
            return validation
        item = store.find("checklist", checklist_id)
        item["status"] = "已确认"
        item["pending"] = False
        exhibition.record_checklist_signoff(item, validation.get("safety_check", {}))
        return {"ok": True}

    def _pass_safety(self, safety_id: int) -> None:
        row = store.find("safety", safety_id)
        row["status"] = "已确认"
        row["pending"] = False
        store.rebuild_indices()

    def _add_safety(self, booth_no: str, point: str, register_no: str) -> int:
        new_id = store.next_id("safety")
        store.rows("safety").append({
            "id": new_id, "status": "待确认", "pending": True, "abnormal": False,
            "检查点位": point, "所属展位": booth_no, "隐患等级": "一般",
            "整改措施": "限期整改", "复查日期": "2026-09-20",
            "登记编号": register_no, "负责人": "郑安全",
            "生效版本": "v1.0", "备注说明": "场景临时巡检",
        })
        store.rebuild_indices()
        return new_id

    def _add_checklist(self, booth_no: str, team: str, register_no: str,
                       status: str = "待确认") -> int:
        new_id = store.next_id("checklist")
        store.rows("checklist").append({
            "id": new_id, "status": status,
            "pending": status != "已确认", "abnormal": False,
            "验收条目": f"场景验收{register_no}", "验收标准": "达标",
            "负责班组": team, "所属展位": booth_no,
            "完成时间": "2026-09-19", "登记编号": register_no,
            "负责人": "郑安全", "生效版本": "v1.0", "备注说明": "场景临时验收项",
        })
        store.rebuild_indices()
        return new_id

    def _add_handover(self, booth_no: str, register_no: str) -> int:
        new_id = store.next_id("handover")
        store.rows("handover").append({
            "id": new_id, "status": "草稿", "pending": True, "abnormal": False,
            "交出班组": "场景班组", "接收人员": "运营维护组",
            "所属展位": booth_no, "遗留事项": "场景交接范围",
            "交接时刻": "2026-09-20 10:00", "登记编号": register_no,
            "负责人": "刘施工", "生效版本": "v1.0", "备注说明": "场景临时交场单",
        })
        store.rebuild_indices()
        return new_id


class TestSignoffUsesBoothNotTeam(GateTestBase):
    """验收签收按所属展位巡检查验，负责班组字段不再参与展位关联。"""

    def test_a02_team_rename_still_blocks_signoff(self):
        """BOOT-A02 负责班组写成“电工二组”后，本展位巡检未过仍必须挡住签收。"""
        item5 = store.find("checklist", 5)
        self.assertEqual(item5["所属展位"], "BOOT-A02")
        self.assertEqual(item5["负责班组"], "电工二组")

        result = exhibition.validate_checklist_signoff(5)
        self.assertFalse(result["ok"], "BOOT-A02 巡检未通过，验收项5不可签收")
        self.assertIn("BOOT-A02", result["reason"])
        self.assertEqual(result["safety_check"]["failed_inspections"][0]["id"], 2)

        # 服务层动作同样被挡，不能绕过引擎直接签收
        svc = service_for("checklist")
        allowed, reason = svc.validate_action(5, "签收验收")
        self.assertFalse(allowed)
        self.assertIn("巡检", reason)

    def test_team_rename_cannot_borrow_other_booth_passed_inspection(self):
        """把负责班组改成和已通过巡检的 A01 同名班组，也不能借 A01 的巡检放行。"""
        item5 = store.find("checklist", 5)
        item5["负责班组"] = "电工一组"  # 与 BOOT-A01 验收项2同名班组
        store.rebuild_indices()

        result = exhibition.validate_checklist_signoff(5)
        self.assertFalse(result["ok"], "按所属展位 BOOT-A02 判定，其巡检仍未通过")
        self.assertIn("BOOT-A02", result["reason"])

    def test_signoff_passes_after_own_booth_inspection_cleared(self):
        """本展位巡检通过后，签收放行并固化回执凭据。"""
        self._pass_safety(2)
        result = self._signoff(5)
        self.assertTrue(result["ok"])
        self.assertEqual(store.find("checklist", 5)["status"], "已确认")

        events = [e for e in store.event_log.for_module("checklist", 5)
                  if e["action"] == "签收验收"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["extra"]["booth_no"], "BOOT-A02")
        points = events[0]["extra"]["passed_safety_points"]
        self.assertTrue(any(p["id"] == 2 for p in points))

    def test_same_team_a01_blocked_when_own_inspection_missing(self):
        """A01 使用同名班组，但欠本展位自己的巡检时，签收仍应被挡住。"""
        # 让 A01 验收项与 A02 验收项同名班组
        store.find("checklist", 1)["负责班组"] = "电工二组"
        # A01 新增一条未通过巡检（A01 原有巡检已通过）
        new_safety = self._add_safety("BOOT-A01", "新增消防点", "SAFE-9001")

        result = exhibition.validate_checklist_signoff(1)
        self.assertFalse(result["ok"], "A01 自己有未过巡检，同名班组不影响按展位拦截")
        self.assertIn("BOOT-A01", result["reason"])

        # A02 的验收项5同样挂“电工二组”，其门禁独立判定，互不串用
        result_a02 = exhibition.validate_checklist_signoff(5)
        self.assertFalse(result_a02["ok"])

        # A01 自己的巡检补齐后才能签收
        self._pass_safety(new_safety)
        self.assertTrue(exhibition.validate_checklist_signoff(1)["ok"])

    def test_missing_booth_link_rejected(self):
        """缺少所属展位关联的验收项不能签收，防止再退回按班组猜展位。"""
        item = store.find("checklist", 5)
        item["所属展位"] = ""
        store.rebuild_indices()
        result = exhibition.validate_checklist_signoff(5)
        self.assertFalse(result["ok"])
        self.assertIn("所属展位", result["reason"])


class TestReceiptAuditTrail(GateTestBase):
    """旧票按原编号核对；字段改名不抹掉签收时的展位与检查点事实。"""

    def test_verify_old_receipt_by_register_no(self):
        """CHEC-0006 是字段改名前已签收的旧票，可按原编号核对当时展位。"""
        self._pass_safety(2)
        self._signoff(6)  # 重新签收旧票，固化凭据

        record = exhibition.verify_receipt("CHEC-0006")
        self.assertTrue(record["ok"])
        self.assertEqual(record["booth_no"], "BOOT-A02")
        self.assertEqual(record["booth_no_at_signoff"], "BOOT-A02")
        self.assertEqual(record["team_at_signoff"], "电工二组")
        self.assertTrue(any(p["id"] == 2
                            for p in record["passed_safety_points"]))
        self.assertFalse(record["redeemed"], "未交场前回执不应处于已核销状态")

    def test_unsigned_old_ticket_is_not_handover_credential(self):
        """巡检未过时即使旧票已签，交场门禁仍被巡检挡住，旧票不构成凭据。"""
        # 先签收全部验收项（含旧票 CHEC-0006），让未签收门禁通过
        self._pass_safety(2)
        self._signoff(5)
        self._signoff(7)
        # 再把 BOOT-A02 巡检退回未通过，模拟旧票签发后巡检失效
        safety2 = store.find("safety", 2)
        safety2["status"] = "待确认"
        safety2["pending"] = True
        store.rebuild_indices()

        result = exhibition.validate_handover(2)
        self.assertFalse(result["ok"])
        self.assertIn("巡检", result["reason"])

    def test_unknown_receipt_number_rejected(self):
        record = exhibition.verify_receipt("CHEC-9999")
        self.assertFalse(record["ok"])


class TestHandoverReceiptWriteOff(GateTestBase):
    """重新交场单与撤展区交场单各需一票，同一回执不可核销两次。"""

    def setUp(self):
        super().setUp()
        # 让 BOOT-A02 具备签收条件：巡检通过
        self._pass_safety(2)
        self.handover_redelivery = 2   # HAND-0002 重新交场
        self.handover_dismantle = 3    # HAND-0003 撤展区交场

    def test_handover_blocked_until_all_booth_items_signed(self):
        """交场按所属展位的旧验收项查回执，有未签收项时直接拒绝。"""
        result = exhibition.validate_handover(self.handover_redelivery)
        self.assertFalse(result["ok"])
        unsigned_nos = {u["register_no"] for u in result["unsigned_items"]}
        # CHEC-0005/0007 待签收；CHEC-0006 已签收
        self.assertIn("CHEC-0005", unsigned_nos)
        self.assertIn("CHEC-0007", unsigned_nos)

    def test_two_handovers_each_consume_distinct_receipt(self):
        """两张交场单各核销一票，第三笔无未核销票时缺回执被挡。"""
        # 三张合格票、两张交场单：前两笔各销一票，第三笔无票可用
        self._signoff(5)
        self._signoff(6)
        self._signoff(7)

        first = exhibition.do_handover(self.handover_redelivery)
        self.assertTrue(first["ok"], first.get("reason"))
        first_receipt = first["validation"]["receipt_register_no"]

        # 第一张票已被核销，不能再用于撤展区交场
        record6 = exhibition.verify_receipt(first_receipt)
        self.assertTrue(record6["redeemed"])
        self.assertEqual(record6["redeemed_by_handover"], self.handover_redelivery)

        # 第二张交场单：还剩未核销票时可以交
        second = exhibition.do_handover(self.handover_dismantle)
        self.assertTrue(second["ok"], second.get("reason"))
        second_receipt = second["validation"]["receipt_register_no"]
        self.assertNotEqual(first_receipt, second_receipt, "两单必须核销不同回执")

        # 票全部核销完；再补第三张交场单时无可用回执，必须被挡
        third_id = self._add_handover("BOOT-A02", "HAND-9009")
        # 先占用剩余的最后一张票，模拟两单之外回执已耗尽
        remaining = exhibition.validate_handover(third_id)["available_receipts"]
        self.assertEqual(len(remaining), 1)
        self.assertTrue(store.redeem_voucher(
            int(remaining[0]["id"]), 998, str(remaining[0]["register_no"])))
        third = exhibition.do_handover(third_id)
        self.assertFalse(third["ok"])
        self.assertIn("回执", third["reason"])

    def test_same_receipt_cannot_redeem_twice(self):
        """直接验证核销台账：同一回执第二次核销返回 False。"""
        self._signoff(6)
        self.assertTrue(store.redeem_voucher(6, self.handover_redelivery, "CHEC-0006"))
        self.assertFalse(store.redeem_voucher(6, self.handover_dismantle, "CHEC-0006"))
        record = store.voucher_redeemed_by(6)
        self.assertEqual(record["handover_id"], self.handover_redelivery)

    def test_confirmed_handover_is_idempotent_and_reuses_no_new_receipt(self):
        """重复提交已交场单走幂等，不会再吞掉第二张票。"""
        self._signoff(5)
        self._signoff(6)
        self._signoff(7)
        first = exhibition.do_handover(self.handover_redelivery)
        self.assertTrue(first["ok"])
        remaining_before = {r["register_no"]
                            for r in exhibition.validate_handover(self.handover_dismantle)
                            .get("available_receipts", [])}
        again = exhibition.do_handover(self.handover_redelivery)
        self.assertTrue(again["ok"])
        self.assertTrue(again.get("idempotent"))
        remaining_after = {r["register_no"]
                           for r in exhibition.validate_handover(self.handover_dismantle)
                           .get("available_receipts", [])}
        self.assertEqual(remaining_before, remaining_after, "幂等请求不得占用新回执")

    def test_second_handover_still_missing_acceptance_when_only_one_ticket(self):
        """任务书末问：重新交场核销后，撤展区交场若没有自己的未核销票，
        第二笔仍缺验收必须挡住。"""
        # 全部验收项签收后形成 3 张候选票；重新交场按登记编号核销最早一张
        self._signoff(5)
        self._signoff(6)
        self._signoff(7)
        first = exhibition.do_handover(self.handover_redelivery)
        self.assertTrue(first["ok"], first.get("reason"))
        consumed = first["validation"]["receipt_register_no"]

        # 撤展区交场之前，把其余票全部标记已被外部交场占用，模拟无票可用
        for item in store.booth_checklist("BOOT-A02"):
            cid = int(item["id"])
            if item["登记编号"] != consumed:
                self.assertTrue(
                    store.redeem_voucher(cid, 999, str(item["登记编号"])))

        second = exhibition.validate_handover(self.handover_dismantle)
        self.assertFalse(second["ok"], "撤展区交场缺未核销验收回执，应被挡")
        self.assertIn("回执", second["reason"])

    def test_full_story_both_handovers_succeed_with_two_qualified_tickets(self):
        """完整故事：电工补齐两份合格凭证后，重新交场与撤展区交场先后办成。"""
        self._signoff(5)
        self._signoff(7)
        # CHEC-0006 同样合格，三票候选中按登记编号确定核销顺序
        first = exhibition.do_handover(self.handover_redelivery)
        self.assertTrue(first["ok"], first.get("reason"))
        second = exhibition.do_handover(self.handover_dismantle)
        self.assertTrue(second["ok"], second.get("reason"))
        self.assertNotEqual(
            first["validation"]["receipt_register_no"],
            second["validation"]["receipt_register_no"],
        )
        # 交场事件带核销回执号，值班员可在执行历史中核清
        events = [e for e in store.event_log.for_module("handover")
                  if e["action"] == "完成交场"]
        self.assertEqual(len(events), 2)
        self.assertTrue(all(e["extra"].get("redeemed_receipt") for e in events))


class TestHandoverBoothLinkAndReRelease(GateTestBase):
    """交场单按所属展位关联；变更回退释放回执供重新交场。"""

    def test_handover_booth_index_ignores_legacy_text_field(self):
        """遗留事项改成自由文本后，交场单仍按所属展位被索引和门禁识别。"""
        handover2 = store.find("handover", 2)
        self.assertEqual(handover2["所属展位"], "BOOT-A02")
        self.assertNotIn("BOOT-A02", handover2["遗留事项"])
        self.assertEqual(
            [h["id"] for h in store.booth_handover("BOOT-A02")],
            [2, 3],
        )

    def test_change_issue_releases_redeemed_receipt_for_redelivery(self):
        """变更回退后已核销回执被释放，重新签收可再次用于重新交场。"""
        self._pass_safety(2)
        self._signoff(5)
        self._signoff(6)
        self._signoff(7)
        done = exhibition.do_handover(2)
        self.assertTrue(done["ok"])
        used_id = done["validation"]["receipt_checklist_id"]
        self.assertIsNotNone(store.voucher_redeemed_by(used_id))

        # 变更单1影响 BOOT-A02：回退该展位已签收验收项并释放回执
        result = exhibition.propagate_change_order(1)
        self.assertTrue(result["ok"])
        self.assertIsNone(store.voucher_redeemed_by(used_id),
                          "回退后原回执应释放，等待重新交场")
        reverted = {c["id"] for c in result["affected_checklists"]}
        self.assertIn(used_id, reverted)

        # 回退后该展位全部验收项都待确认，需重新签收后才能重新交场；
        # 交场单本身回到草稿，等待重新交场
        handover2 = store.find("handover", 2)
        handover2["status"] = "草稿"
        handover2["pending"] = True
        for item in store.booth_checklist("BOOT-A02"):
            if item.get("status") != "已确认":
                self._signoff(int(item["id"]))

        again = exhibition.do_handover(2)
        self.assertTrue(again["ok"], again.get("reason"))
        self.assertEqual(
            again["validation"]["receipt_register_no"],
            store.find("checklist", used_id)["登记编号"],
        )

    def test_handover_validate_entry_requires_real_booth(self):
        svc = service_for("handover")
        errors = svc.validate_entry({
            "交出班组": "x", "接收人员": "y", "所属展位": "BOOT-ZZ99",
            "遗留事项": "说明", "交接时刻": "2026-09-20",
        })
        self.assertTrue(any("不存在" in e for e in errors))

    def test_checklist_validate_entry_requires_real_booth(self):
        svc = service_for("checklist")
        errors = svc.validate_entry({
            "验收条目": "x", "验收标准": "y", "负责班组": "电工二组",
            "所属展位": "BOOT-ZZ99", "完成时间": "2026-09-20",
        })
        self.assertTrue(any("不存在" in e for e in errors))


if __name__ == "__main__":
    unittest.main(verbosity=2)
