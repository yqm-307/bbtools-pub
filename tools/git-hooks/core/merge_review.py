"""把现场发现与推送对象里的合并清单对齐；工作树里的草稿不能放行。"""
from collections import defaultdict
import json
import unicodedata

from pushed import MERGE_REVIEW_GROUPS, load_ticket, ticket_path, validate
from runner import RuleFail

LOCATION = ("rule_id", "priority", "path", "line")


def disposition_group(priority, decision):
    if priority in ("P2", "P3"):
        return "notes"
    if priority == "P1":
        if decision == "accept":
            return "unresolved_p1"
        if decision in ("reject", "wontfix"):
            return "explained_p1"
    return None


def ticket_entries(info):
    if not ticket_path(info["tip"], info["code"]):
        return {}
    path, ticket = load_ticket(info)
    validate(path, ticket, info)
    if "merge_review" not in ticket:
        return {}
    groups = ticket["merge_review"]
    if not isinstance(groups, dict) or set(groups) != set(MERGE_REVIEW_GROUPS):
        raise RuleFail("E-TICKET-INVALID", [f"{path}: merge_review 需要待修 P1、已说明 P1、普通记录三组清单"])
    index = defaultdict(list)
    for group, entries in groups.items():
        if not isinstance(entries, list):
            raise RuleFail("E-TICKET-INVALID", [f"{path}: {group} 必须是数组"])
        for row in entries:
            if (not isinstance(row, dict) or type(row.get("line")) is not int or row["line"] < 1
                    or not all(isinstance(row.get(k), str) and row[k].strip() for k in (*LOCATION[:3], "summary"))
                    or disposition_group(row["priority"], row.get("decision")) != group):
                raise RuleFail("E-TICKET-INVALID", [f"{path}: {group} 的问题位置、描述或处理方式不合法"])
            if group != "notes" and (not isinstance(row.get("reason"), str) or not row["reason"].strip()
                    or len(unicodedata.normalize("NFKC", row["reason"])) > 240):
                raise RuleFail("E-TICKET-INVALID", [f"{path}: 每条 P1 必须写明不超过 240 字的具体理由"])
            index[tuple(row[k] for k in LOCATION)].append(row)
    return index


def ticket_p1s(info, findings, propose):
    """以票据枚举 P1，现场发现只用于对齐描述、提示漏登项，不删除历史判断。"""
    recorded = ticket_entries(info)
    by_location = defaultdict(list)
    for finding in findings:
        by_location[tuple(finding[k] for k in LOCATION)].append(finding)
    current_summaries = {}
    missing = []
    for location, current in by_location.items():
        rows = recorded.get(location, [])
        for finding in current:
            matches = rows if len(rows) == len(current) == 1 else [r for r in rows if r["summary"] == finding["summary"]]
            if len(matches) > 1:
                raise RuleFail("E-TICKET-INVALID", [f"{finding['path']}:{finding['line']} 同一条发现被重复登记"])
            if not matches:
                missing.append(finding)
            elif finding["priority"] == "P1":
                row = matches[0]
                current_summaries[location, row["summary"]] = finding["summary"]
    if missing:
        p1s = [f for f in missing if f["priority"] == "P1"]
        feedback = propose(p1s) if p1s else {}
        proposals = iter(feedback[i] for i in range(1, len(p1s) + 1))
        additions = {group: [] for group in MERGE_REVIEW_GROUPS}
        for finding in missing:
            row = {k: finding[k] for k in (*LOCATION, "summary")}
            if finding["priority"] == "P1":
                row.update(next(proposals))
            group = disposition_group(row["priority"], row.get("decision"))
            if group is None:
                raise RuleFail("E-TICKET-INVALID", ["不能为该发现生成合并记录"])
            additions[group].append(row)
        raise RuleFail("E-TICKET-MERGE-REVIEW", [
            f"代码提交 {info['code']} 的票据缺少下列记录；这是建议补入 merge_review 的内容，不是已提交票据：",
            json.dumps(additions, ensure_ascii=False, indent=2),
        ], "核对并补入相应分组，保留其他记录，单独提交票据后重试。未接受的 P1 建议可改为有理由的 reject 或 wontfix。")
    p1s = []
    for location, rows in recorded.items():
        if location[1] != "P1":
            continue
        for row in rows:
            item = {k: row[k] for k in (*LOCATION, "decision", "reason")}
            item["ticket_summary"] = row["summary"]
            live_summary = current_summaries.get((location, row["summary"]))
            item["summary"] = live_summary or row["summary"]
            if live_summary is None:
                item["source"] = "ticket"
            p1s.append(item)
    return sorted(p1s, key=lambda item: (item["path"], item["line"], item["rule_id"], item["ticket_summary"]))
