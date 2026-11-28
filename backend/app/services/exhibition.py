"""会展布展协作引擎：跨模块面积/功率配额校验、DAG拓扑推进、变更传播回退、
交场门禁、冲突检测和执行历史重建。

所有领域规则集中在这里，每个模块 service 通过本引擎完成跨模块校验和联动。
"""
from __future__ import annotations

import copy
from collections import deque
from typing import Any

from app.store import store


# ---------- 面积配额 ----------

def check_venue_capacity(vendor_id: int) -> dict[str, Any]:
    """校验场馆内所有展位面积之和是否超过场馆可用面积。"""
    venue = store.find("venue", vendor_id)
    if venue is None:
        return {"ok": False, "reason": f"场馆 {vendor_id} 不存在", "quota": {}}

    try:
        venue_area = float(str(venue.get("可用面积", "0")).replace("平米", "").replace("㎡", "").strip())
    except (ValueError, AttributeError):
        return {"ok": False, "reason": "场馆可用面积字段无法解析", "quota": {}}

    all_booths = store.rows("booth")
    booth_areas: list[dict[str, Any]] = []
    total_booth_area = 0.0
    for booth in all_booths:
        booth_venue = str(booth.get("所属区域", ""))
        if booth_venue == str(venue.get("场馆名称", "")):
            try:
                area_text = str(booth.get("面积尺寸", "0")).replace("平米", "").replace("㎡", "").strip()
                area = float(area_text)
            except (ValueError, AttributeError):
                area = 0.0
            total_booth_area += area
            booth_areas.append({
                "booth_no": booth.get("展位编号", ""),
                "area": area,
                "status": booth.get("status", ""),
            })

    ok = total_booth_area <= venue_area
    return {
        "ok": ok,
        "reason": "" if ok else f"展位总面积 {total_booth_area}㎡ 超过场馆可用面积 {venue_area}㎡",
        "quota": {
            "venue_area": venue_area,
            "total_booth_area": total_booth_area,
            "remaining": venue_area - total_booth_area,
            "booths": booth_areas,
        },
    }


# ---------- 功率配额 ----------

def check_electrical_quota(booth_no: str) -> dict[str, Any]:
    """校验展位用电回路额定功率之和是否超过展位分配的设计负荷。"""
    booth = store.find_booth(booth_no)
    if booth is None:
        return {"ok": False, "reason": f"展位 {booth_no} 不存在", "quota": {}}

    designs = store.rows("design")
    design_load = 0.0
    for design in designs:
        d_booth = str(design.get("备注说明", ""))
        if d_booth == booth_no:
            try:
                design_load = float(str(design.get("用电负荷", "0")).replace("kW", "").strip())
            except (ValueError, AttributeError):
                design_load = 0.0
            break

    circuits = store.booth_electrical(booth_no)
    total_power = 0.0
    circuit_details: list[dict[str, Any]] = []
    for circuit in circuits:
        try:
            power = float(str(circuit.get("额定功率", "0")).replace("kW", "").replace("W", "").strip())
        except (ValueError, AttributeError):
            power = 0.0
        total_power += power
        circuit_details.append({
            "circuit_id": circuit.get("回路编号", ""),
            "power": power,
            "status": circuit.get("status", ""),
        })

    ok = True
    reason = ""
    if design_load > 0 and total_power > design_load:
        ok = False
        reason = f"用电回路总功率 {total_power}kW 超过展位 {booth_no} 的设计负荷 {design_load}kW"

    return {
        "ok": ok,
        "reason": reason,
        "quota": {
            "booth_no": booth_no,
            "design_load": design_load,
            "total_circuit_power": total_power,
            "over_draw": total_power - design_load if total_power > design_load else 0,
            "circuits": circuit_details,
        },
    }


# ---------- DAG 拓扑推进 ----------

