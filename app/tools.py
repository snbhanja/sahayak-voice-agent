"""Function-calling tools exposed to the Gemini Live API session."""
import time

from . import cmms, config, rag
from .state import bus

TOOL_SCHEMAS = [
    {
        "function_declarations": [
            {
                "name": "search_knowledge",
                "description": ("Search enterprise knowledge (SOPs, past tickets, wikis) for a "
                                "query in any language. Returns source documents with sections. "
                                "Use before answering any technical question about machines, "
                                "errors, spares or procedures, and cite the source and section "
                                "in the spoken answer."),
                "parameters_json_schema": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string",
                                  "description": "What to look for, any language"},
                    },
                    "required": ["query"],
                },
            },
            {
                "name": "check_inventory",
                "description": ("Check spare part stock by part name or part id. Returns "
                                "quantity, store location and low-stock flag."),
                "parameters_json_schema": {
                    "type": "object",
                    "properties": {
                        "part_name": {"type": "string",
                                      "description": "Part id or name, e.g. BELT-T280 or belt"},
                    },
                    "required": ["part_name"],
                },
            },
            {
                "name": "log_fault",
                "description": ("Log a machine fault into the CMMS. Confirm the details with "
                                "the user by spoken read-back before calling."),
                "parameters_json_schema": {
                    "type": "object",
                    "properties": {
                        "machine_id": {"type": "string",
                                       "description": "Machine or line, e.g. Line 3"},
                        "error_code": {"type": "string",
                                       "description": "Error code, e.g. E-217"},
                        "description": {"type": "string", "description": "What happened"},
                        "severity": {"type": "string",
                                     "description": "low, medium or high"},
                    },
                    "required": ["machine_id", "error_code", "description"],
                },
            },
            {
                "name": "create_work_order",
                "description": ("Create a maintenance work order in the CMMS. Confirm with "
                                "the user by spoken read-back before calling."),
                "parameters_json_schema": {
                    "type": "object",
                    "properties": {
                        "machine_id": {"type": "string"},
                        "part_id": {"type": "string",
                                    "description": "Part id if a spare is needed, else empty"},
                        "issue": {"type": "string", "description": "What needs fixing"},
                        "priority": {"type": "string",
                                     "description": "low, normal, high or urgent"},
                    },
                    "required": ["machine_id", "issue"],
                },
            },
            {
                "name": "resolve_work_order",
                "description": ("Mark a work order resolved after the fix is verified. "
                                "Returns the MTTR in minutes."),
                "parameters_json_schema": {
                    "type": "object",
                    "properties": {
                        "work_order_id": {"type": "string",
                                          "description": "e.g. WO-4821"},
                        "note": {"type": "string", "description": "How it was fixed"},
                    },
                    "required": ["work_order_id"],
                },
            },
            {
                "name": "escalate_to_engineer",
                "description": ("Page the senior engineer on duty when the fix needs judgment, "
                                "a step is missing from knowledge, or stock is unavailable."),
                "parameters_json_schema": {
                    "type": "object",
                    "properties": {
                        "reason": {"type": "string"},
                        "machine_id": {"type": "string"},
                    },
                    "required": ["reason"],
                },
            },
            {
                "name": "save_kb_entry",
                "description": ("Save a fix or tip the user described into the shared "
                                "knowledge base so other technicians can find it. "
                                "Offer this when the user explains what worked."),
                "parameters_json_schema": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string", "description": "Short title"},
                        "content": {"type": "string",
                                    "description": "The fix, in simple steps"},
                    },
                    "required": ["title", "content"],
                },
            },
        ]
    }
]


async def execute(name: str, args: dict, session_id: str = "") -> dict:
    """Run one tool call from the model. Emits an event so the UI shows the action."""
    t0 = time.time()
    args = args or {}
    if name == "search_knowledge":
        result = {"results": await rag.search(args.get("query", ""))}
    elif name == "check_inventory":
        result = cmms.check_inventory(args.get("part_name", ""))
    elif name == "log_fault":
        result = cmms.log_fault(args.get("machine_id", ""), args.get("error_code", ""),
                                args.get("description", ""), args.get("severity", ""))
    elif name == "create_work_order":
        result = cmms.create_work_order(args.get("machine_id", ""), args.get("part_id", ""),
                                        args.get("issue", ""), args.get("priority", ""))
    elif name == "resolve_work_order":
        result = cmms.resolve_work_order(args.get("work_order_id", ""), args.get("note", ""))
    elif name == "escalate_to_engineer":
        result = cmms.escalate(args.get("reason", ""), args.get("machine_id", ""))
    elif name == "save_kb_entry":
        result = cmms.save_kb(args.get("title", "Untitled fix"), args.get("content", ""))
    else:
        result = {"error": f"unknown tool {name}"}

    ms = round((time.time() - t0) * 1000)
    if name == "search_knowledge":
        # citations are shown as chips, not an action card
        event_type = "citations"
        payload = {"query": args.get("query", ""),
                   "results": [
                       {"doc_id": r["doc_id"], "title": r["title"],
                        "section": r["section"], "score": r["score"]}
                       for r in result.get("results", [])
                   ]}
    else:
        event_type = "action"
        payload = {"tool": name, "args": args, "result": result}
    bus.emit(event_type, payload, session=session_id)
    from .state import stats
    stats.record_tool(ms)
    return result

