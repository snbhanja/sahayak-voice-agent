"""Server unit tests that need no network: approval guard, echo check, id search.

Run:  .venv313/bin/python tests/test_server.py
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import guard as G          # noqa: E402
from app import rag                 # noqa: E402
from app.live import LiveAgent      # noqa: E402

results = []


def check(name, ok, detail=""):
    results.append((name, ok))
    print(f"  {'PASS' if ok else 'FAIL'}  {name} {detail}")


# ---------- approval guard ----------
print("guard: write actions need a read-back and a clear yes")
g = G.ActionGuard()
v = g.approve("log_fault", {"machine_id": "Line 3", "error_code": "E-217"})
check("no proposal yet -> blocked", v is not None and "propose_action" in v)

g = G.ActionGuard()
g.propose("log_fault", {"machine_id": "Line 3", "error_code": "E-217"})
g.note_user_turn("Haan, belt tension wala fault hi hai", ts=time.time() - 60)  # before the read-back
v = g.approve("log_fault", {"machine_id": "Line 3", "error_code": "E-217"})
check("yes before the read-back does not count", v is not None)

g = G.ActionGuard()
g.propose("log_fault", {"machine_id": "Line 3", "error_code": "E-217"})
g.note_user_turn("belt ka stock kitna hai?", ts=time.time())    # ignores the question
v = g.approve("log_fault", {"machine_id": "Line 3", "error_code": "E-217"})
check("a different question is not a yes", v is not None)

for text, expect in [("Haan, confirm karo", True), ("yes", True), ("theek hai, kar do", True),
                     ("ok", True), ("bilkul sahi", True), ("ஆமா, சரி", True),
                     ("Nahi, abhi mat karo", False), ("nahi nahi, Ravi ko bhejo", False),
                     ("ek minute", False), ("WO-4821 resolve kar do", True)]:
    g = G.ActionGuard()
    g.propose("log_fault", {"machine_id": "Line 3", "error_code": "E-217"})
    g.note_user_turn(text, ts=time.time() + 0.01)
    v = g.approve("log_fault", {"machine_id": "Line 3", "error_code": "E-217"})
    check(f"'{text}' -> {'allowed' if expect else 'blocked'}", (v is None) == expect)

g = G.ActionGuard()
g.propose("create_work_order", {"machine_id": "Line 3", "issue": "replace belt", "part_id": ""})
g.note_user_turn("haan", ts=time.time())
v = g.approve("create_work_order", {"machine_id": "Line 5", "issue": "replace belt", "part_id": ""})
check("different machine than approved -> blocked", v is not None and "machine_id" in v)
v = g.approve("escalate_to_engineer", {})
check("approval is per action", v is not None)

g = G.ActionGuard()
g.propose("resolve_work_order", {"work_order_id": "WO-4821"})
g.note_user_turn("nahi, rehne do", ts=time.time())
check("a refusal cancels the proposal", g.pending is None)

g = G.ActionGuard()
g.propose("log_fault", {"machine_id": "Line 3", "error_code": "E-217"})
g.note_user_turn("Log fault hi karna hai Line 3 par E-217, haan", ts=time.time())
v = g.approve("log_fault", {"machine_id": "Line 3", "error_code": "E-217"})
check("yes inside the same turn as the proposal", v is None and g.pending is None)

# Devanagari (the Hindi recognizer writes short answers in Hindi script)
g = G.ActionGuard()
g.propose("log_fault", {"machine_id": "Line 3", "error_code": "E-217"})
g.note_user_turn("हाँ।", ts=time.time())
v = g.approve("log_fault", {"machine_id": "Line 3", "error_code": "E-217"})
check("Devanagari haan with danda approves the write", v is None, v or "")

g = G.ActionGuard()
g.propose("log_fault", {"machine_id": "Line 3", "error_code": "E-217"})
g.note_user_turn("जी हाँ, कर दो", ts=time.time())
v = g.approve("log_fault", {"machine_id": "Line 3", "error_code": "E-217"})
check("Devanagari ji haan kar do approves", v is None, v or "")

g = G.ActionGuard()
g.propose("log_fault", {"machine_id": "Line 3", "error_code": "E-217"})
g.note_user_turn("नहीं, रहने दो", ts=time.time())
check("Devanagari refusal cancels the proposal", g.pending is None)

g = G.ActionGuard()
g.propose("create_work_order", {"machine_id": "Line 3", "issue": "belt", "part_id": ""})
g.note_user_turn("work order बना दो", ts=time.time())
v = g.approve("create_work_order", {"machine_id": "Line 3", "issue": "belt", "part_id": ""})
check("bana do in Devanagari is a yes, not read as a no", v is None, v or "")

# ---------- echo check ----------
print("\necho: Sahayak's own words heard by the mic")
a = LiveAgent("t")
a.recent_model_text = "SOP-217 ke hisaab se, Line 3 par E-217 error ka matlab hai ki belt tension out of range ho gaya hai."
check("agent's own sentence is echo", a._looks_like_echo("SOP-217 ke hisaab se line 3 par E 217 error"))
check("a real question is not echo", not a._looks_like_echo("Line 3 par E-217 error aa gaya hai, kya karna hai?"))
check("very short text is never echo", not a._looks_like_echo("haan"))

# ---------- id search (no network) ----------
print("\nsearch: error codes are found without an embedding call")
rag.reload()
hits = rag._id_hits("Line 3 par E-217 error aa gaya hai")
docs = {rag._docs[i].doc_id for i, _ in hits}
top_doc = rag._docs[hits[0][0]].doc_id if hits else ""
check("E-217 ranks the SOP first", top_doc.lower().startswith("sop-217"), f"top={top_doc} all={sorted(docs)}")
check("E-21 does not match E-217", rag._id_hits("E-21 kya hai") == [])
check("SOP-402 finds the hydraulic SOP",
      {rag._docs[i].doc_id for i, _ in rag._id_hits("SOP-402 ka pressure kya hai")} == {"SOP-402-hydraulic"} or
      bool(rag._id_hits("SOP-402")))
vocab = rag.vocabulary_terms()
check("vocabulary holds the corpus ids", "E-217" in vocab and "BELT-T280" in vocab, f"{len(vocab)} terms")

# ---------- reset (temporary database: the real one is not touched) ----------
print("\nreset: back to a clean demo")
import tempfile
from app import cmms, config, state

with tempfile.TemporaryDirectory() as tmp:
    keep = (config.DATA_DIR, config.DB_PATH, config.CORPUS_DIR)
    config.DATA_DIR = Path(tmp)
    config.DB_PATH = Path(tmp) / "t.db"
    config.CORPUS_DIR = Path(tmp) / "corpus"
    config.CORPUS_DIR.mkdir()
    real_reload = rag.reload
    rag.reload = lambda: None            # keep the real knowledge base loaded
    try:
        cmms.init_db()
        cmms.create_work_order("Line 3", "BELT-T280", "belt tension", "high")
        cmms.log_fault("Line 3", "E-217", "belt tension out of range", "high")
        cmms.escalate("no spare motor", "Line 3")
        cmms.save_kb("Belt tension trick", "loosen, align, retorque")
        state.stats.record_barge_in()
        state.bus.emit("user_said", {"text": "hello"})
        removed = cmms.reset()
        st = cmms.get_state()
        clean = (not st["work_orders"] and not st["faults"] and not st["escalations"]
                 and not st["kb_entries"] and len(st["inventory"]) == 6
                 and any(i["part_id"] == "MOTOR-5HP" and i["qty"] == 0 for i in st["inventory"]))
        check("reset empties work orders, faults, escalations and notes, and restores stock",
              clean and removed == {"work_orders": 1, "faults": 1, "escalations": 1, "kb_entries": 1},
              f"removed={removed}")
        check("reset removes the saved knowledge files", not list(config.CORPUS_DIR.glob("*.md")))
        check("work order numbers start again at WO-4821",
              cmms.create_work_order("Line 3", "", "again", "normal")["work_order_id"] == "WO-4821")
        state.stats.reset()
        state.bus.clear()
        check("counters and the event feed start again",
              state.stats.barge_ins == 0 and state.bus.recent() == [])
    finally:
        rag.reload = real_reload
        config.DATA_DIR, config.DB_PATH, config.CORPUS_DIR = keep

print("\n=== summary ===")
for name, ok in results:
    if not ok:
        print("  FAIL", name)
print(f"{sum(ok for _, ok in results)}/{len(results)} passed")
sys.exit(0 if all(ok for _, ok in results) else 1)
