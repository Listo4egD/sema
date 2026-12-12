"""Реестр агентов: детерминированный матчинг профилей и статистика."""
from __future__ import annotations

from paths import PROFILES_DIR, REGISTRY_PATH, read_json, today, write_json, write_text
from state import SemaError


def load() -> dict:
    data = read_json(REGISTRY_PATH, None)
    if not isinstance(data, dict):
        data = {"version": 1, "agents": []}
    data.setdefault("version", 1)
    data.setdefault("agents", [])
    return data


def save(data: dict) -> None:
    write_json(REGISTRY_PATH, data)


def get(agent_id: str) -> dict | None:
    for agent in load()["agents"]:
        if agent.get("id") == agent_id:
            return agent
    return None


def match(domain: str, stack: str = "", tags: list[str] | None = None) -> dict | None:
    probe = {tag.strip().lower() for tag in (tags or []) if tag.strip()}
    probe.add((stack or "").strip().lower())
    probe.discard("")

    best: tuple[float, dict] | None = None
    for agent in load()["agents"]:
        score = 0.0
        agent_domain = (agent.get("domain") or "").lower()
        exact_domain = agent_domain == (domain or "").lower()
        if exact_domain:
            score += 3.0
        elif agent_domain in ("any", ""):
            score += 1.0
        agent_stack = {item.lower() for item in (agent.get("stack") or []) if item}
        stack_hits = len(agent_stack & probe)
        score += 3.0 * stack_hits
        tag_hits = len({tag.lower() for tag in (agent.get("tags") or [])} & probe)
        score += tag_hits
        # Домен — класс работы, стек — конкретная технология. Профиль из
        # смежного домена допустим, только если совпал стек или тег.
        if not exact_domain and agent_domain not in ("any", "") and not (stack_hits or tag_hits):
            continue

        stats = agent.get("stats") or {}
        success = int(stats.get("success", 0))
        fail = int(stats.get("fail", 0))
        rate = success / (success + fail) if (success + fail) else 0.5

        if score <= 0:
            continue
        candidate = (score + rate * 0.1, agent)
        if best is None or candidate[0] > best[0]:
            best = candidate
    return best[1] if best else None


def add(
    agent_id: str,
    name: str,
    *,
    domain: str = "any",
    stack: list[str] | None = None,
    tags: list[str] | None = None,
    prompt: str,
) -> dict:
    clean_id = (agent_id or "").strip().lower().replace(" ", "-")
    if not clean_id:
        raise SemaError("Не задан ИД агента")
    data = load()
    if any(agent.get("id") == clean_id for agent in data["agents"]):
        raise SemaError(f"Агент уже существует: {clean_id}")
    if len(prompt.strip()) < 40:
        raise SemaError("Системный промпт агента слишком короткий (минимум 40 символов)")

    profile_rel = f"profiles/{clean_id}.md"
    write_text(PROFILES_DIR / f"{clean_id}.md", prompt.strip() + "\n")
    entry = {
        "id": clean_id,
        "name": name or clean_id,
        "domain": domain or "any",
        "stack": [item.strip().lower() for item in (stack or []) if item.strip()],
        "tags": [item.strip().lower() for item in (tags or []) if item.strip()],
        "profile": profile_rel,
        "created": today(),
        "stats": {"runs": 0, "success": 0, "fail": 0},
    }
    data["agents"].append(entry)
    save(data)
    return entry


def bump(agent_id: str, ok: bool) -> dict | None:
    data = load()
    for agent in data["agents"]:
        if agent.get("id") != agent_id:
            continue
        stats = agent.setdefault("stats", {"runs": 0, "success": 0, "fail": 0})
        stats["runs"] = int(stats.get("runs", 0)) + 1
        stats["success" if ok else "fail"] = int(stats.get("success" if ok else "fail", 0)) + 1
        save(data)
        return agent
    return None
