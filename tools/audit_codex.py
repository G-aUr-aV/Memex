"""Read Codex JSONL into the audit's common session shape. Never execute transcript text."""
import json
import re

import memory_audit
import sessions


lines = sessions.lines


def process_state(raw):
    """Read process metadata only from result envelopes, never inside their stdout."""
    if isinstance(raw, str):
        try:
            value = json.loads(raw)
        except ValueError:
            value = None
        if isinstance(value, (dict, list)):
            return process_state(value)
        sid = re.search(r"^Process running with session ID (\d+)", raw, re.M)
        codes = re.findall(r"^Process exited with code (-?\d+)", raw, re.M)
        return int(sid[1]) if sid else None, bool(codes), any(int(c) for c in codes)
    if isinstance(raw, dict):
        if "exit_code" in raw or "session_id" in raw or "output" in raw:
            code = raw.get("exit_code")
            sid = raw.get("session_id")
            return int(sid) if str(sid).isdigit() else None, code is not None, code not in (None, 0, "0")
        return process_state(raw.get("content", raw.get("text", raw.get("value"))))
    if isinstance(raw, list):
        states = [process_state(item) for item in raw]
        pending = next((sid for sid, done, _ in states if sid is not None and not done), None)
        return pending, pending is None and any(x[1] for x in states), any(x[2] for x in states)
    return None, False, False


def output_text(value):
    """Unwrap direct results and code-mode text/JSON envelopes without counting metadata as stdout."""
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (ValueError, TypeError):
            return value
        return output_text(parsed) if isinstance(parsed, (dict, list)) else value
    if isinstance(value, list):
        return "\n".join(output_text(x) for x in value)
    if isinstance(value, dict):
        for key in ("output", "content", "value", "text"):
            if key in value:
                return output_text(value[key])
    return ""


def commands(name, args):
    name = str(name).rsplit(".", 1)[-1]
    if name == "exec":
        code = args if isinstance(args, str) else args.get("input", "") if isinstance(args, dict) else ""
        return [sessions._js_string(m.group(1)) for m in sessions.JS_CMD.finditer(code)]
    if not isinstance(args, dict):
        return []
    if name in sessions.SHELL_TOOLS or name.startswith("shell"):
        return [sessions._shell(args.get("command", args.get("cmd")))]
    return []


CELL_STATUS = re.compile(r"\AScript (?:running with cell ID ([\w:.-]+)|(completed|failed|terminated))\r?\nWall time ")


def completed_tools(uses, results):
    """Join each polling result to its original command. A code-mode cell and its
    shell process can yield independently, and several may run concurrently.
    """
    running, cells = {}, {}
    for tid, tool in uses.items():
        result = results.get(tid)
        tool.update(result or {"rts": None, "text": ""})
        sid, complete, failed = process_state(tool.pop("raw_output", None))
        name = str(tool["name"]).rsplit(".", 1)[-1]
        cell = CELL_STATUS.match(tool["text"]) if name in ("exec", "wait") else None
        waiting = cell and cell[1]
        tool["failed"] = failed or bool(cell and cell[2] in ("failed", "terminated"))
        tool["pending"] = result is None or bool(waiting) or (sid is not None and not complete)
        process = tool.pop("poll_session", None)
        original = running.get(process)
        if complete:
            running.pop(process, None)
        if name == "wait" and cell and isinstance(tool["input"], dict):
            key = tool["input"].get("cell_id")
            if isinstance(key, str) and (not waiting or waiting == key):
                original = cells.get(key)
                if not waiting:
                    cells.pop(key, None)
        if original is not None and result is not None:
            original["text"] += "\n" + tool["text"]
            original["rts"] = tool["rts"]
            original["pending"] = tool["pending"] if cell else not complete
            original["failed"] |= tool["failed"]
        if waiting and name == "exec":
            cells[waiting] = original or tool
        if sid is not None and tool["pending"]:
            running[sid] = original or tool
        tool["memex"] = next(iter(tool["memex_ops"]), None)
    return list(uses.values())


