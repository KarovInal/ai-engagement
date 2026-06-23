#!/usr/bin/env python3
"""AI coding-tool adoption analyzer (Claude Code + Codex + Cursor).

Reads local session logs for each supported tool, computes a period-slice
adoption report per tool, scores it, grades it, gives conditional feedback,
and renders a single self-contained HTML dashboard with a tab per tool.

Data sources:
    Claude Code — ~/.claude/projects/<project>/*.jsonl
    Codex       — ~/.codex/sessions/ГГГГ/ММ/ДД/rollout-*.jsonl
    Cursor      — ~/.cursor/projects/*/agent-transcripts/**/*.jsonl

A tab is shown only for tools that have activity in the period. If no tool has
any activity, a single placeholder explains where we looked.

Usage:
    python3 cc-adoption.py                 # current month
    python3 cc-adoption.py --month 2026-05 # a specific month (YYYY-MM)
    python3 cc-adoption.py --week          # last 7 days
    python3 cc-adoption.py --days 14       # last N days
    python3 cc-adoption.py --open          # also open the HTML in a browser
"""

import argparse
import calendar
import collections
import datetime as dt
import glob
import html
import json
import os
import re
import sys
import webbrowser

CC_DIR = os.path.expanduser("~/.claude/projects")
CODEX_DIR = os.path.expanduser("~/.codex/sessions")
CURSOR_DIR = os.path.expanduser("~/.cursor/projects")

RU_MONTHS_NOM = ["", "Январь", "Февраль", "Март", "Апрель", "Май", "Июнь",
                 "Июль", "Август", "Сентябрь", "Октябрь", "Ноябрь", "Декабрь"]
RU_MONTHS_GEN = ["", "января", "февраля", "марта", "апреля", "мая", "июня",
                 "июля", "августа", "сентября", "октября", "ноября", "декабря"]
# HTML reports are written next to this script (override with --out).
OUT_DIR = os.path.dirname(os.path.abspath(__file__))

# --- scoring dimensions: (values-key, label, signal-desc, max points, threshold, tooltip)
# Each tool uses the subset of dimensions that match its primitives.
DIMS_CC = [
    ("active_days", "Активность", "активных дней", 20, 15,
     "Уникальные календарные дни, в которые была хотя бы одна сессия с Claude Code."),
    ("tool_calls", "Объём", "всего вызовов инструментов", 20, 800,
     "Суммарное число вызовов инструментов (Bash, Edit, Read, Write и т.д.) за период."),
    ("projects", "Охват", "разных проектов", 10, 5,
     "Число различных репозиториев/папок, в которых использовался Claude Code."),
    ("distinct_tools", "Разнообразие инструментов", "разных типов инструментов", 10, 10,
     "Сколько различных типов инструментов было задействовано хотя бы раз."),
    ("skill_calls", "Навыки (skills)", "вызовов навыков", 15, 10,
     "Сколько раз вызывались навыки/skills (например /code-review, /plan, /database-migrations)."),
    ("workflow_calls", "Воркфлоу", "запусков воркфлоу", 10, 3,
     "Запуски многоагентных workflow-оркестраций (инструмент Workflow)."),
    ("agent_calls", "Субагенты", "делегирований субагентам", 5, 5,
     "Сколько раз работа делегировалась субагентам (Explore, Plan и др.)."),
    ("advanced", "Продвинутое", "MCP + режим планирования", 10, 10,
     "Сумма вызовов MCP-инструментов и выходов из режима планирования (ExitPlanMode)."),
]

DIMS_CODEX = [
    ("active_days", "Активность", "активных дней", 20, 15,
     "Уникальные календарные дни, в которые была хотя бы одна сессия с Codex."),
    ("tool_calls", "Объём", "всего вызовов инструментов", 25, 600,
     "Суммарное число вызовов инструментов (shell, apply_patch, web_search и т.д.) за период."),
    ("projects", "Охват", "разных проектов", 15, 5,
     "Число различных репозиториев/папок, в которых использовался Codex."),
    ("distinct_tools", "Разнообразие инструментов", "разных типов инструментов", 10, 8,
     "Сколько различных типов инструментов было задействовано хотя бы раз."),
    ("skill_calls", "Навыки (skills)", "вызовов навыков", 10, 5,
     "Сколько раз вызывались навыки/skills Codex."),
    ("planmode_calls", "Планирование", "ходов в режиме плана", 10, 5,
     "Ходы, запущенные в режиме планирования Codex (collaboration mode «plan»), "
     "и сформированные планы."),
    ("mcp_calls", "MCP", "вызовов MCP-инструментов", 10, 8,
     "Вызовы инструментов, подключённых через MCP-серверы."),
]

DIMS_CURSOR = [
    ("active_days", "Активность", "активных дней", 20, 15,
     "Уникальные календарные дни, в которые была хотя бы одна сессия с Cursor."),
    ("tool_calls", "Объём", "всего вызовов инструментов", 25, 600,
     "Суммарное число вызовов инструментов (Read, Shell, ApplyPatch, MCP и т.д.) за период."),
    ("projects", "Охват", "разных проектов", 10, 5,
     "Число различных репозиториев/папок, в которых использовался Cursor."),
    ("distinct_tools", "Разнообразие инструментов", "разных типов инструментов", 10, 10,
     "Сколько различных типов инструментов было задействовано хотя бы раз."),
    ("skill_calls", "Навыки (skills)", "обнаруженных обращений к навыкам", 10, 5,
     "Cursor не пишет отдельный Skill-вызов; здесь считаются обращения к SKILL.md и skill-папкам."),
    ("agent_calls", "Субагенты", "делегирований субагентам", 10, 5,
     "Сколько раз работа делегировалась Cursor-субагентам через Task."),
    ("mcp_calls", "MCP", "вызовов MCP-инструментов", 10, 8,
     "Вызовы инструментов, подключённых через MCP-серверы."),
    ("workflow_calls", "Автоматизации", "запусков Cursor automation", 5, 3,
     "Вызовы Cursor automation через cursor-app-control.open_automation, если они встречались в диалоге."),
]

GRADE_BANDS = [
    (75, "Высокая вовлечённость", "high",
     "Широкое и частое использование во многих проектах: активно задействованы "
     "навыки, воркфлоу/планирование, субагенты и MCP."),
    (40, "Средняя вовлечённость", "mid",
     "Стабильное ежедневное использование и хороший объём, но слабо используются "
     "усилители (навыки / воркфлоу / субагенты / планирование / MCP)."),
    (0, "Низкая вовлечённость", "low",
     "В основном базовые edit/read/shell, мало навыков, воркфлоу, субагентов, "
     "планирования и MCP."),
]


def parse_ts(s):
    """Parse an ISO-8601 UTC timestamp into a local-time datetime, or None."""
    if not s:
        return None
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        d = dt.datetime.fromisoformat(s)
        if d.tzinfo is None:
            d = d.replace(tzinfo=dt.timezone.utc)
        return d.astimezone()  # local tz
    except Exception:
        return None


def new_aggregate():
    return {
        "tool_calls": 0,
        "tools": collections.Counter(),
        "skills": collections.Counter(),
        "skill_calls": 0,
        "workflow_calls": 0,
        "agent_calls": 0,
        "mcp_calls": 0,
        "planmode_calls": 0,
        "tok_in": 0,
        "tok_out": 0,
        "tok_cache_read": 0,
        "tok_cache_create": 0,
        "models": collections.Counter(),
        "active_dates": set(),
        "projects": set(),
        "sessions": set(),
        "sessions_per_date": collections.defaultdict(set),
        "files_found": 0,   # session files that exist at all (any date)
    }