def detect_cycle(nodes: list[dict[str, Any]]) -> list[str] | None:
    """检测前置节点依赖图中是否存在环，有环返回环上节点名称列表。"""
    name_to_id: dict[str, int] = {}
    for node in nodes:
        name = str(node.get("节点名称", ""))
        if name:
            name_to_id[name] = int(node.get("id", 0))

    graph: dict[str, list[str]] = {}
    for node in nodes:
        name = str(node.get("节点名称", ""))
        if not name:
            continue
        pred_text = str(node.get("前置节点", "")).strip()
        preds = [p.strip() for p in pred_text.split(",") if p.strip()]
        graph[name] = preds

    WHITE, GRAY, BLACK = 0, 1, 2
    color: dict[str, int] = {name: WHITE for name in graph}
    parent: dict[str, str | None] = {name: None for name in graph}

    def dfs(u: str) -> bool:
        color[u] = GRAY
        for v in graph.get(u, []):
            if v not in color:
                color[v] = WHITE
                parent[v] = u
                if dfs(v):
                    return True
            elif color.get(v) == GRAY:
                return True
        color[u] = BLACK
        return False

    for node_name in graph:
        if color.get(node_name) == WHITE:
            if dfs(node_name):
                # Find cycle by traversing back
                return [node_name]
    return None


def build_dag_order(nodes: list[dict[str, Any]]) -> list[str]:
    """返回拓扑排序后的节点名称列表。"""
    name_to_node: dict[str, dict[str, Any]] = {}
    for node in nodes:
        name = str(node.get("节点名称", ""))
        if name:
            name_to_node[name] = node

    pred_counts: dict[str, int] = {}
    successors: dict[str, list[str]] = {}
    for node in nodes:
        name = str(node.get("节点名称", ""))
        if not name:
            continue
        pred_text = str(node.get("前置节点", "")).strip()
        preds = [p.strip() for p in pred_text.split(",") if p.strip()]
        pred_counts[name] = len(preds)
        for pred in preds:
            successors.setdefault(pred, []).append(name)

    queue: deque[str] = deque()
    for name in name_to_node:
        if pred_counts.get(name, 0) == 0:
            queue.append(name)

    result: list[str] = []
    while queue:
        current = queue.popleft()
        result.append(current)
        for succ in successors.get(current, []):
            pred_counts[succ] -= 1
            if pred_counts[succ] == 0:
                queue.append(succ)

    return result


def validate_dag_advance(node_id: int) -> dict[str, Any]:
    """检查进度节点是否可以推进（所有前置节点必须已完成）。"""
    node = store.find("construction", node_id)
    if node is None:
        return {"ok": False, "reason": f"进度节点 {node_id} 不存在"}

    all_nodes = store.rows("construction")
    dag_order = build_dag_order(all_nodes)

    node_name = str(node.get("节点名称", ""))
    pred_text = str(node.get("前置节点", "")).strip()
    preds = [p.strip() for p in pred_text.split(",") if p.strip()]

    # 检测环
    cycle = detect_cycle(all_nodes)
    if cycle:
        return {"ok": False, "reason": f"前置依赖存在环：{cycle}", "cycle": cycle}

    # 检查每个前置节点是否已确认
    unfinished_preds: list[str] = []
    for pred_name in preds:
        pred_node = None
        for n in all_nodes:
            if str(n.get("节点名称", "")) == pred_name:
                pred_node = n
                break
        if pred_node and pred_node.get("status") != "已确认":
            unfinished_preds.append(pred_name)

    if unfinished_preds:
        return {
            "ok": False,
            "reason": f"前置节点未完成：{'、'.join(unfinished_preds)}，不能跳过前置节点",
            "unfinished_predecessors": unfinished_preds,
        }

    return {
        "ok": True,
        "reason": "前置条件已满足",
        "node": node_name,
        "predecessors": preds,
        "dag_order": dag_order,
    }


