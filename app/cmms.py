"""Mock CMMS: faults, work orders, inventory, escalations, KB entries, MTTR."""
import re
import sqlite3
import threading
import time
from pathlib import Path

from . import config
from .state import bus

_LOCK = threading.Lock()

# starting stock for the demo
SEED_INVENTORY = [
    ("BELT-T280", "T280 conveyor belt (Line 3 drive)", 3, "Store B, Rack 2", 2),
    ("VALVE-P16", "P16 hydraulic relief valve", 1, "Store B, Rack 3", 2),
    ("SENSOR-PT12", "PT12 pressure/temperature sensor", 6, "Store C, Rack 1", 3),
    ("MOTOR-5HP", "5HP induction motor (spare)", 0, "Store B, Rack 9", 1),
    ("FILTER-A22", "A22 air filter element", 8, "Store A, Rack 4", 4),
    ("COUPLING-L3", "Flexible coupling for Line 3 drive", 2, "Store C, Rack 5", 1),
]


def _connect():
    conn = sqlite3.connect(config.DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = _connect()
    with conn, _LOCK:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS faults(
                id TEXT PRIMARY KEY, machine_id TEXT, error_code TEXT,
                description TEXT, severity TEXT, created_at REAL);
            CREATE TABLE IF NOT EXISTS work_orders(
                id TEXT PRIMARY KEY, fault_id TEXT, machine_id TEXT, part_id TEXT,
                issue TEXT, priority TEXT, status TEXT, created_at REAL, resolved_at REAL);
            CREATE TABLE IF NOT EXISTS inventory(
                part_id TEXT PRIMARY KEY, name TEXT, qty INTEGER,
                location TEXT, min_qty INTEGER);
            CREATE TABLE IF NOT EXISTS escalations(
                id TEXT PRIMARY KEY, reason TEXT, machine_id TEXT,
                status TEXT, created_at REAL);
            CREATE TABLE IF NOT EXISTS kb_entries(
                id TEXT PRIMARY KEY, title TEXT, content TEXT, created_at REAL);
            """
        )
        have = conn.execute("SELECT COUNT(*) c FROM inventory").fetchone()["c"]
        if not have:
            conn.executemany("INSERT INTO inventory VALUES (?,?,?,?,?)", SEED_INVENTORY)


def reset():
    """Back to a clean demo: no faults, work orders, escalations or captured
    knowledge, and stock at its starting values."""
    conn = _connect()
    removed = {}
    with conn, _LOCK:
        for table in ("work_orders", "faults", "escalations", "kb_entries"):
            removed[table] = conn.execute(f"SELECT COUNT(*) c FROM {table}").fetchone()["c"]
            conn.execute(f"DELETE FROM {table}")
        conn.execute("DELETE FROM inventory")
        conn.executemany("INSERT INTO inventory VALUES (?,?,?,?,?)", SEED_INVENTORY)
    # the knowledge files written by save_kb go too
    for path in Path(config.CORPUS_DIR).glob("kb-*.md"):
        path.unlink(missing_ok=True)
    from . import rag
    rag.reload()
    return removed


def _next_id(conn, table, prefix, start):
    row = conn.execute(
        f"SELECT id FROM {table} ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if row is None:
        return f"{prefix}{start}"
    num = int(re.sub(r"\D", "", row["id"]) or start - 1) + 1
    return f"{prefix}{num}"


def log_fault(machine_id, error_code, description, severity):
    conn = _connect()
    now = time.time()
    with conn, _LOCK:
        fid = _next_id(conn, "faults", "F-", 101)
        conn.execute(
            "INSERT INTO faults VALUES (?,?,?,?,?,?)",
            (fid, machine_id, error_code, description, severity or "medium", now),
        )
    return {"fault_id": fid, "machine_id": machine_id, "error_code": error_code,
            "description": description, "severity": severity or "medium", "logged": True}


def create_work_order(machine_id, part_id, issue, priority):
    conn = _connect()
    now = time.time()
    with conn, _LOCK:
        woid = _next_id(conn, "work_orders", "WO-", 4821)
        conn.execute(
            "INSERT INTO work_orders VALUES (?,?,?,?,?,?,?,?,?)",
            (woid, None, machine_id, part_id, issue, priority or "normal", "open", now, None),
        )
    result = {"work_order_id": woid, "machine_id": machine_id, "part_id": part_id,
              "issue": issue, "priority": priority or "normal", "status": "open"}
    bus.emit("work_order", result)
    return result


def resolve_work_order(work_order_id, note=""):
    conn = _connect()
    now = time.time()
    with conn, _LOCK:
        row = conn.execute(
            "SELECT created_at, status FROM work_orders WHERE id=?",
            (work_order_id.upper(),),
        ).fetchone()
        if row is None:
            return {"resolved": False, "error": f"work order {work_order_id} not found"}
        if row["status"] == "resolved":
            return {"resolved": True, "work_order_id": work_order_id.upper(),
                    "mttr_minutes": None, "note": "already resolved"}
        conn.execute(
            "UPDATE work_orders SET status='resolved', resolved_at=? WHERE id=?",
            (now, work_order_id.upper()),
        )
    mttr = round((now - row["created_at"]) / 60.0, 1)
    return {"resolved": True, "work_order_id": work_order_id.upper(),
            "mttr_minutes": mttr, "note": note or "closed after fix verified"}


def list_work_orders(machine_id=""):
    """Open work orders, newest first, optionally for one machine."""
    conn = _connect()
    q = "SELECT * FROM work_orders WHERE status='open'"
    params = ()
    if (machine_id or "").strip():
        q += " AND lower(machine_id) LIKE ?"
        params = ("%" + machine_id.strip().lower() + "%",)
    q += " ORDER BY id DESC LIMIT 20"
    with conn:
        return [dict(r) for r in conn.execute(q, params)]


def check_inventory(part_name):
    conn = _connect()
    q = (part_name or "").strip().lower()
    with conn:
        rows = conn.execute("SELECT * FROM inventory").fetchall()
    for r in rows:
        hay = f"{r['part_id']} {r['name']}".lower()
        if q and (q in hay or hay in q):
            d = dict(r)
            d["low_stock"] = d["qty"] <= d["min_qty"]
            return {"found": True, **d}
    return {"found": False, "query": part_name,
            "hint": "Ask user to confirm the part name, or search_knowledge for the right part id"}


def escalate(reason, machine_id):
    conn = _connect()
    with conn, _LOCK:
        eid = _next_id(conn, "escalations", "ESC-", 1)
        conn.execute(
            "INSERT INTO escalations VALUES (?,?,?,?,?)",
            (eid, reason, machine_id, "pending", time.time()),
        )
    result = {"escalation_id": eid, "reason": reason, "machine_id": machine_id,
              "status": "paging senior engineer on duty"}
    bus.emit("escalation", result)
    return result


def resolve_escalation(escalation_id):
    conn = _connect()
    with conn, _LOCK:
        conn.execute("UPDATE escalations SET status='acknowledged' WHERE id=?",
                      (escalation_id,))
    return {"escalation_id": escalation_id, "status": "acknowledged"}


def save_kb(title, content):
    """Spoken knowledge capture: store in DB and as a corpus file so RAG picks it up."""
    conn = _connect()
    with conn, _LOCK:
        kid = _next_id(conn, "kb_entries", "KB-", 1)
        conn.execute("INSERT INTO kb_entries VALUES (?,?,?,?)",
                     (kid, title, content, time.time()))
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40] or kid.lower()
    path = Path(config.CORPUS_DIR) / f"kb-{kid.lower()}-{slug}.md"
    path.write_text(
        f"Title: {title}\nSource: Technician spoken knowledge capture (Sahayak)\n"
        f"Language: mixed\n\n## What worked\n\n{content}\n",
        encoding="utf-8",
    )
    result = {"saved": True, "kb_id": kid, "title": title, "file": path.name}
    bus.emit("kb_entry", result)
    # corpus changed, tell RAG to reload
    from . import rag
    rag.reload()
    return result


def get_state():
    conn = _connect()
    with conn:
        wos = [dict(r) for r in conn.execute(
            "SELECT * FROM work_orders ORDER BY id DESC LIMIT 20")]
        inv = [dict(r) for r in conn.execute("SELECT * FROM inventory ORDER BY part_id")]
        escs = [dict(r) for r in conn.execute(
            "SELECT * FROM escalations ORDER BY id DESC LIMIT 20")]
        kbs = [dict(r) for r in conn.execute(
            "SELECT * FROM kb_entries ORDER BY id DESC LIMIT 20")]
        faults = [dict(r) for r in conn.execute(
            "SELECT * FROM faults ORDER BY id DESC LIMIT 20")]
    resolved = [w for w in wos if w["status"] == "resolved" and w["resolved_at"]]
    mttrs = [round((w["resolved_at"] - w["created_at"]) / 60.0, 1)
             for w in resolved if w["created_at"]]
    return {
        "work_orders": wos,
        "inventory": inv,
        "escalations": escs,
        "kb_entries": kbs,
        "faults": faults,
        "mttr": {
            "count": len(mttrs),
            "avg_minutes": round(sum(mttrs) / len(mttrs), 1) if mttrs else None,
            "list": mttrs,
        },
    }