def mark_active(m, date, project, session_id):
    day = date.strftime("%Y-%m-%d")
    m["active_dates"].add(day)
    if project:
        m["projects"].add(project)
    m["sessions"].add((project, session_id))
    m["sessions_per_date"][day].add((project, session_id))


def collect_cc(match):
    """Aggregate Claude Code session logs for dates where match(date) is True."""
    m = new_aggregate()
    files = glob.glob(os.path.join(CC_DIR, "*", "*.jsonl"))
    for fp in files:
        m["files_found"] += 1
        project = os.path.basename(os.path.dirname(fp))
        session_id = os.path.basename(fp)
        try:
            fh = open(fp, "r", encoding="utf-8", errors="replace")
        except OSError:
            continue
        with fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    o = json.loads(line)
                except Exception:
                    continue
                if o.get("type") != "assistant":
                    continue
                date = parse_ts(o.get("timestamp"))
                if date is None or not match(date):
                    continue

                mark_active(m, date, project, session_id)

                msg = o.get("message", {}) or {}
                model = msg.get("model")
                if model and model != "<synthetic>":
                    m["models"][model] += 1
                    u = msg.get("usage") or {}
                    m["tok_in"] += u.get("input_tokens") or 0
                    m["tok_out"] += u.get("output_tokens") or 0
                    m["tok_cache_read"] += u.get("cache_read_input_tokens") or 0
                    m["tok_cache_create"] += u.get("cache_creation_input_tokens") or 0

                for b in msg.get("content", []) or []:
                    if not isinstance(b, dict) or b.get("type") != "tool_use":
                        continue
                    name = b.get("name") or "?"
                    m["tool_calls"] += 1
                    m["tools"][name] += 1
                    if name == "Skill":
                        m["skill_calls"] += 1
                        sk = (b.get("input") or {}).get("skill") or "?"
                        m["skills"][sk] += 1
                    elif name == "Workflow":
                        m["workflow_calls"] += 1
                    elif name == "Agent":
                        m["agent_calls"] += 1
                    elif name == "ExitPlanMode":
                        m["planmode_calls"] += 1
                    if name.startswith("mcp__"):
                        m["mcp_calls"] += 1
    return m


# Codex response_item payload types that represent a tool/command invocation.
CODEX_TOOL_TYPES = {
    "function_call", "local_shell_call", "custom_tool_call", "web_search_call",
    "tool_search_call",
}


def codex_tool_name(rt, p):
    """Readable tool name for a Codex tool-call response item."""
    if rt == "local_shell_call":
        return "shell"
    if rt == "web_search_call":
        return "web_search"
    name = p.get("name")
    if name:
        return name
    # function_call may nest the name under arguments-less shapes
    return rt


SKILL_PATH_RE = re.compile(r"((?:~|/)[^\s\"']*SKILL\.md)")


def skill_name_from_path(path):
    """Return a readable skill name when a path targets a skill file or folder."""
    if not path:
        return None
    norm = os.path.normpath(os.path.expanduser(str(path)))
    parts = norm.split(os.sep)
    if os.path.basename(norm) == "SKILL.md":
        parent = os.path.basename(os.path.dirname(norm))
        return parent or "SKILL.md"
    if ".cursor" in parts and "skills" in parts:
        i = parts.index("skills")
        if i + 1 < len(parts):
            return parts[i + 1]
    if ".claude" in parts and "skills" in parts:
        i = parts.index("skills")
        if i + 1 < len(parts):
            return parts[i + 1]
    if ".codex" in parts and "skills" in parts:
        i = parts.index("skills")
        if i + 1 < len(parts):
            return parts[i + 1]
    if "skills" in parts and "canonical" in parts:
        i = parts.index("canonical")
        if i + 1 < len(parts):
            return parts[i + 1]
    if any(part.startswith("skills-") for part in parts):
        return os.path.basename(norm.rstrip(os.sep)) or norm
    return None


def iter_strings(value):
    """Yield every string nested inside a JSON-like value."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from iter_strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from iter_strings(item)


def codex_tool_skill(p):
    """Detect Codex skill usage from function-call arguments that read SKILL.md."""
    args = p.get("arguments")
    values = [args]
    if isinstance(args, str):
        try:
            values.append(json.loads(args))
        except Exception:
            pass
    for text in iter_strings(values):
        for path in SKILL_PATH_RE.findall(text):
            skill = skill_name_from_path(path)
            if skill:
                return skill
    return None


def collect_codex(match):
    """Aggregate Codex rollout logs for dates where match(date) is True."""
    m = new_aggregate()
    plan_turns = set()  # turn_ids counted as plan-mode (dedup task_started vs Plan item)
    files = glob.glob(os.path.join(CODEX_DIR, "*", "*", "*", "rollout-*.jsonl"))
    for fp in files:
        m["files_found"] += 1
        session_id = os.path.basename(fp)
        project = None  # resolved from session_meta / turn_context cwd
        try:
            fh = open(fp, "r", encoding="utf-8", errors="replace")
        except OSError:
            continue
        with fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    o = json.loads(line)
                except Exception:
                    continue
                t = o.get("type")
                p = o.get("payload", {}) or {}
                date = parse_ts(o.get("timestamp"))

                # Setup lines carry the session's cwd (always tracked, ungated) and
                # the active model (counted per turn when it falls in the period).
                if t in ("session_meta", "turn_context"):
                    cwd = p.get("cwd")
                    if cwd:
                        project = os.path.basename(cwd.rstrip("/")) or cwd
                    model = p.get("model")
                    if model and date is not None and match(date):
                        m["models"][model] += 1
                    continue

                if date is None or not match(date):
                    continue

                if t == "response_item":
                    rt = p.get("type")
                    if rt == "message":
                        mark_active(m, date, project, session_id)
                        continue
                    if rt in CODEX_TOOL_TYPES:
                        mark_active(m, date, project, session_id)
                        name = codex_tool_name(rt, p)
                        low = name.lower()
                        m["tool_calls"] += 1
                        # Codex marks MCP tools via a `namespace: "mcp__<server>"`
                        # field (the bare tool name has no mcp__ prefix). Normalize
                        # to a `mcp__<server>__<tool>` key so it groups by server
                        # like Claude's MCP tools do.
                        namespace = p.get("namespace") or ""
                        if namespace.startswith("mcp__"):
                            server = namespace[len("mcp__"):]
                            m["mcp_calls"] += 1
                            m["tools"][f"mcp__{server}__{name}"] += 1
                        elif name.startswith("mcp__") or low.startswith("mcp."):
                            m["mcp_calls"] += 1
                            m["tools"][name] += 1
                        else:
                            m["tools"][name] += 1
                            if name == "update_plan":
                                _add_plan_turn(m, plan_turns, p.get("call_id") or id(p))
                            skill = codex_tool_skill(p)
                            if skill:
                                m["skill_calls"] += 1
                                m["skills"][skill] += 1
                            elif "skill" in low:
                                m["skill_calls"] += 1
                                m["skills"][name] += 1
                    continue

                if t == "event_msg":
                    et = p.get("type")
                    if et == "token_count":
                        mark_active(m, date, project, session_id)
                        info = p.get("info") or p
                        last = info.get("last_token_usage") or {}
                        inp = last.get("input_tokens") or 0
                        cached = last.get("cached_input_tokens") or 0
                        out = last.get("output_tokens") or 0
                        # Codex input_tokens usually includes cached; split it out
                        # to mirror Claude's (input excludes cache-read) accounting.
                        m["tok_in"] += max(0, inp - cached)
                        m["tok_cache_read"] += cached
                        m["tok_out"] += out
                    elif et == "task_started":
                        mark_active(m, date, project, session_id)
                        # plan mode is recorded on the turn, not as a tool call
                        if p.get("collaboration_mode_kind") == "plan":
                            _add_plan_turn(m, plan_turns, p.get("turn_id"))
                    elif et == "item_completed":
                        mark_active(m, date, project, session_id)
                        # a produced plan artifact also counts the turn as plan-mode
                        if (p.get("item") or {}).get("type") == "Plan":
                            _add_plan_turn(m, plan_turns, p.get("turn_id"))
                    elif et in ("user_message", "agent_message", "task_complete"):
                        mark_active(m, date, project, session_id)
    return m


CURSOR_TIMESTAMP_RE = re.compile(r"<timestamp>(.*?)</timestamp>", re.S)
CURSOR_MONTHS = {
    "Jan": 1, "January": 1,
    "Feb": 2, "February": 2,
    "Mar": 3, "March": 3,
    "Apr": 4, "April": 4,
    "May": 5,
    "Jun": 6, "June": 6,
    "Jul": 7, "July": 7,
    "Aug": 8, "August": 8,
    "Sep": 9, "Sept": 9, "September": 9,
    "Oct": 10, "October": 10,
    "Nov": 11, "November": 11,
    "Dec": 12, "December": 12,
}


def parse_cursor_timestamp(text):
    """Parse Cursor's embedded user-message timestamp, or return None."""
    if not text:
        return None
    m = CURSOR_TIMESTAMP_RE.search(text)
    if not m:
        return None
    raw = " ".join(m.group(1).strip().split())
    mm = re.search(
        r"(?:\w+,\s*)?([A-Za-z]+)\s+(\d{1,2}),\s+(\d{4}),\s+"
        r"(\d{1,2}):(\d{2})\s+(AM|PM)\s+\(UTC([+-]\d{1,2})(?::?(\d{2}))?\)",
        raw,
    )
    if not mm:
        return None
    mon = CURSOR_MONTHS.get(mm.group(1))
    if not mon:
        return None
    hour = int(mm.group(4))
    if mm.group(6) == "PM" and hour != 12:
        hour += 12
    elif mm.group(6) == "AM" and hour == 12:
        hour = 0
    offset_h = int(mm.group(7))
    offset_m = int(mm.group(8) or 0)
    sign = 1 if offset_h >= 0 else -1
    tz = dt.timezone(dt.timedelta(hours=offset_h, minutes=sign * offset_m))
    try:
        parsed = dt.datetime(
            int(mm.group(3)), mon, int(mm.group(2)), hour, int(mm.group(5)), tzinfo=tz)
    except ValueError:
        return None
    return parsed.astimezone()