def topological_advance(node_id: int) -> dict[str, Any]:
    """推进进度节点（含 DAG 前置校验）。"""
    validation = validate_dag_advance(node_id)
    if not validation["ok"]:
        return validation

    node = store.find("construction", node_id)
    before_state = copy.deepcopy(node)
    node["status"] = "已确认"
    node["pending"] = False
    node["完成日期"] = validation.get("timestamp", "")

    store.event_log.record(
        module="construction",
        entry_id=node_id,
        action="拓扑推进",
        before=before_state,
        after=copy.deepcopy(node),
        extra={"node_name": node.get("节点名称", ""), "dag_order": validation.get("dag_order", [])},
    )
    return {"ok": True, "reason": f"节点 {node.get('节点名称', '')} 已推进", "node": node, "validation": validation}


# ---------- 安全巡检门禁 ----------

def check_safety_gate(booth_no: str) -> dict[str, Any]:
    """检查展位安全巡检是否全部通过（所有巡检记录状态为已确认）。"""
    inspections = store.booth_safety(booth_no)
    failed: list[dict[str, Any]] = []
    for insp in inspections:
        if insp.get("status") != "已确认":
            failed.append({
                "id": insp.get("id"),
                "point": insp.get("检查点位", ""),
                "level": insp.get("隐患等级", ""),
                "status": insp.get("status", ""),
            })

    return {
        "ok": len(failed) == 0,
        "reason": "" if len(failed) == 0 else f"展位 {booth_no} 有 {len(failed)} 条巡检未通过",
        "total_inspections": len(inspections),
        "failed_inspections": failed,
    }


# ---------- 验收签收门禁 ----------

def _booth_of_checklist(item: dict[str, Any]) -> str:
    """验收项关联展位只取“所属展位”；“负责班组”是班组名，不能当展位号。"""
    return str(item.get("所属展位", "")).strip()


def validate_checklist_signoff(checklist_id: int) -> dict[str, Any]:
    """验收签收前检查：所属展位的安全巡检必须全部通过。

    按展位而不是负责班组关联巡检：同一班组负责多个展位时，各展位的
    巡检独立判定，班组改名也不会让未通过巡检的展位被漏查而误签收。
    """
    item = store.find("checklist", checklist_id)
    if item is None:
        return {"ok": False, "reason": f"验收项 {checklist_id} 不存在"}

    booth_no = _booth_of_checklist(item)
    if not booth_no:
        return {"ok": False,
                "reason": f"验收项「{item.get('验收条目', '')}」未登记所属展位，无法核对巡检，不可签收"}
    if store.find_booth(booth_no) is None:
        return {"ok": False,
                "reason": f"验收项「{item.get('验收条目', '')}」所属展位 {booth_no} 不存在，不可签收"}

    safety_result = check_safety_gate(booth_no)
    if not safety_result["ok"]:
        return {
            "ok": False,
            "reason": f"展位 {booth_no} 安全巡检未通过，验收项「{item.get('验收条目', '')}」不可签收",
            "safety_check": safety_result,
        }

    return {"ok": True, "reason": "巡检已通过，可以签收", "item": item,
            "booth_no": booth_no, "safety_check": safety_result}


def record_checklist_signoff(item: dict[str, Any], safety_result: dict[str, Any]) -> None:
    """签收时固化回执凭据：所属展位与当时已通过的检查点都写进事件日志，
    后续即使班组/点位字段改名，值班员仍可凭登记编号核对当时展位与检查点。"""
    passed_points = [
        {"id": insp.get("id"), "point": insp.get("检查点位", ""),
         "register_no": insp.get("登记编号", "")}
        for insp in store.booth_safety(str(item.get("所属展位", "")))
        if insp.get("status") == "已确认"
    ]
    store.event_log.record(
        module="checklist",
        entry_id=int(item.get("id", 0)),
        action="签收验收",
        after=copy.deepcopy(item),
        extra={
            "booth_no": str(item.get("所属展位", "")),
            "register_no": str(item.get("登记编号", "")),
            "team": str(item.get("负责班组", "")),
            "passed_safety_points": passed_points,
            "safety_validated": True,
        },
    )


