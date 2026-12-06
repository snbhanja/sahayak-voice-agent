"""Function-calling tools exposed to the Gemini Live API session.

Follows the official Gemini 3.8 Live developer guide:
- every tool response carries status, retryable and message
- tools are BLOCKING: the model waits for the result, then answers once
- every description states its Invocation Condition
- write tools run only after the technician approves the read-back (guard)
"""
import time

from . import cmms, config, rag
from .guard import WRITE_TOOLS
from .state import bus, stats

_WRITE_ARGS = {
    "machine_id": {"type": "string", "description": "Machine or line, e.g. Line 3"},
    "error_code": {"type": "string", "description": "Error code exactly as shown, e.g. E-217"},
    "description": {"type": "string", "description": "What happened"},
    "severity": {"type": "string", "enum": ["low", "medium", "high"],
                 "description": "How serious the fault is"},
    "part_id": {"type": "string", "description": "Part id if a spare is needed, else empty"},
    "issue": {"type": "string", "description": "What needs fixing"},
    "priority": {"type": "string", "enum": ["low", "normal", "high", "urgent"],
                 "description": "How urgent the job is"},
    "work_order_id": {"type": "string",
                      "description": "Work order id exactly as the technician said it"},
    "note": {"type": "string", "description": "How it was fixed"},
    "title": {"type": "string", "description": "Short title"},
    "content": {"type": "string", "description": "The fix, in simple steps"},
}


def _fd(name, description, properties, required, blocking=True):
    d = {
        "name": name,
        "description": description,
        "parameters_json_schema": {
            "type": "object",
            "properties": properties,
            "required": required,
        },
    }
    if blocking:
        d["behavior"] = "BLOCKING"
    return d


def tool_schemas(blocking=True):
    """Tool declarations for the session. blocking=False for older models."""
    return [{"function_declarations": [
        _fd(
            "search_knowledge",
            "Search the plant knowledge base (SOPs, past tickets, wikis) in any language and "
            "returns the matching sections with a short code such as SOP-217. Invocation "
            "condition: the technician asks about a machine, an error code, a repair step, a spare "
            "part or a procedure. Use it before answering, and say that code and the section "
            "first. Say the code, never the full document id.",
            {"query": {"type": "string",
                       "description": "What to look for. Include the error code or machine name."}},
            ["query"], blocking),
        _fd(
            "check_inventory",
            "Check spare part stock by part name or part id. Returns quantity and store location. "
            "Invocation condition: the technician asks whether a part is available or where it is "
            "stored.",
            {"part_name": {"type": "string",
                           "description": "Part id or name, e.g. BELT-T280 or belt"}},
            ["part_name"], blocking),
        _fd(
            "list_work_orders",
            "List the open maintenance work orders, optionally for one machine. Returns their "
            "ids, machines and issues. Invocation condition: the technician wants to close, "
            "check or talk about a job and has not given an exact work order id.",
            {"machine_id": {"type": "string",
                            "description": "Only jobs for this machine, e.g. Line 3. Optional."}},
            [], blocking),
        _fd(
            "propose_action",
            "Register a write action with its exact details so you can read them back to the "
            "technician. Invocation condition: always call this first, before log_fault, "
            "create_work_order, resolve_work_order or save_kb_entry. The action tool may be "
            "called later only with the same details and only after the technician says yes.",
            {"action": {"type": "string", "enum": list(WRITE_TOOLS),
                        "description": "The tool that will run after approval"},
             "summary": {"type": "string",
                         "description": "One short sentence describing what will be done"},
             "args": {"type": "object", "description": "The exact arguments for that tool",
                      "properties": _WRITE_ARGS}},
            ["action", "args"], blocking),
        _fd(
            "log_fault",
            "Log a machine fault into the CMMS. Invocation condition: propose_action was called "
            "for this fault and the technician has said yes to the details you read back.",
            {k: _WRITE_ARGS[k] for k in ("machine_id", "error_code", "description", "severity")},
            ["machine_id", "error_code", "description"], blocking),
        _fd(
            "create_work_order",
            "Create a maintenance work order in the CMMS. Invocation condition: propose_action "
            "was called for this job and the technician has said yes to the details you read back.",
            {k: _WRITE_ARGS[k] for k in ("machine_id", "part_id", "issue", "priority")},
            ["machine_id", "issue"], blocking),
        _fd(
            "resolve_work_order",
            "Mark a work order as resolved after the fix is verified. Returns the repair time in "
            "minutes. Invocation condition: propose_action was called for this work order and "
            "the technician has said yes.",
            {k: _WRITE_ARGS[k] for k in ("work_order_id", "note")},
            ["work_order_id"], blocking),
        _fd(
            "escalate_to_engineer",
            "Page the senior engineer on duty. Invocation condition: a needed part has zero "
            "stock, a repair step is missing from the knowledge base, or the technician asks for "
            "a senior engineer. No read-back is needed.",
            {"reason": {"type": "string", "description": "Why senior help is needed"},
             "machine_id": {"type": "string", "description": "Machine or line, if known"}},
            ["reason"], blocking),
        _fd(
            "save_kb_entry",
            "Save a fix that worked into the shared knowledge base so other technicians can find "
            "it. Invocation condition: the technician described a fix, propose_action was called "
            "for it and the technician has said yes.",
            {k: _WRITE_ARGS[k] for k in ("title", "content")},
            ["title", "content"], blocking),
    ]}]