def cursor_project_from_path(path):
    """Best-effort project name from a Cursor transcript or tool-input path."""
    if not path:
        return None
    norm = os.path.normpath(os.path.expanduser(str(path)))
    parts = norm.split(os.sep)
    if "workspace" in parts:
        i = parts.index("workspace")
        if i + 1 < len(parts):
            return parts[i + 1]
    if "projects" in parts and "agent-transcripts" in parts:
        i = parts.index("projects")
        if i + 1 < len(parts):
            return parts[i + 1]
    if os.path.isabs(norm):
        return os.path.basename(norm.rstrip(os.sep)) or norm
    return None


def cursor_project_from_tool_input(inp, fallback):
    """Resolve project from common Cursor tool input shapes."""
    if not isinstance(inp, dict):
        return fallback
    for key in ("path", "target_directory", "working_directory", "target_notebook"):
        val = inp.get(key)
        if isinstance(val, str):
            project = cursor_project_from_path(val)
            if project:
                return project
    return fallback


def cursor_skill_name(path):
    """Return a readable skill name when a Cursor tool input targets skill files."""
    return skill_name_from_path(path)


def cursor_tool_skill(inp):
    """Detect skill usage from Cursor Read/ReadFile-style tool inputs."""
    if not isinstance(inp, dict):
        return None
    for key in ("path", "target_notebook", "target_directory"):
        val = inp.get(key)
        if isinstance(val, str):
            skill = cursor_skill_name(val)
            if skill:
                return skill
    return None


def cursor_latest_timestamp_in_file(fp):
    """Best-effort latest embedded Cursor timestamp in a transcript file."""
    latest = None
    try:
        fh = open(fp, "r", encoding="utf-8", errors="replace")
    except OSError:
        return None
    with fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                o = json.loads(line)
            except Exception:
                continue
            if o.get("role") != "user":
                continue
            msg = o.get("message", {}) or {}
            for b in msg.get("content", []) or []:
                if isinstance(b, dict) and b.get("type") == "text":
                    date = parse_cursor_timestamp(b.get("text"))
                    if date is not None:
                        latest = date
    return latest


def cursor_fallback_date(fp):
    """Use mtime fallback for parent chats; subagents inherit parent timestamps."""
    if f"{os.sep}subagents{os.sep}" in fp:
        parent_dir = os.path.dirname(os.path.dirname(fp))
        parent_id = os.path.basename(parent_dir)
        parent_fp = os.path.join(parent_dir, f"{parent_id}.jsonl")
        return cursor_latest_timestamp_in_file(parent_fp)
    try:
        return dt.datetime.fromtimestamp(os.path.getmtime(fp)).astimezone()
    except OSError:
        return None


def collect_cursor(match):
    """Aggregate Cursor agent transcripts for dates where match(date) is True."""
    m = new_aggregate()
    files = glob.glob(os.path.join(CURSOR_DIR, "*", "agent-transcripts", "**", "*.jsonl"),
                      recursive=True)
    for fp in files:
        m["files_found"] += 1
        file_project = cursor_project_from_path(fp)
        project = file_project
        session_id = os.path.basename(fp)
        fallback_date = cursor_fallback_date(fp)
        current_date = fallback_date if fallback_date is not None and match(fallback_date) else None
        try:
            fh = open(fp, "r", encoding="utf-8", errors="replace")
        except OSError:
            continue
        with fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    o = json.loads(line)
                except Exception:
                    continue
                msg = o.get("message", {}) or {}
                content = msg.get("content", []) or []
                if o.get("role") == "user":
                    for b in content:
                        if isinstance(b, dict) and b.get("type") == "text":
                            date = parse_cursor_timestamp(b.get("text"))
                            if date is not None:
                                current_date = date
                                break
                    continue
                if o.get("role") != "assistant":
                    continue

                date = current_date or fallback_date
                if date is None or not match(date):
                    continue

                did_mark = False
                for b in content:
                    if not isinstance(b, dict) or b.get("type") != "tool_use":
                        continue
                    inp = b.get("input") or {}
                    project = cursor_project_from_tool_input(inp, project)
                    if not did_mark:
                        mark_active(m, date, file_project, session_id)
                        did_mark = True

                    name = b.get("name") or "?"
                    if project and project != file_project:
                        m["projects"].add(project)
                    m["tool_calls"] += 1
                    if name == "CallMcpTool":
                        server = inp.get("server") or "?"
                        tool_name = inp.get("toolName") or "?"
                        m["mcp_calls"] += 1
                        m["tools"][f"mcp__{server}__{tool_name}"] += 1
                        if tool_name == "open_automation":
                            m["workflow_calls"] += 1
                        continue

                    m["tools"][name] += 1
                    if name == "Task":
                        m["agent_calls"] += 1
                    if name in ("Read", "ReadFile", "Glob"):
                        skill = cursor_tool_skill(inp)
                        if skill:
                            m["skill_calls"] += 1
                            m["skills"][skill] += 1
    return m


