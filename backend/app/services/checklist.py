"""验收清单领域服务：签收验收项、巡检联动门禁、交场前置检查。"""
from __future__ import annotations

import copy
from typing import Any

from app.services.base import BaseModuleService
from app.store import store
from app.services import exhibition


class ChecklistService(BaseModuleService):
    MODULE = "checklist"
    ENTITY = "验收项"
    OPERATION_TERM = "签收验收"
    LIST_FIELDS = ["验收条目", "验收标准", "负责班组", "所属展位", "完成时间",
                   "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["验收条目", "验收标准", "负责班组", "所属展位", "完成时间"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"签收验收": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = []
    RELATED_MODULES = ["safety", "handover"]

    def validate_entry(self, values: dict[str, Any]) -> list[str]:
        errors: list[str] = []
        booth_no = str(values.get("所属展位", "")).strip()
        if not booth_no:
            errors.append("所属展位不能为空，验收项必须挂靠具体展位")
        elif store.find_booth(booth_no) is None:
            errors.append(f"展位 {booth_no} 不存在，请先登记展位")
        return errors

    def validate_action(self, entry_id: int, action: str) -> tuple[bool, str]:
        if action == "签收验收":
            validation = exhibition.validate_checklist_signoff(entry_id)
            if not validation["ok"]:
                return False, validation["reason"]
        return True, ""

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        if action != "签收验收":
            return super().run_action(entry_id, action)

        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"

        allowed, reason = self.validate_action(entry_id, action)
        if not allowed:
            return None, reason

        before_state = copy.deepcopy(entry)
        entry["status"] = self.ACTION_RULES[action]
        entry["pending"] = entry["status"] != self.STATUS_ORDER[-1]
        # 签收即固化回执凭据：所属展位与当时已通过的检查点写入事件日志，
        # 后续班组/点位字段改名也不影响按原登记编号核对当时事实
        exhibition.record_checklist_signoff(entry, exhibition.check_safety_gate(
            str(entry.get("所属展位", ""))))
        store.rebuild_indices()
        return entry, f"{self.ENTITY}已{action}"

    def domain_snapshot(self) -> dict[str, Any]:
        base = super().domain_snapshot()
        rows = store.rows(self.MODULE)
        confirmed = [r for r in rows if r.get("status") == "已确认"]
        unsigned = [r for r in rows if r.get("status") != "已确认"]
        base["signed_count"] = len(confirmed)
        base["unsigned_count"] = len(unsigned)
        return base