def _ok(message, **data):
    return {"status": "ok", "retryable": False, "message": message, **data}


def _none(message, **data):
    return {"status": "no_results", "retryable": True, "message": message, **data}


def _held(message, **data):
    # the model must never read this as a success
    return {"status": "confirmation_required", "retryable": True,
            "message": f"NOT DONE: nothing was written yet. {message} "
                       "Do not tell the technician it is done. Ask for a clear "
                       "yes (haan, हाँ, yes, sahi, theek), then call this exact "
                       "action again with the same details.",
            **data}


async def execute(name: str, args: dict, session_id: str = "", guard=None) -> dict:
    """Run one tool call from the model. Emits an event so the UI shows the action."""
    t0 = time.time()
    args = args or {}
    held = False
    if name == "search_knowledge":
        query = str(args.get("query", ""))
        results = await rag.search(query)
        if results:
            result = _ok(
                f"{len(results)} matching sections. Answer only from their text.",
                results=results)
        else:
            result = _none(
                "Nothing matched this query. Try once more with the error code or the machine "
                "name. If that fails too, tell the technician it is not in the knowledge base "
                "and offer to page the senior engineer.")
    elif name == "check_inventory":
        part = str(args.get("part_name", ""))
        r = cmms.check_inventory(part)
        if r.get("found"):
            msg = (f"Out of stock at {r['location']}. Offer to page the senior engineer."
                   if r["qty"] == 0 else
                   f"{r['qty']} in stock at {r['location']} for {r['name']}."
                   + (" Stock is low." if r.get("low_stock") else ""))
            result = _ok(msg, **r)
        else:
            result = _none(
                f"No spare part matches '{part}'. Ask the technician for the part id, or search "
                "the knowledge base for the right part.", query=part)
    elif name == "list_work_orders":
        wos = cmms.list_work_orders(args.get("machine_id", ""))
        result = (_ok(f"{len(wos)} open work orders.", work_orders=wos) if wos else
                  _none("There are no open work orders" +
                        (f" for {args.get('machine_id')}." if args.get("machine_id") else ".")))
    elif name == "propose_action":
        action = str(args.get("action", ""))
        if guard is None or action not in WRITE_TOOLS:
            result = {"status": "invalid_argument", "retryable": False,
                      "message": f"Unknown action '{action}'."}
        else:
            p = guard.propose(action, args.get("args") or {})
            result = _ok(
                "Registered. Now tell the technician exactly what you will do using the details, "
                "and ask if they confirm. Wait for their answer.", proposal=p)
    elif name in WRITE_TOOLS:
        verdict = guard.approve(name, args) if guard is not None else None
        if verdict:
            held = True
            stats.writes_held += 1
            result = _held(verdict)
        elif name == "log_fault":
            r = cmms.log_fault(args.get("machine_id", ""), args.get("error_code", ""),
                               args.get("description", ""), args.get("severity", ""))
            result = _ok(f"Fault {r['fault_id']} logged.", **r)
        elif name == "create_work_order":
            r = cmms.create_work_order(args.get("machine_id", ""), args.get("part_id", ""),
                                       args.get("issue", ""), args.get("priority", ""))
            result = _ok(f"Work order {r['work_order_id']} created.", **r)
        elif name == "resolve_work_order":
            r = cmms.resolve_work_order(args.get("work_order_id", ""), args.get("note", ""))
            if r.get("resolved"):
                result = _ok(f"Work order {r['work_order_id']} resolved.", **r)
            else:
                result = _none(f"No open work order with id '{args.get('work_order_id', '')}'. "
                               "Ask the technician to check the id.", **r)
        elif name == "save_kb_entry":
            r = cmms.save_kb(args.get("title", "Untitled fix"), args.get("content", ""))
            result = _ok(f"Saved as {r['kb_id']}.", **r)
    elif name == "escalate_to_engineer":
        r = cmms.escalate(args.get("reason", ""), args.get("machine_id", ""))
        result = _ok(f"Senior engineer paged, reference {r['escalation_id']}.", **r)
    else:
        result = {"status": "invalid_argument", "retryable": False,
                  "message": f"Unknown tool {name}."}

    ms = round((time.time() - t0) * 1000)
    if name == "search_knowledge" and not held:
        # citations are shown as chips, not an action card
        bus.emit("citations",
                 {"query": args.get("query", ""),
                  "results": [{"doc_id": r["doc_id"], "title": r["title"],
                               "section": r["section"], "score": r["score"]}
                              for r in result.get("results", [])]},
                 session=session_id)
    elif name not in ("search_knowledge", "list_work_orders"):
        bus.emit("action", {"tool": name, "args": args, "result": result,
                            "held": held, "ms": ms},
                 session=session_id)
    stats.record_tool(ms)
    return result