UNKNOWN_TURN = object()


def _add_plan_turn(m, plan_turns, turn_id):
    """Count a turn as plan-mode once, even if signalled by more than one event."""
    key = turn_id if turn_id is not None else UNKNOWN_TURN
    if key in plan_turns:
        return
    plan_turns.add(key)
    m["planmode_calls"] += 1


def has_data(m):
    """A tool counts as 'has analytics' if it had any in-period activity."""
    return len(m["active_dates"]) > 0 or m["tool_calls"] > 0 or m["sessions"]


def derive(m, dims, period_days=30):
    """Turn raw aggregates into reported metrics + score dimensions.

    Thresholds are tuned for a ~30-day month and scaled to the period length so
    the 0-100 score stays comparable across week/month windows."""
    scale = max(period_days / 30.0, 0.05)
    active_days = len(m["active_dates"])
    total_sessions = len(m["sessions"])
    avg_daily_convos = (total_sessions / active_days) if active_days else 0.0
    total_tokens = (m["tok_in"] + m["tok_out"]
                    + m["tok_cache_read"] + m["tok_cache_create"])

    values = {
        "active_days": active_days,
        "tool_calls": m["tool_calls"],
        "projects": len(m["projects"]),
        "distinct_tools": len(m["tools"]),
        "skill_calls": m["skill_calls"],
        "workflow_calls": m["workflow_calls"],
        "agent_calls": m["agent_calls"],
        "mcp_calls": m["mcp_calls"],
        "planmode_calls": m["planmode_calls"],
        "advanced": m["mcp_calls"] + m["planmode_calls"],
    }

    breakdown = []
    score = 0.0
    for key, label, desc, maxpts, thr, tip in dims:
        val = values.get(key, 0)
        thr_s = max(1, round(thr * scale))
        pts = min(maxpts, (val / thr_s) * maxpts) if thr_s else 0
        score += pts
        breakdown.append({
            "key": key, "label": label, "desc": desc, "tip": tip,
            "value": val, "threshold": thr_s, "max": maxpts,
            "points": round(pts, 1),
        })
    score = round(score)

    grade = None
    for floor, name, css, blurb in GRADE_BANDS:
        if score >= floor:
            grade = {"name": name, "css": css, "blurb": blurb, "floor": floor}
            break

    return {
        "active_days": active_days,
        "total_sessions": total_sessions,
        "avg_daily_convos": avg_daily_convos,
        "total_tokens": total_tokens,
        "values": values,
        "breakdown": breakdown,
        "score": score,
        "grade": grade,
    }


def feedback(source_key, m, d, period_word="за месяц"):
    """Conditional, actionable feedback — only for underperforming dimensions.

    Driven by the tool's own breakdown so advice only mentions primitives the
    tool actually has."""
    v = d["values"]
    thr = {row["key"]: row["threshold"] for row in d["breakdown"]}
    keys = set(thr)
    out = []
    tool_names = {"cc": "Claude Code", "codex": "Codex", "cursor": "Cursor"}
    tool = tool_names.get(source_key, "инструмент")

    if "skill_calls" in keys:
        if v["skill_calls"] == 0:
            if source_key == "cursor":
                out.append("В Cursor не обнаружены обращения к SKILL.md. Для повторяемых сценариев "
                           "просите агента использовать подходящий skill — это делает работу "
                           "более воспроизводимой.")
            else:
                out.append(f"Вы ни разу не вызвали навык {period_word}. Навыки кодируют "
                           "повторяемые сценарии — попробуйте навык в следующей рутинной задаче.")
        elif v["skill_calls"] < thr["skill_calls"]:
            out.append(f"Всего {v['skill_calls']} вызов(а/ов) навыков {period_word}. "
                       "Опирайтесь на навыки чаще в повторяющихся задачах для единообразия.")

    if "workflow_calls" in keys and v["workflow_calls"] == 0:
        if source_key == "cursor":
            out.append("Cursor automation не запускались. Если задача повторяется, "
                       "можно оформить её через Automations UI и вызывать из диалога.")
        else:
            out.append("Многоагентные воркфлоу не использовались. Для аудитов, миграций "
                       "и больших ревью оркестрация субагентов охватывает гораздо больше — "
                       "скажите «используй workflow».")

    if "agent_calls" in keys:
        if v["agent_calls"] == 0:
            out.append("Вы не делегировали работу субагентам. Используйте агента Explore "
                       "для широких поисков, чтобы основной контекст оставался "
                       "сфокусированным на самой задаче.")
        elif v["agent_calls"] < thr["agent_calls"]:
            out.append(f"Всего {v['agent_calls']} делегирование(й) субагентам. "
                       "Распараллеливайте независимые поиски/ревью между агентами, "
                       "чтобы двигаться быстрее.")

    # planning: CC has plan mode (inside 'advanced'); Codex has update_plan as its own dim
    if source_key == "cc" and m["planmode_calls"] == 0:
        out.append("Не было сессий в режиме планирования. Для многофайловых или "
                   "архитектурных изменений сначала план (и его утверждение) снижает "
                   "переделки.")
    if source_key != "cursor" and "planmode_calls" in keys and v["planmode_calls"] < thr["planmode_calls"]:
        out.append("Планирование (update_plan) использовалось мало. Для многошаговых "
                   "задач явный план помогает Codex держать курс и снижает переделки.")

    if "active_days" in keys and v["active_days"] < thr["active_days"]:
        out.append(f"Активность была в {v['active_days']} дн. ({period_word}). Более "
                   f"регулярное использование {tool} накапливает эффект — берите его "
                   "и для мелких задач.")

    if "tool_calls" in keys and v["tool_calls"] < thr["tool_calls"]:
        out.append(f"{v['tool_calls']} вызовов инструментов {period_word} — есть запас, "
                   "чтобы передавать больше механической работы (правки, поиски, запуски).")

    if "projects" in keys and v["projects"] < thr["projects"]:
        out.append(f"Использование в {v['projects']} проект(ах). Внедрение {tool} "
                   "в большее число репозиториев расширяет отдачу.")

    if "mcp_calls" in keys and v["mcp_calls"] == 0:
        out.append("MCP-инструменты не использовались. Подключение Linear/Figma/Chrome "
                   "DevTools позволяет агенту действовать прямо в вашем стеке.")
    elif source_key == "cc" and m["mcp_calls"] == 0:
        out.append("MCP-инструменты не использовались. Подключение Linear/Figma/Chrome "
                   "DevTools позволяет Claude действовать прямо в вашем стеке.")

    return out