def verify_receipt(register_no: str) -> dict[str, Any]:
    """按原签收票（登记编号）核对当时展位与已通过检查点。

    字段改名导致的历史误签不会自动成为交场凭据：本函数只还原事实，
    是否能核销由 validate_handover 结合当前展位状态另行判定。
    """
    item = None
    for row in store.rows("checklist"):
        if str(row.get("登记编号", "")) == register_no:
            item = row
            break
    if item is None:
        return {"ok": False, "reason": f"验收回执 {register_no} 不存在"}

    signoff_events = [
        e for e in store.event_log.for_module("checklist", int(item.get("id", 0)))
        if e["action"] == "签收验收"
    ]
    latest = signoff_events[-1] if signoff_events else None
    extra = latest.get("extra", {}) if latest else {}
    redeemed = store.voucher_redeemed_by(int(item.get("id", 0)))
    return {
        "ok": True,
        "register_no": register_no,
        "checklist_id": item.get("id"),
        "booth_no": str(item.get("所属展位", "")),
        "booth_no_at_signoff": extra.get("booth_no", ""),
        "team_at_signoff": extra.get("team", ""),
        "passed_safety_points": extra.get("passed_safety_points", []),
        "signed": item.get("status") == "已确认",
        "current_status": item.get("status", ""),
        "redeemed": redeemed is not None,
        "redeemed_by_handover": redeemed.get("handover_id") if redeemed else None,
    }


# ---------- 交场门禁 ----------

def _booth_of_handover(handover: dict[str, Any]) -> str:
    """交场单关联展位只取“所属展位”；“遗留事项”是自由文本说明。"""
    return str(handover.get("所属展位", "")).strip()


def _booth_available_receipts(booth_no: str) -> list[dict[str, Any]]:
    """列出展位当前可用（已签收且未被任何交场单核销）的验收回执。"""
    receipts: list[dict[str, Any]] = []
    for item in store.booth_checklist(booth_no):
        if item.get("status") != "已确认":
            continue
        if store.voucher_redeemed_by(int(item.get("id", 0))) is not None:
            continue
        receipts.append(item)
    receipts.sort(key=lambda r: str(r.get("登记编号", "")))
    return receipts


def validate_handover(handover_id: int) -> dict[str, Any]:
    """交场门禁，按交场单的“所属展位”独立判定，不再借用班组/遗留事项字段。

    两道门禁：
    1. 该展位自己的验收项必须全部签收、安全巡检全部通过（按旧验收项和
       所属展位巡检查验收回执，同名班组的其他展位不参与）；
    2. 必须有一张该展位的、未被其他交场单核销的合格回执供本单核销，
       同一回执不能核销两次。
    """
    handover = store.find("handover", handover_id)
    if handover is None:
        return {"ok": False, "reason": f"交场单 {handover_id} 不存在"}

    booth_no = _booth_of_handover(handover)
    if not booth_no:
        return {"ok": False, "reason": f"交场单 {handover_id} 未登记所属展位，无法核对验收回执"}
    if store.find_booth(booth_no) is None:
        return {"ok": False, "reason": f"交场单 {handover_id} 所属展位 {booth_no} 不存在"}

    checklist_items = store.booth_checklist(booth_no)
    unsigned: list[dict[str, Any]] = []
    for item in checklist_items:
        if item.get("status") != "已确认":
            unsigned.append({
                "id": item.get("id"),
                "item": item.get("验收条目", ""),
                "register_no": item.get("登记编号", ""),
                "status": item.get("status", ""),
            })

    if unsigned:
        return {
            "ok": False,
            "reason": f"展位 {booth_no} 有 {len(unsigned)} 条验收项未签收，交场被拒绝",
            "unsigned_items": unsigned,
            "checklist_total": len(checklist_items),
        }

    safety_result = check_safety_gate(booth_no)
    if not safety_result["ok"]:
        return {
            "ok": False,
            "reason": f"展位 {booth_no} 安全巡检未通过，交场被拒绝",
            "safety_check": safety_result,
            "checklist_total": len(checklist_items),
        }

    available = _booth_available_receipts(booth_no)
    if not available:
        return {
            "ok": False,
            "reason": f"展位 {booth_no} 没有可用的验收回执（已签收回执均已被其他交场单核销），交场被拒绝",
            "checklist_total": len(checklist_items),
            "available_receipts": [],
        }

    chosen = available[0]
    return {
        "ok": True,
        "reason": "验收清单全部签收、巡检通过且有未核销回执，可以交场",
        "handover": handover,
        "booth_no": booth_no,
        "checklist_total": len(checklist_items),
        "receipt_register_no": chosen.get("登记编号", ""),
        "receipt_checklist_id": chosen.get("id"),
        "available_receipts": [
            {"id": r.get("id"), "register_no": r.get("登记编号", ""),
             "item": r.get("验收条目", "")}
            for r in available
        ],
        "safety_check": safety_result,
    }


