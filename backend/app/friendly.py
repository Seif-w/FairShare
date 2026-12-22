"""Turns technical validation errors into one plain sentence a person can act on."""
LABEL = {"email": "your email", "password": "your password", "name": "a name", "title": "a title",
         "description": "a description", "weight": "the weight", "hours": "the hours",
         "capacity": "the weekly hours", "date": "the date", "start_date": "the start date",
         "deadline": "the deadline", "due_date": "the due date", "comment": "a comment", "reason": "a reason",
         "decision": "a decision", "new_value": "the new value", "evidence_ref": "the evidence",
         "min_task_count": "the minimum task count", "role": "a role", "kind": "an account type",
         "team_name": "a team name", "refresh_token": "your session"}
RANGE = {"weight": "The weight must be more than 0 and at most 100 points.",
         "hours": "The hours must be more than 0 and at most 24.",
         "capacity": "The weekly hours must be more than 0 and at most 168."}


def human_validation(errors) -> str:
    e = errors[0]
    loc = [str(x) for x in e.get("loc", []) if x not in ("body", "query", "path")]
    f = loc[-1] if loc else "this"
    label, t, msg = LABEL.get(f, f.replace("_", " ")), e.get("type", ""), e.get("msg", "")
    if f == "email" and t != "missing":
        return "That doesn't look like an email address. It should look like name@university.edu."
    if t == "missing":
        return f"Please fill in {label}."
    if t == "string_too_short":
        return f"Please fill in {label}."
    if t.startswith("value_error") or t == "assertion_error":
        m = msg.removeprefix("Value error, ").strip()
        return m[:1].upper() + m[1:] + ("" if m.endswith((".", "?", "!")) else ".")
    if t in ("greater_than", "less_than", "greater_than_equal", "less_than_equal", "decimal_max_places"):
        return RANGE.get(f, f"{label[:1].upper() + label[1:]} is outside the allowed range.")
    if t in ("literal_error", "enum"):
        return f"Please choose one of the allowed options for {label}."
    if t.startswith("date") or "datetime" in t:
        return f"Please enter a valid date for {label}."
    if t.endswith("_parsing") or t.endswith("_type"):
        return f"Please enter a number for {label}." if f in RANGE or "count" in f else f"Please check {label} and try again."
    return f"Please check {label} and try again."