def bar_list(counter, total, n=5):
    rows = []
    for label, cnt in counter.most_common(n):
        pct = (cnt / total * 100) if total else 0
        rows.append((label, cnt, pct))
    return rows


def fmt_int(n):
    return f"{n:,}"


def mcp_label(name):
    """mcp__plugin_linear_linear__get_issue → 'linear: get_issue';
    mcp__plugin_chrome-devtools-mcp_chrome-devtools__click → 'chrome-devtools: click'."""
    s = name[len("mcp__"):] if name.startswith("mcp__") else name
    parts = s.split("__")
    seg = parts[0]
    if seg.startswith("plugin_"):
        server = seg[len("plugin_"):].split("_")[-1]
    else:
        server = seg
    tool = parts[1] if len(parts) > 1 else ""
    return f"{server}: {tool}" if tool else server


def fmt_compact(n):
    """Short token count: 1 234 → 1,2 тыс. · 9.7e8 → 967,7 млн · 1.2e9 → 1,2 млрд."""
    n = int(n)
    if abs(n) >= 1_000_000_000:
        s = f"{n / 1_000_000_000:.1f} млрд"
    elif abs(n) >= 1_000_000:
        s = f"{n / 1_000_000:.1f} млн"
    elif abs(n) >= 1_000:
        s = f"{n / 1_000:.1f} тыс."
    else:
        return str(n)
    return s.replace(".", ",")


def info_span(tip):
    return f'<span class="info" data-tip="{html.escape(tip)}">i</span>'


def render_panel(source, period, m, d):
    """Render the inner dashboard for one tool (everything inside its tab)."""
    e = html.escape
    g = d["grade"]
    score = d["score"]
    word = period["word"]
    skey = source["key"]
    sname = source["name"]

    # render mcp__server__tool keys readably (e.g. "Context7: query_docs")
    tool_rows = [(mcp_label(lbl) if str(lbl).startswith("mcp__") else lbl, c, p)
                 for lbl, c, p in bar_list(m["tools"], m["tool_calls"], 5)]
    skill_rows = bar_list(m["skills"], m["skill_calls"], 5)
    max_tool = tool_rows[0][1] if tool_rows else 1
    max_skill = skill_rows[0][1] if skill_rows else 1

    def bars(rows, maxv, empty):
        if not rows:
            return f'<p class="empty">{empty}</p>'
        out = []
        for label, cnt, pct in rows:
            w = (cnt / maxv * 100) if maxv else 0
            out.append(
                f'<div class="bar-row"><span class="bar-label" title="{e(str(label))}">{e(str(label))}</span>'
                f'<span class="bar-track"><span class="bar-fill" style="width:{w:.0f}%"></span></span>'
                f'<span class="bar-val">{fmt_int(cnt)} <em>({pct:.0f}%)</em></span></div>'
            )
        return "\n".join(out)

    # score breakdown
    brk = []
    for row in d["breakdown"]:
        ratio = row["points"] / row["max"] if row["max"] else 0
        cls = "good" if ratio >= 0.75 else ("warn" if ratio >= 0.4 else "bad")
        brk.append(
            f'<tr><td>{e(row["label"])}{info_span(row["tip"])}<span class="sub">{e(row["desc"])}</span></td>'
            f'<td class="num">{fmt_int(row["value"])}</td>'
            f'<td class="num muted">{fmt_int(row["threshold"])}</td>'
            f'<td class="num"><span class="pts {cls}">{row["points"]:g} / {row["max"]}</span></td></tr>'
        )
    brk_html = "\n".join(brk)

    # feedback
    fb = feedback(skey, m, d, word)
    if fb:
        fb_html = "<ul class='fb'>" + "".join(f"<li>{e(item)}</li>" for item in fb) + "</ul>"
        fb_intro = "Точечные рекомендации, чтобы повысить вовлечённость:"
    else:
        fb_html = (f"<p class='allgood'>✅ Слабых мест {word} нет — вы используете "
                   f"{e(sname)} широко и глубоко. Так держать.</p>")
        fb_intro = ""

    # highlight chips per tool
    if skey == "cc":
        chip_specs = [("Воркфлоу", m["workflow_calls"]), ("Навыки", m["skill_calls"])]
    elif skey == "cursor":
        chip_specs = [("Навыки", m["skill_calls"]), ("MCP", m["mcp_calls"]),
                      ("Субагенты", m["agent_calls"]), ("Автоматизации", m["workflow_calls"])]
    else:
        chip_specs = [("Навыки", m["skill_calls"]), ("Планирование", m["planmode_calls"]),
                      ("MCP", m["mcp_calls"])]
    chips = "".join(
        (f'<span class="chip yes">{e(lbl)}: ДА · {cnt}</span>' if cnt
         else f'<span class="chip no">{e(lbl)}: НЕТ</span>')
        for lbl, cnt in chip_specs
    )

    # kanban kit
    kit, idx = [], 0
    for skn, c in m["skills"].most_common():
        kit.append((idx, "skill", "навык", skn, c)); idx += 1
    mcp_servers = collections.Counter()
    for name, c in m["tools"].items():
        if name.startswith("mcp__"):
            mcp_servers[mcp_label(name).split(":", 1)[0].strip()] += c
    for srv, c in mcp_servers.most_common():
        kit.append((idx, "mcp", "mcp", srv, c)); idx += 1
    if skey == "cc":
        if m["workflow_calls"]:
            kit.append((idx, "workflow", "workflow", "Workflow (оркестрация субагентов)", m["workflow_calls"])); idx += 1
        if m["agent_calls"]:
            kit.append((idx, "agent", "агент", "Субагенты (Agent)", m["agent_calls"])); idx += 1
    elif skey == "cursor":
        if m["workflow_calls"]:
            kit.append((idx, "workflow", "automation", "Cursor Automations", m["workflow_calls"])); idx += 1
        if m["agent_calls"]:
            kit.append((idx, "agent", "агент", "Субагенты (Task)", m["agent_calls"])); idx += 1
    cards = "\n".join(
        f'<div class="kcard t-{t}" data-id="{skey}-item-{i}" title="Кликните, чтобы перенести">'
        f'<span class="ktag">{e(tag)}</span>'
        f'<span class="kname" title="{e(str(name))}">{e(str(name))}</span>'
        f'<span class="kcount">×{c}</span></div>'
        for i, t, tag, name, c in kit
    ) or '<p class="empty">За период нет навыков, MCP-инструментов или воркфлоу.</p>'

    # gauge (inline conic gradient so shared CSS stays static)
    deg = round(score / 100 * 360)
    gauge_color = {"high": "#34d399", "mid": "#fbbf24", "low": "#f87171"}[g["css"]]
    gauge_bg = f"background:conic-gradient({gauge_color} 0deg {deg}deg,#1f2738 {deg}deg 360deg)"

    # token breakdown
    toks = [
        ("Ввод", m["tok_in"], "Новые входные токены, отправленные модели (без кеша)."),
        ("Вывод", m["tok_out"], "Токены, сгенерированные моделью в ответах."),
        ("Чтение кеша", m["tok_cache_read"], "Повторное чтение закешированного контекста."),
        ("Создание кеша", m["tok_cache_create"], "Токены, записанные в кеш промптов."),
    ]
    tok_html = "".join(
        f'<div class="tok"><span class="tok-n" title="{fmt_int(v)}">{fmt_compact(v)}</span>'
        f'<span class="tok-l">{lbl}{info_span(tip)}</span></div>' for lbl, v, tip in toks)

    models = ", ".join(f"{e(k)} ({fmt_int(v)})" for k, v in m["models"].most_common(4)) or "—"
    avg = d["avg_daily_convos"]
    avg_tok = (fmt_compact(int(d["total_tokens"] / d["active_days"]))
               if d["active_days"] else 0)

    tip_avg = ("Среднее число сессий в активный день: всего сессий за период "
               "разделить на число дней с активностью.")
    tip_tool = "Суммарное число вызовов всех инструментов за период."
    tip_tok = ("Все обработанные токены: ввод + вывод + создание кеша + чтение кеша. "
               "Большую долю обычно составляет чтение кеша (повторное чтение контекста).")
    tip_days = "Календарные дни с хотя бы одной сессией; рядом — общее число сессий за период."

    return f"""
  <p class="muted panel-models">Модели: {models}</p>
  <div class="head">
    <div class="gauge" style="{gauge_bg}"><span class="val">{score}</span><span class="max">/ 100</span></div>
    <div>
      <div class="muted">Балл вовлечённости</div>
      <div class="grade-badge {g['css']}">{e(g['name'])}</div>
      <p class="muted" style="max-width:480px; margin:10px 0 0">{e(g['blurb'])}</p>
    </div>
  </div>

  <div class="cards">
    <div class="card"><div class="big">{avg:.1f}</div><div class="lbl">Среднее число сессий в день{info_span(tip_avg)}</div></div>
    <div class="card"><div class="big">{fmt_int(m['tool_calls'])}</div><div class="lbl">Всего вызовов инструментов{info_span(tip_tool)}</div></div>
    <div class="card"><div class="big" title="{fmt_int(d['total_tokens'])}">{fmt_compact(d['total_tokens'])}</div><div class="lbl">Всего токенов{info_span(tip_tok)}</div></div>
    <div class="card"><div class="big">{d['active_days']}</div><div class="lbl">Активных дней · {d['total_sessions']} сессий{info_span(tip_days)}</div></div>
  </div>

  <section>
    <h2>Разбор баллов</h2>
    <table>
      <tr><th>Метрика</th><th class="num">У вас</th><th class="num">Цель</th><th class="num">Баллы</th></tr>
      {brk_html}
    </table>
  </section>

  <div class="grid2">
    <section>
      <h2>Топ-5 инструментов</h2>
      {bars(tool_rows, max_tool, "Нет вызовов инструментов за период.")}
    </section>
    <section>
      <h2>Топ-5 навыков</h2>
      {bars(skill_rows, max_skill, "Навыки за период не использовались.")}
    </section>
  </div>

  <section>
    <h2>Усилители</h2>
    {chips}
  </section>

  <section>
    <h2>Чем поделиться с командой</h2>
    <p class="muted">Кликните по инструменту, чтобы перенести его в другую колонку. Отметьте те,
      что стоит порекомендовать коллегам. Выбор сохраняется в браузере для этого периода.</p>
    <div class="kan" data-kanban data-source="{e(skey)}" data-period="{e(period['slug'])}">
      <div class="kcol" data-col="used"><h3><span>Использованные инструменты</span><span class="kcnt">0</span></h3>{cards}</div>
      <div class="kcol" data-col="share"><h3><span>Поделюсь с другими</span><span class="kcnt">0</span></h3></div>
    </div>
  </section>

  <section>
    <h2>Использование токенов</h2>
    <div class="toks">{tok_html}</div>
    <p class="muted" style="margin:14px 0 0">В среднем {avg_tok} токенов в активный день.</p>
  </section>

  <section>
    <h2>Обратная связь</h2>
    <p class="muted">{fb_intro}</p>
    {fb_html}
  </section>
"""