def do_handover(handover_id: int) -> dict[str, Any]:
    """执行交场确认（含验收门禁与回执核销，一票一销，不可重复核销）。"""
    handover = store.find("handover", handover_id)
    if handover is None:
        return {"ok": False, "reason": f"交场单 {handover_id} 不存在"}

    # 已交场的单子重复请求走幂等，不再二次核销任何回执
    if handover.get("status") == "已确认":
        return {"ok": True, "reason": "交场单已确认（幂等返回）", "handover": handover,
                "idempotent": True}

    validation = validate_handover(handover_id)
    if not validation["ok"]:
        return validation

    before_state = copy.deepcopy(handover)
    receipt_id = int(validation["receipt_checklist_id"])
    receipt_no = str(validation["receipt_register_no"])
    if not store.redeem_voucher(receipt_id, handover_id, receipt_no):
        return {"ok": False,
                "reason": f"验收回执 {receipt_no} 已被其他交场单核销，不能重复使用",
                "booth_no": validation.get("booth_no", "")}

    handover["status"] = "已确认"
    handover["pending"] = False

    booth_no = _booth_of_handover(handover)
    store.event_log.record(
        module="handover",
        entry_id=handover_id,
        action="完成交场",
        before=before_state,
        after=copy.deepcopy(handover),
        extra={"booth_no": booth_no, "checklist_validated": True,
                "checklist_total": validation.get("checklist_total", 0),
                "redeemed_receipt": receipt_no,
                "redeemed_checklist_id": receipt_id},
    )
    return {"ok": True, "reason": f"交场完成，已核销验收回执 {receipt_no}",
            "handover": handover, "validation": validation}


# ---------- 变更传播与回退 ----------

def propagate_change_order(change_id: int) -> dict[str, Any]:
    """签发变更指令后，受影响展位的进度节点回到'待确认'并需要重新验收。"""
    change = store.find("change_order", change_id)
    if change is None:
        return {"ok": False, "reason": f"变更单 {change_id} 不存在"}

    booth_no_list = str(change.get("影响展位", "")).split(",")
    booth_no_list = [b.strip() for b in booth_no_list if b.strip()]
    affected_nodes: list[dict[str, Any]] = []
    affected_checklists: list[dict[str, Any]] = []

    for booth_no in booth_no_list:
        # 回退进度节点
        construction_nodes = store.rows("construction")
        for node in construction_nodes:
            node_booth = str(node.get("备注说明", ""))
            if booth_no in node_booth and node.get("status") == "已确认":
                node["status"] = "待确认"
                node["pending"] = True
                node["abnormal"] = True
                affected_nodes.append({"id": node.get("id"), "name": node.get("节点名称", "")})

        # 标记验收项需重新验收（按所属展位匹配，不能按负责班组名匹配）
        checklist_items = store.rows("checklist")
        for item in checklist_items:
            if str(item.get("所属展位", "")).strip() == booth_no and item.get("status") == "已确认":
                item["status"] = "待确认"
                item["pending"] = True
                item["abnormal"] = True
                # 回退后原回执失效：释放核销占用，重新签收后才能用于重新交场
                store.release_voucher(int(item.get("id", 0)))
                affected_checklists.append({"id": item.get("id"), "item": item.get("验收条目", "")})

    before_state = copy.deepcopy(change)
    change["status"] = "已确认"
    change["pending"] = False

    store.event_log.record(
        module="change_order",
        entry_id=change_id,
        action="签发变更-传播回退",
        before=before_state,
        after=copy.deepcopy(change),
        extra={
            "affected_booths": booth_no_list,
            "reverted_nodes": len(affected_nodes),
            "reverted_checklists": len(affected_checklists),
        },
    )
    store.rebuild_indices()

    return {
        "ok": True,
        "reason": f"变更已签发，{len(affected_nodes)} 个进度节点和 {len(affected_checklists)} 条验收项已回退",
        "affected_booths": booth_no_list,
        "affected_nodes": affected_nodes,
        "affected_checklists": affected_checklists,
    }


