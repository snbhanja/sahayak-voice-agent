"""Human-in-the-loop guard for write actions.

A voice agent on a noisy floor can mishear an id or a part number. So no tool
that writes to the CMMS or the knowledge base may run until two things are
true:

1. The agent has called propose_action with the exact details (this is what
   it reads back to the technician).
2. The technician's own words after that contain a clear yes and no refusal.

If the agent later calls the action with different details, it is blocked
again and must read back the new details.
"""
import re
import time

WRITE_TOOLS = ("log_fault", "create_work_order", "resolve_work_order", "save_kb_entry")

SAME_TURN_WINDOW_S = 20

# Fields that identify the action. They must match the approved proposal.
KEY_FIELDS = {
    "log_fault": ("machine_id", "error_code"),
    "create_work_order": ("machine_id", "part_id", "issue"),
    "resolve_work_order": ("work_order_id",),
    "save_kb_entry": ("title",),
}

# Clear yes words in Hinglish, Hindi, English and Tamil (script and roman).
# Devanagari is separate: the lookarounds in _YES only guard a-z, and the
# Hindi recognizer writes short answers like "हाँ।" in Devanagari script.
_YES = re.compile(
    r"(?i)(?<![a-z])(haan|han|haanji|hanji|yes|yeah|yep|yup|ok|okay|theek|thik|confirm(?:ed)?|"
    r"karo|kardo|kar\s*do|karna\s*hai|kar\s*dijiye|bana\s*do|banao|bana\s*dijiye|"
    r"go\s*ahead|do\s*it|proceed|correct|sahi|bilkul|pakka|sure|"
    r"aama|aamaa|sari|ஆமா|சரி|ஓகே)(?![a-z])"
)
_YES_DE = re.compile(
    r"(हाँ|हां|जी\s*हाँ|जी\s*हां|ठीक|थीक|ओके|करो|कर\s*दो|कर\s*दीजिए|कर\s*दें|"
    r"बना\s*दो|बना\s*दीजिए|बना\s*दें|लगा\s*दो|लिख\s*दो|भर\s*दो|सही|बिल्कुल|पक्का)"
)
# Refusal words. A refusal always wins over a yes in the same sentence.
_NO = re.compile(
    r"(?i)(?<![a-z])(nahi|nahin|nahee|mat|no|cancel|rukko|ruko|ruk\s*jao|stop|abort|"
    r"rehne\s*do|vendam|illai|வேண்டாம்|இல்ல)(?![a-z])"
)
_NO_DE = re.compile(
    r"(नहीं|नही|मत\s|मत$|रुको|रुकिए|रुक\s*जाओ|रुकिए|रहने\s*दो|रहने\s*दीजिए|रद्द|कैंसल|कैंसिल|वेण्डाम्|வேண்டாம்|இல்ல)"
)


def _norm(value) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip().lower()


def says_yes(text: str) -> bool:
    """True when the technician's words contain a clear yes and no refusal."""
    if not text:
        return False
    if _NO.search(text) or _NO_DE.search(text):
        return False
    return bool(_YES.search(text) or _YES_DE.search(text))


def says_no(text: str) -> bool:
    return bool(text) and bool(_NO.search(text) or _NO_DE.search(text))


class ActionGuard:
    """One per Live session."""

    def __init__(self):
        self.pending = None            # {"action","args","at"}
        self.turns = []                # [(ts, text)] final user transcripts
        self.blocked = 0               # how many writes were held back

    def note_user_turn(self, text, ts=None):
        """Called with the final transcript of each technician turn."""
        self.turns.append((ts or time.time(), text or ""))
        if len(self.turns) > 40:
            self.turns = self.turns[-40:]
        if self.pending and says_no(text):
            # the technician refused: the proposal is off the table
            self.pending = None

    def propose(self, action: str, args: dict) -> dict:
        self.pending = {"action": action, "args": dict(args or {}), "at": time.time()}
        return self.pending

    def heard_since_proposal(self) -> str:
        """What the technician said after the proposal (or in the same turn)."""
        if not self.pending:
            return ""
        at = self.pending["at"]
        after = [t for ts, t in self.turns if ts >= at]
        if after:
            return " ".join(after)
        # The proposal was made while handling the technician's latest turn
        # (for example "log it, yes"). That turn counts, but only if it is
        # recent: an old yes to something else must not approve a new action.
        if self.turns and at - self.turns[-1][0] <= SAME_TURN_WINDOW_S:
            return self.turns[-1][1]
        return ""

    def approve(self, action: str, args: dict):
        """Returns None when the action may run, else a guidance message."""
        p = self.pending
        if not p or p["action"] != action:
            self.blocked += 1
            return ("The technician has not approved this action. Call propose_action with the "
                    "exact details, read them back to the technician, and ask if they confirm. "
                    "Call this action only after they say yes.")
        heard = self.heard_since_proposal()
        if not says_yes(heard):
            self.blocked += 1
            return ("The technician has not said yes yet. Tell the technician exactly what you "
                    "will do and ask for a clear yes or no. Do not repeat the action until "
                    "they agree.")
        for key in KEY_FIELDS.get(action, ()):
            if _norm(args.get(key)) != _norm(p["args"].get(key)):
                self.blocked += 1
                return (f"The {key} is different from what the technician approved "
                        f"('{_norm(args.get(key)) or 'empty'}' instead of "
                        f"'{_norm(p['args'].get(key)) or 'empty'}'). Call propose_action again "
                        "with the new details, read them back and ask again.")
        self.pending = None
        return None