STYLE = """
:root { color-scheme: dark; }
* { box-sizing: border-box; }
body { margin:0; font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
  background:#0b0e14; color:#e6e9ef; padding:32px 20px; }
.wrap { max-width:980px; margin:0 auto; }
h1 { font-size:24px; margin:0 0 2px; }
.muted { color:#8b93a7; }
.sub { display:block; font-size:12px; color:#8b93a7; font-weight:400; }
.panel-models { margin:0 0 18px; font-size:13px; }
.banner { background:#3b2230; border:1px solid #f87171; padding:14px 16px;
  border-radius:10px; margin-bottom:20px; }
.placeholder { background:#121826; border:1px solid #1f2738; border-radius:16px;
  padding:32px 26px; margin-top:18px; }
.placeholder h2 { margin:0 0 10px; font-size:18px; }
.placeholder ul { margin:10px 0 0; padding-left:18px; }
.placeholder li { margin:8px 0; }
.placeholder code { background:#0b0e14; border:1px solid #2a3550; border-radius:6px;
  padding:2px 6px; font-size:13px; }
.tabs { display:flex; gap:8px; margin:18px 0 22px; flex-wrap:wrap; }
.tab { background:#121826; border:1px solid #1f2738; color:#cbd2e0; cursor:pointer;
  padding:10px 18px; border-radius:999px; font-size:14px; font-weight:600;
  display:flex; align-items:center; gap:9px; }
.tab .tscore { font-size:12px; color:#8b93a7; background:#0b0e14; border-radius:999px;
  padding:1px 8px; font-variant-numeric:tabular-nums; }
.tab.active { border-color:#6366f1; background:#1a2133; color:#fff; }
.tab.active .tscore { color:#a5b4fc; }
.head { display:flex; gap:28px; align-items:center; flex-wrap:wrap;
  background:#121826; border:1px solid #1f2738; border-radius:16px; padding:24px; margin-bottom:22px; }
.gauge { width:140px; height:140px; border-radius:50%; flex:0 0 auto;
  display:flex; flex-direction:column; align-items:center; justify-content:center; position:relative; }
.gauge::before { content:""; position:absolute; inset:12px; border-radius:50%; background:#121826; }
.gauge .val { position:relative; font-size:34px; font-weight:700; line-height:1; }
.gauge .max { position:relative; font-size:11px; color:#8b93a7; line-height:1; margin-top:5px; }
.grade-badge { display:inline-block; padding:6px 14px; border-radius:999px;
  font-weight:700; font-size:14px; margin-top:8px; }
.high { color:#34d399; } .mid { color:#fbbf24; } .low { color:#f87171; }
.grade-badge.high { background:rgba(52,211,153,.15); }
.grade-badge.mid { background:rgba(251,191,36,.15); }
.grade-badge.low { background:rgba(248,113,113,.15); }
.cards { display:grid; grid-template-columns:repeat(auto-fit,minmax(170px,1fr)); gap:14px; margin-bottom:22px; }
.card { background:#121826; border:1px solid #1f2738; border-radius:14px; padding:18px; }
.card .big { font-size:26px; font-weight:700; }
.card .lbl { color:#8b93a7; font-size:13px; margin-top:4px; }
.grid2 { display:grid; grid-template-columns:1fr 1fr; gap:22px; }
@media (max-width:720px) { .grid2 { grid-template-columns:1fr; } .head { justify-content:center; text-align:center; } }
section { background:#121826; border:1px solid #1f2738; border-radius:14px; padding:20px; margin-bottom:22px; }
section h2 { margin:0 0 14px; font-size:16px; }
table { width:100%; border-collapse:collapse; }
td, th { padding:9px 8px; border-bottom:1px solid #1f2738; text-align:left; }
.num { text-align:right; font-variant-numeric:tabular-nums; white-space:nowrap; }
.pts { padding:2px 8px; border-radius:6px; font-weight:600; white-space:nowrap; }
.pts.good { background:rgba(52,211,153,.15); color:#34d399; }
.pts.warn { background:rgba(251,191,36,.15); color:#fbbf24; }
.pts.bad { background:rgba(248,113,113,.15); color:#f87171; }
.bar-row { display:flex; align-items:center; gap:10px; margin:8px 0; }
.bar-label { flex:0 0 34%; min-width:0; font-size:13px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.bar-track { flex:1 1 auto; min-width:0; height:10px; background:#1f2738; border-radius:6px; overflow:hidden; }
.bar-fill { display:block; height:100%; background:linear-gradient(90deg,#6366f1,#22d3ee); }
.bar-val { flex:0 0 auto; font-size:12px; color:#cbd2e0; font-variant-numeric:tabular-nums; white-space:nowrap; }
.bar-val em { color:#8b93a7; font-style:normal; }
.chip { display:inline-block; padding:7px 14px; border-radius:999px; font-weight:600; margin-right:10px; }
.chip.yes { background:rgba(52,211,153,.15); color:#34d399; }
.chip.no { background:rgba(248,113,113,.15); color:#f87171; }
.toks { display:grid; grid-template-columns:repeat(auto-fit,minmax(130px,1fr)); gap:12px; }
.tok { background:#0b0e14; border:1px solid #1f2738; border-radius:10px; padding:14px; text-align:center; }
.tok-n { display:block; font-size:20px; font-weight:700; }
.tok-l { color:#8b93a7; font-size:12px; }
.fb { margin:0; padding-left:20px; }
.fb li { margin:8px 0; }
.allgood { color:#34d399; font-weight:600; }
.legend-row { display:flex; align-items:baseline; gap:12px; padding:8px 0; border-bottom:1px solid #1f2738; }
.legend-row b { flex:0 0 175px; }
.legend-row .range { flex:0 0 50px; color:#8b93a7; }
.legend-row .blurb { color:#cbd2e0; font-size:13px; }
.empty { color:#8b93a7; }
.foot { color:#8b93a7; font-size:12px; text-align:center; margin-top:8px; }
.info { display:inline-flex; align-items:center; justify-content:center; width:15px; height:15px;
  margin-left:6px; border-radius:50%; background:#283149; color:#9aa3b8; font-size:10px;
  font-style:italic; font-weight:700; cursor:help; position:relative; vertical-align:middle; }
.info:hover { background:#3a4560; }
.info:hover::after { content:attr(data-tip); position:absolute; left:50%; bottom:150%;
  transform:translateX(-50%); width:240px; max-width:70vw; background:#0b0e14; border:1px solid #2a3550;
  color:#e6e9ef; padding:9px 11px; border-radius:8px; font:400 12px/1.45 -apple-system,sans-serif;
  text-align:left; white-space:normal; z-index:20; box-shadow:0 8px 24px rgba(0,0,0,.55); pointer-events:none; }
.info:hover::before { content:""; position:absolute; left:50%; bottom:150%; transform:translate(-50%,100%);
  border:6px solid transparent; border-top-color:#2a3550; z-index:20; }
.kan { display:grid; grid-template-columns:1fr 1fr; gap:18px; }
@media (max-width:720px) { .kan { grid-template-columns:1fr; } }
.kcol { background:#0b0e14; border:1px solid #1f2738; border-radius:12px; padding:12px;
  height:540px; overflow-y:auto; }
.kcol h3 { margin:2px 4px 10px; font-size:13px; color:#8b93a7; font-weight:600;
  display:flex; justify-content:space-between; align-items:center; padding:0 4px; }
.kcnt { background:#1f2738; color:#cbd2e0; border-radius:999px; padding:1px 8px; font-size:11px; }
.kcard { display:flex; align-items:center; gap:8px; background:#121826; border:1px solid #28324a;
  border-radius:9px; padding:8px 10px; margin:7px 0; cursor:pointer; transition:border-color .12s, transform .06s; }
.kcard:hover { border-color:#6366f1; }
.kcard:active { transform:scale(.985); }
.kname { flex:1 1 auto; min-width:0; font-size:13px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.kcount { flex:0 0 auto; font-size:11px; color:#8b93a7; font-variant-numeric:tabular-nums; }
.ktag { flex:0 0 auto; font-size:10px; font-weight:700; padding:2px 6px; border-radius:5px;
  text-transform:uppercase; letter-spacing:.03em; }
.t-skill .ktag { background:rgba(99,102,241,.2); color:#a5b4fc; }
.t-mcp .ktag { background:rgba(34,211,238,.18); color:#67e8f9; }
.t-workflow .ktag { background:rgba(251,191,36,.18); color:#fbbf24; }
.t-agent .ktag { background:rgba(52,211,153,.18); color:#34d399; }
"""