# ---------- 展品运输排期冲突检测 ----------

def detect_schedule_conflicts() -> list[dict[str, Any]]:
    """检测展品运输预计到达晚于布展起始时的排期冲突。"""
    transports = store.rows("transport")
    schedules = store.rows("schedule")
    conflicts: list[dict[str, Any]] = []

    for transport in transports:
        if transport.get("status") != "已确认":
            continue
        arrival = str(transport.get("预计到达", ""))
        for schedule in schedules:
            if schedule.get("status") != "已确认":
                continue
            setup_start = str(schedule.get("布展起始", ""))
            if arrival and setup_start and arrival > setup_start:
                conflicts.append({
                    "transport_id": transport.get("id"),
                    "exhibit": transport.get("展品名称", ""),
                    "arrival": arrival,
                    "schedule_id": schedule.get("id"),
                    "event": schedule.get("活动名称", ""),
                    "setup_start": setup_start,
                    "conflict": f"展品 {transport.get('展品名称', '')} 预计到达 {arrival} 晚于布展起始 {setup_start}",
                })

    return conflicts


# ---------- 执行历史重建 ----------

def booth_execution_history(booth_no: str) -> dict[str, Any]:
    """从事件日志中重建展位的完整执行历史。"""
    booth = store.find_booth(booth_no)
    events = store.event_log.for_booth(booth_no)

    # 也可能包含 booth 自身的事件
    for event in store.event_log.for_module("booth"):
        after = event.get("after") or {}
        if after.get("展位编号") == booth_no:
            if event not in events:
                events.append(event)

    events.sort(key=lambda e: e["timestamp"])

    # 汇总当前状态
    design = None
    for d in store.rows("design"):
        if str(d.get("备注说明", "")) == booth_no:
            design = d
            break

    return {
        "booth_no": booth_no,
        "booth": booth,
        "design": design,
        "events": events,
        "event_count": len(events),
        "current_safety": check_safety_gate(booth_no),
        "current_electrical": check_electrical_quota(booth_no),
        "schedule_conflicts": [c for c in detect_schedule_conflicts()
                                if booth_no in str(c)],
    }


# ---------- 幂等请求识别 ----------

def ensure_idempotent(module: str, entry_id: int, action: str) -> dict[str, Any]:
    """检查请求是否已经处理过（基于事件日志），返回已处理结果或 None。"""
    for event in reversed(store.event_log.for_module(module, entry_id)):
        if event["action"] == action:
            after = event.get("after")
            if after:
                return {"idempotent": True, "cached_result": after, "event_id": event["id"]}
    return {"idempotent": False}


# ---------- 配额综合视图 ----------

# ---------- 跨模块关联查询 ----------