def merge_executions(tools, events):
    """Prefer the actual command/output over a wrapper's preview, once per occurrence.

    A cell can run multiple commands, finish before a child exits or emit no stdout.
    Match only operations from overlapping calls, never deduplicate by command text
    across a session (a failed run and its retry often have identical commands).
    """
    groups = [t for t in tools if t["memex_ops"]]
    for event in events:
        matches = []
        for wrapper in reversed(groups):
            if wrapper["ts"] and event["rts"] and wrapper["ts"] > event["rts"]:
                continue
            if wrapper["rts"] and event["ts"] and wrapper["rts"] < event["ts"]:
                continue
            for i, (cmd, ops) in enumerate(wrapper["previews"]):
                if event["memex_ops"] == ops:
                    matches.append((cmd.strip() == event["cmd"].strip(), wrapper, i))
        if matches:
            # Running cells can finish commands in a different order than they were started.
            _, wrapper, i = max(matches, key=lambda x: x[0])
            wrapper["previews"].pop(i)
            wrapper["memex_ops"] = [op for _, ops in wrapper["previews"] for op in ops]
            wrapper["memex"] = next(iter(wrapper["memex_ops"]), None)
    for tool in tools:
        tool.pop("previews", None)
    return tools + [e for e in events if e["memex"]]


def opaque_calls(tools, starts):
    """A dynamic shell argument can be accounted for by an unambiguous native
    execution during the cell. Keep the warning on missing or overlapping calls.
    """
    shells = [t for t in tools if t["previews"] or t["opaque"]]
    for tool in tools:
        if not tool.pop("opaque"):
            continue
        if tool["ts"] is not None and tool["rts"] is not None and not tool["pending"]:
            matches = [ts for ts in starts if tool["ts"] <= ts <= tool["rts"]]
            if len(matches) == 1 and not any(
                    t is not tool and t["ts"] is not None and t["ts"] <= matches[0]
                    and (t["rts"] is None or t["rts"] >= matches[0]) for t in shells):
                continue
        yield "unrecognized code-mode shell arguments"


TESTED = re.compile(r"(?:^|[;&|]\s*)\s*(?:(?:npm|yarn|pnpm)(?: run)? (?:test|check)|pytest|"
                    r"python3? -m (?:unittest|pytest)|cargo test|go test|(?:\./)?gradlew \w*[Tt]est)\b")