PAGE_JS = r"""
(function(){
  // tab switching
  var tabs = Array.prototype.slice.call(document.querySelectorAll('[data-tab]'));
  var panels = Array.prototype.slice.call(document.querySelectorAll('[data-panel]'));
  function show(k){
    tabs.forEach(function(t){ t.classList.toggle('active', t.getAttribute('data-tab')===k); });
    panels.forEach(function(p){ p.style.display = (p.getAttribute('data-panel')===k)?'':'none'; });
  }
  tabs.forEach(function(t){ t.addEventListener('click', function(){ show(t.getAttribute('data-tab')); }); });

  // kanban: click a card to move it between columns; persist per tool+period
  document.querySelectorAll('[data-kanban]').forEach(function(kan){
    var key='adoption-share:'+kan.getAttribute('data-source')+':'+kan.getAttribute('data-period');
    var used=kan.querySelector('[data-col="used"]');
    var share=kan.querySelector('[data-col="share"]');
    function count(){ kan.querySelectorAll('.kcol').forEach(function(col){
      var n=col.querySelectorAll('.kcard').length; var b=col.querySelector('.kcnt'); if(b)b.textContent=n; }); }
    try { JSON.parse(localStorage.getItem(key)||'[]').forEach(function(id){
      var el=kan.querySelector('.kcard[data-id="'+id+'"]'); if(el)share.appendChild(el); }); } catch(e){}
    function save(){ var ids=Array.prototype.map.call(share.querySelectorAll('.kcard'),
      function(c){ return c.getAttribute('data-id'); });
      try { localStorage.setItem(key, JSON.stringify(ids)); } catch(e){} count(); }
    kan.addEventListener('click', function(ev){
      var c=ev.target.closest('.kcard'); if(!c)return;
      (c.parentNode===share?used:share).appendChild(c); save(); });
    count();
  });
})();
"""