def booth_venue_info(booth_no: str) -> dict[str, Any]:
    """查找展位所属的场馆信息（展位→场馆）。"""
    booth = store.find_booth(booth_no)
    if booth is None:
        return {"ok": False, "reason": f"展位 {booth_no} 不存在"}
    venue_name = str(booth.get("所属区域", ""))
    for venue in store.rows("venue"):
        if str(venue.get("场馆名称", "")) == venue_name:
            return {"ok": True, "booth": booth, "venue": venue, "venue_name": venue_name}
    return {"ok": False, "reason": f"展位 {booth_no} 的场馆 {venue_name} 不存在", "booth": booth}


def exhibitor_booth_info(exhibitor_id: int) -> dict[str, Any]:
    """查找参展商关联的展位信息（参展商→展位）。"""
    exhibitor = store.find("exhibitor", exhibitor_id)
    if exhibitor is None:
        return {"ok": False, "reason": f"参展商 {exhibitor_id} 不存在"}
    remark = str(exhibitor.get("备注说明", ""))
    booth = store.find_booth(remark) if remark else None
    return {
        "ok": True,
        "exhibitor": exhibitor,
        "booth": booth,
        "booth_no": remark,
        "linked": booth is not None,
    }


def design_booth_info(design_id: int) -> dict[str, Any]:
    """查找设计方案对应的展位信息（设计→展位）。"""
    design = store.find("design", design_id)
    if design is None:
        return {"ok": False, "reason": f"设计方案 {design_id} 不存在"}
    remark = str(design.get("备注说明", ""))
    booth = store.find_booth(remark) if remark else None
    return {
        "ok": True,
        "design": design,
        "booth": booth,
        "booth_no": remark,
        "linked": booth is not None,
    }


def material_design_info(material_id: int) -> dict[str, Any]:
    """查找物料对应的设计方案信息（物料→设计）。"""
    material = store.find("material", material_id)
    if material is None:
        return {"ok": False, "reason": f"物料 {material_id} 不存在"}
    remark = str(material.get("备注说明", ""))
    designs = store.rows("design")
    matched_design = None
    for design in designs:
        if str(design.get("备注说明", "")) == remark:
            matched_design = design
            break
    booth = store.find_booth(remark) if remark else None
    return {
        "ok": True,
        "material": material,
        "design": matched_design,
        "booth": booth,
        "booth_no": remark,
        "linked": matched_design is not None,
    }


def incident_venue_info(incident_id: int) -> dict[str, Any]:
    """查找突发事件对应的场馆信息（事件→场馆）。"""
    incident = store.find("incident", incident_id)
    if incident is None:
        return {"ok": False, "reason": f"事件记录 {incident_id} 不存在"}
    location = str(incident.get("发生位置", ""))
    matched_venue = None
    for venue in store.rows("venue"):
        if str(venue.get("场馆名称", "")) in location or location in str(venue.get("场馆名称", "")):
            matched_venue = venue
            break
    booth_no = location.split("顶部")[0] if "顶部" in location else location
    booth = store.find_booth(booth_no) if booth_no else None
    if booth and not matched_venue:
        venue_name = str(booth.get("所属区域", ""))
        for venue in store.rows("venue"):
            if str(venue.get("场馆名称", "")) == venue_name:
                matched_venue = venue
                break
    return {
        "ok": True,
        "incident": incident,
        "venue": matched_venue,
        "booth": booth,
        "linked": matched_venue is not None or booth is not None,
    }


def handover_schedule_info(handover_id: int) -> dict[str, Any]:
    """查找交场确认对应的排期信息（交场→排期）。"""
    handover = store.find("handover", handover_id)
    if handover is None:
        return {"ok": False, "reason": f"交场单 {handover_id} 不存在"}
    schedules = store.rows("schedule")
    active_schedule = None
    for schedule in schedules:
        if schedule.get("status") == "已确认":
            active_schedule = schedule
            break
    booth_no = _booth_of_handover(handover)
    booth = store.find_booth(booth_no) if booth_no else None
    return {
        "ok": True,
        "handover": handover,
        "schedule": active_schedule,
        "booth": booth,
        "linked": active_schedule is not None,
    }


