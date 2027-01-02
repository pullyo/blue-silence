"""A deliberately deterministic head-chef: named recipes, not automatic planning."""
from .contracts import validate

def plan(raw):
    if not isinstance(raw, dict) or "recipe" not in raw:
        return validate(raw)
    if set(raw) - {"provider_chain","rotate"} != {"id","goal","recipe"} or raw["recipe"] != "settings-demo":
        raise ValueError("unknown recipe; use settings-demo or provide explicit cards")
    def order(id, path, requires):
        return {"id":id, "goal":raw["goal"], "requires":requires, "ensures":["ready"],
                "allow_files":[path], "forbid_files":["tests/contract.txt"], "max_tokens":8000,
                "max_attempts":2, "max_seconds":30, "verify_cmd":"fixture-ready"}
    routing = {key: raw[key] for key in ("provider_chain", "rotate") if key in raw}
    return validate({"id":raw["id"],"cards":[order("storage","storage.txt",[]),
        order("screen","screen.txt",[]),order("summary","summary.txt",["storage","screen"])],
        **routing})


def ready_cards(cards, done):
    return [c for c in cards if c["id"] not in done and set(c["requires"]) <= done]