def render_page(period, results):
    """results: list of {source, m, d, has_data, panel_html} in display order."""
    e = html.escape
    label = period["label"]
    kind = period["kind"]
    gen = dt.datetime.now().strftime("%Y-%m-%d %H:%M")

    active = [r for r in results if r["has_data"]]

    legend = "".join(
        f'<div class="legend-row {css}"><b>{e(name)}</b>'
        f'<span class="range">{floor}+</span>'
        f'<span class="blurb">{e(blurb)}</span></div>'
        for floor, name, css, blurb in GRADE_BANDS
    )

    if not active:
        # no analytics for any tool → placeholder listing tools + search paths
        items = "".join(
            f"<li><b>{e(r['source']['name'])}</b>: <code>{e(r['source']['search'])}</code></li>"
            for r in results
        )
        body = f"""
  <div class="placeholder">
    <h2>Мы не смогли собрать статистику по инструментам</h2>
    <p class="muted">За период <b>{e(label)}</b> не нашлось активности ни в одном из
      поддерживаемых инструментов. Мы искали диалоги здесь:</p>
    <ul>{items}</ul>
    <p class="muted" style="margin-top:14px">Попробуйте другой период
      (<code>--month ГГГГ-ММ</code>, <code>--week</code>, <code>--days N</code>) или
      убедитесь, что вы пользовались этими инструментами на этой машине.</p>
  </div>
"""
        tabs_html = ""
    else:
        tab_btns = []
        panel_divs = []
        for i, r in enumerate(active):
            key = e(r["source"]["key"])
            active_cls = " active" if i == 0 else ""
            tab_btns.append(
                f'<button class="tab{active_cls}" data-tab="{key}">'
                f'{e(r["source"]["name"])}<span class="tscore">{r["d"]["score"]}/100</span></button>'
            )
            hidden = "" if i == 0 else ' style="display:none"'
            panel_divs.append(f'<div data-panel="{key}"{hidden}>{r["panel_html"]}</div>')
        tabs_html = '<div class="tabs">' + "".join(tab_btns) + "</div>"
        body = "".join(panel_divs)

    return f"""<title>Вовлечённость в AI-инструменты — {e(label)}</title>
<style>{STYLE}</style>
<div class="wrap">
  <h1>Отчёт о вовлечённости в AI-инструменты</h1>
  <p class="muted">{e(kind)} <b>{e(label)}</b> · сформирован {e(gen)}</p>
  {tabs_html}
  {body}

  <section>
    <h2>Градации оценки</h2>
    {legend}
  </section>

  <p class="foot">Источники: ~/.claude/projects/*/*.jsonl · ~/.codex/sessions/*/*/*/rollout-*.jsonl · ~/.cursor/projects/*/agent-transcripts/**/*.jsonl · отчёт формируется локально.</p>
</div>
<script>{PAGE_JS}</script>
"""


def build_period(args):
    """Build a period descriptor from CLI args. Raises ValueError on bad input."""
    today = dt.datetime.now().date()

    if args.week or args.days:
        days = args.days if args.days else 7
        if days < 1:
            raise ValueError("--days должно быть ≥ 1")
        start = today - dt.timedelta(days=days - 1)
        end = today
        if start.year == end.year and start.month == end.month:
            label = f"{start.day}–{end.day} {RU_MONTHS_GEN[end.month]} {end.year}"
        elif start.year == end.year:
            label = (f"{start.day} {RU_MONTHS_GEN[start.month]} – "
                     f"{end.day} {RU_MONTHS_GEN[end.month]} {end.year}")
        else:
            label = (f"{start.day} {RU_MONTHS_GEN[start.month]} {start.year} – "
                     f"{end.day} {RU_MONTHS_GEN[end.month]} {end.year}")
        kind = "Неделя" if days == 7 else "Период"
        word = "за неделю" if days == 7 else f"за {days} дн."
        return {
            "match": lambda d: start <= d.date() <= end,
            "days": days, "label": label, "kind": kind, "word": word,
            "slug": f"{start.isoformat()}_{end.isoformat()}",
        }

    month = args.month or today.strftime("%Y-%m")
    try:
        dt.datetime.strptime(month, "%Y-%m")
    except ValueError:
        raise ValueError(f"Неверный --month '{month}', ожидается ГГГГ-ММ")
    y, mo = int(month[:4]), int(month[5:7])
    days = calendar.monthrange(y, mo)[1]
    return {
        "match": lambda d: d.strftime("%Y-%m") == month,
        "days": days, "label": f"{RU_MONTHS_NOM[mo]} {y}",
        "kind": "Месяц", "word": "за месяц", "slug": month,
    }


SOURCES = [
    {"key": "cc", "name": "Claude Code", "dir": CC_DIR,
     "search": "~/.claude/projects/<проект>/*.jsonl",
     "collect": collect_cc, "dims": DIMS_CC},
    {"key": "codex", "name": "Codex", "dir": CODEX_DIR,
     "search": "~/.codex/sessions/ГГГГ/ММ/ДД/rollout-*.jsonl",
     "collect": collect_codex, "dims": DIMS_CODEX},
    {"key": "cursor", "name": "Cursor", "dir": CURSOR_DIR,
     "search": "~/.cursor/projects/*/agent-transcripts/**/*.jsonl",
     "collect": collect_cursor, "dims": DIMS_CURSOR},
]


def main():
    ap = argparse.ArgumentParser(description="Анализатор вовлечённости в AI-инструменты (Claude Code + Codex + Cursor)")
    ap.add_argument("--month", help="ГГГГ-ММ (по умолчанию: текущий месяц)")
    ap.add_argument("--week", action="store_true", help="отчёт за последние 7 дней")
    ap.add_argument("--days", type=int, help="отчёт за последние N дней (скользящее окно)")
    ap.add_argument("--out", help="папка для HTML (по умолчанию: рядом со скриптом)")
    ap.add_argument("--open", action="store_true", help="открыть HTML после генерации")
    args = ap.parse_args()

    out_dir = os.path.abspath(os.path.expanduser(args.out)) if args.out else OUT_DIR

    try:
        period = build_period(args)
    except ValueError as ex:
        print(ex, file=sys.stderr)
        return 2

    results = []
    for src in SOURCES:
        m = src["collect"](period["match"])
        d = derive(m, src["dims"], period["days"])
        results.append({
            "source": src, "m": m, "d": d, "has_data": has_data(m),
            "panel_html": "",
        })
    for r in results:
        if r["has_data"]:
            r["panel_html"] = render_panel(r["source"], period, r["m"], r["d"])

    out_html = render_page(period, results)

    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, f"cc-adoption-{period['slug']}.html")
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write(out_html)

    # terminal summary
    print(f"Вовлечённость в AI-инструменты — {period['kind']} {period['label']}")
    any_data = False
    for r in results:
        src, m, d = r["source"], r["m"], r["d"]
        if not r["has_data"]:
            seen = f"найдено файлов: {m['files_found']}" if m["files_found"] else "логи не найдены"
            print(f"  {src['name']}: нет активности за период ({seen}) — вкладка скрыта")
            continue
        any_data = True
        print(f"  {src['name']}: балл {d['score']}/100 ({d['grade']['name']})")
        print(f"    сессий/день: {d['avg_daily_convos']:.1f} "
              f"({d['total_sessions']} сессий за {d['active_days']} дн.) · "
              f"вызовов: {m['tool_calls']:,} · токенов: {fmt_compact(d['total_tokens'])}")
        print(f"    навыки: {m['skill_calls']} · воркфлоу: {m['workflow_calls']} · "
              f"субагенты: {m['agent_calls']} · планирование: {m['planmode_calls']} · MCP: {m['mcp_calls']}")
    if not any_data:
        print("  Ни по одному инструменту нет статистики за период — показана заглушка.")
    print(f"  Отчёт: {out_path}")

    if args.open:
        webbrowser.open(f"file://{out_path}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