def cross_module_snapshot(booth_no: str) -> dict[str, Any]:
    """跨模块全局快照：查询展位的全链路关联数据。"""
    booth = store.find_booth(booth_no)
    if booth is None:
        return {"ok": False, "reason": f"展位 {booth_no} 不存在"}

    venue_name = str(booth.get("所属区域", ""))
    venue = None
    for v in store.rows("venue"):
        if str(v.get("场馆名称", "")) == venue_name:
            venue = v
            break

    exhibitors = [e for e in store.rows("exhibitor")
                  if str(e.get("备注说明", "")) == booth_no]
    designs = [d for d in store.rows("design")
               if str(d.get("备注说明", "")) == booth_no]
    materials = [m for m in store.rows("material")
                 if str(m.get("备注说明", "")) == booth_no]
    electricals = store.booth_electrical(booth_no)
    safeties = store.booth_safety(booth_no)
    lightings = [l for l in store.rows("lighting")
                 if booth_no in str(l.get("备注说明", ""))]
    audio_visuals = [av for av in store.rows("audio_visual")
                     if booth_no in str(av.get("备注说明", ""))]
    furnitures = [f for f in store.rows("furniture")
                  if booth_no in str(f.get("备注说明", ""))]
    constructions = [c for c in store.rows("construction")
                     if booth_no in str(c.get("备注说明", ""))]
    checklists = store.booth_checklist(booth_no)
    change_orders = [co for co in store.rows("change_order")
                     if booth_no in str(co.get("影响展位", ""))]
    handovers = store.booth_handover(booth_no)
    incidents = [inc for inc in store.rows("incident")
                 if booth_no in str(inc.get("发生位置", ""))]

    return {
        "ok": True,
        "booth_no": booth_no,
        "booth": booth,
        "venue": venue,
        "exhibitors": exhibitors,
        "designs": designs,
        "materials": materials,
        "electricals": electricals,
        "safeties": safeties,
        "lightings": lightings,
        "audio_visuals": audio_visuals,
        "furnitures": furnitures,
        "constructions": constructions,
        "checklists": checklists,
        "change_orders": change_orders,
        "handovers": handovers,
        "incidents": incidents,
        "module_count": sum(1 for v in [
            booth, venue, exhibitors, designs, materials, electricals,
            safeties, lightings, audio_visuals, furnitures, constructions,
            checklists, change_orders, handovers, incidents
        ] if v),
    }


# ---------- 配额综合视图 ----------

def quota_summary() -> dict[str, Any]:
    """全场面积配额与功率配额的综合结论。"""
    venues = store.rows("venue")
    booths = store.rows("booth")
    quota_results: list[dict[str, Any]] = []

    for venue in venues:
        if venue.get("status") != "已确认":
            continue
        v_result = check_venue_capacity(int(venue.get("id", 0)))
        quota_results.append({
            "venue": venue.get("场馆名称", ""),
            "venue_id": venue.get("id"),
            **v_result,
        })

    booth_power_results: list[dict[str, Any]] = []
    for booth in booths:
        if booth.get("status") != "已确认":
            continue
        booth_no = str(booth.get("展位编号", ""))
        if booth_no:
            p_result = check_electrical_quota(booth_no)
            if p_result.get("quota"):
                booth_power_results.append(p_result)

    schedule_conflicts = detect_schedule_conflicts()
    dag_cycle = detect_cycle(store.rows("construction"))

    return {
        "area_quotas": quota_results,
        "power_quotas": booth_power_results,
        "schedule_conflicts": schedule_conflicts,
        "schedule_conflict_count": len(schedule_conflicts),
        "dag_cycle": dag_cycle,
        "dag_ok": dag_cycle is None,
        "overall_ok": all(q.get("ok", True) for q in quota_results)
                       and all(p.get("ok", True) for p in booth_power_results)
                       and len(schedule_conflicts) == 0
                       and dag_cycle is None,
    }