def parse(fn, timestamp):
    s = {"agent": "codex", "file": str(fn), "subagent": False, "sid": None, "cwd": None,
         "first": None, "last": None, "usage": {}, "tools": [], "recall": "", "stall": False,
         "block_chars": 0, "warnings": [], "recognized": False}
    uses, results, modern, legacy, events = {}, {}, {}, [], {}
    starts = {}
    for index, line in enumerate(lines(fn)):
        try:
            d = json.loads(line)
        except ValueError:
            s["warnings"].append("malformed JSON line")
            continue
        if not isinstance(d, dict) or not isinstance(d.get("payload"), dict):
            continue
        p, kind = d["payload"], d.get("type")
        when = timestamp(d.get("timestamp") or p.get("timestamp"))
        if when is not None:
            s["first"] = when if s["first"] is None else min(s["first"], when)
            s["last"] = when if s["last"] is None else max(s["last"], when)
        if kind == "session_meta":
            s["recognized"] = True
            s["sid"] = p.get("id") or p.get("session_id")
            s["cwd"] = p.get("cwd")
            s["subagent"] = any("subagent" in json.dumps(p.get(key)) for key in ("source", "thread_source"))
            s["automation"] = p.get("thread_source") == "automation"
        elif kind == "event_msg" and p.get("type") == "item_completed":
            change = p.get("item")
            if isinstance(change, dict) and change.get("type") == "FileChange" and change.get("status") == "completed":
                s["changed"] = True
            item = sessions.command_event(p)
            if not item:
                continue
            tid = item.get("id") or f"{s['sid']}:{index}"
            cmd = sessions._shell(item["command"])
            ops = sessions.memex_ops(cmd)
            if item.get("exit_code") == 0:
                if TESTED.search(cmd):
                    s["tested"] = True
                if memory_audit.EVIDENCE.search(cmd):
                    s["changed"] = True
            started = p.get("started_at_ms")
            start = started / 1000 if isinstance(started, (float, int)) else when
            code = item.get("exit_code")
            if start is not None:
                starts[tid] = start
            if not ops:
                continue
            events[tid] = {"id": tid, "name": "exec_command", "ts": start, "rts": when,
                           "input": {}, "cmd": cmd, "text": str(item.get("aggregated_output") or ""),
                           "memex_ops": ops, "memex": ops[0], "native": True,
                           "failed": code not in (None, 0) or item.get("status") in ("failed", "declined", "cancelled"),
                           "pending": code is None and item.get("status") != "completed"}
        elif kind == "turn_context":
            s["cwd"] = s["cwd"] or p.get("cwd")
        elif kind == "token_usage_record" and isinstance(p.get("usage"), dict):
            u = p["usage"]
            # Codex input_tokens already includes cached tokens; output_tokens includes reasoning.
            mid = p.get("response_id")
            if mid:
                cur = modern.setdefault(mid, {"ts": when, "in": 0, "out": 0})
                cur["in"] = max(cur["in"], u.get("input_tokens") or 0)
                cur["out"] = max(cur["out"], u.get("output_tokens") or 0)
        elif kind == "event_msg" and p.get("type") == "token_count":
            u = (p.get("info") or {}).get("total_token_usage")
            if isinstance(u, dict):
                legacy.append((when, u.get("input_tokens") or 0, u.get("output_tokens") or 0))
        elif kind == "response_item":
            t = p.get("type")
            if t in ("function_call", "custom_tool_call", "local_shell_call"):
                s["recognized"] = True
                tid = p.get("call_id") or p.get("id") or f"line-{index}"
                args = p.get("arguments", p.get("input", p.get("action", {})))
                if isinstance(args, str) and t != "custom_tool_call":
                    try:
                        args = json.loads(args)
                    except ValueError:
                        args = {}
                cmds = commands(p.get("name") or t, args)
                code = args if isinstance(args, str) else ""
                polls = re.findall(r"write_stdin\s*\(\s*\{[^{}]*?\bsession_id\s*:\s*(\d+)", code)
                poll = args.get("session_id") if isinstance(args, dict) and str(p.get("name")).endswith("write_stdin") else None
                previews = [(cmd, sessions.memex_ops(cmd)) for cmd in cmds]
                uses[tid] = {"id": tid, "previews": previews, "name": p.get("name"), "input": args, "ts": when,
                             "opaque": not cmds and "exec_command" in code,
                             "poll_session": int(polls[0]) if len(polls) == 1 else poll,
                             "cmd": "\n".join(cmds), "memex_ops": [op for _, ops in previews for op in ops]}
            elif t in ("function_call_output", "custom_tool_call_output"):
                results[p.get("call_id")] = {"rts": when, "text": output_text(p.get("output")),
                                               "raw_output": p.get("output")}
            elif t == "message" and p.get("role") in ("user", "developer", "system"):
                text = sessions._text(p.get("content"))
                owner = sessions.owner_text(text) if p["role"] == "user" else ""
                memory_audit.owner_prompt(s, owner, when)
                headers = ("## Memex: what the owner's knowledge base says", "## Memex: pages that match this request")
                if p["role"] != "user" and text.lstrip().startswith(headers):
                    s["recall"] += "\n" + text
                    s.setdefault("recalls", []).append((when, text))
                if "Memex inbox looks stalled" in text:
                    s["stall"] = True
                begin = text.find("<!-- memex:begin")
                if begin >= 0:
                    end = text.find("<!-- memex:end -->", begin)
                    s["block_chars"] = max(s["block_chars"], len(text[begin:end if end >= 0 else None]))
    s["usage"] = modern
    if not modern:
        previous = (0, 0)
        for when, inp, out in legacy:
            if inp < previous[0] or out < previous[1]:
                continue  # a replay/reset is not another model request
            delta = (inp - previous[0], out - previous[1])
            if any(delta):
                s["usage"][f"total:{s['sid']}:{inp}:{out}"] = {"ts": when, "in": delta[0], "out": delta[1]}
            previous = (inp, out)
    tools = completed_tools(uses, results)
    s["warnings"].extend(opaque_calls(tools, starts.values()))
    s["tools"] = merge_executions(tools, list(events.values()))
    s["tools"].sort(key=lambda x: x["ts"] or 0)
    return s
