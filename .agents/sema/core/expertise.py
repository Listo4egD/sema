"""Библиотека экспертизы: индекс, отбор, срез контекста, слияние знаний."""
from __future__ import annotations

import re
from pathlib import Path

from paths import (
    ARCHIVE_DIR,
    EXPERTISE_DIR,
    INDEX_PATH,
    RUNS_DIR,
    load_config,
    read_text,
    slug,
    today,
    write_text,
)
from state import SemaError

PRACTICES = "## 👍"
ANTI = "## 👎"

# Доля лимита, до которой уплотняется файл: запас нужен, чтобы следующее
# слияние не упиралось в потолок сразу же.
KEEP_RATIO = 0.85
WARN_PCT = 90

_WORD_RE = re.compile(r"[A-Za-zА-Яа-яЁё0-9_]+")
_PROV_RE = re.compile(r"\s*`←[^`]*`\s*$")
_WEIGHT_RE = re.compile(r"вес\s+(\d+)")

_STOPWORDS = {
    "для", "как", "что", "это", "или", "при", "все", "если", "чтобы", "надо",
    "нужно", "сделай", "добавь", "создай", "код", "файл", "проект", "задач",
    "the", "and", "for", "with", "that", "this", "add", "make", "file", "code",
}


def tokens(text: str) -> set[str]:
    result = set()
    for word in _WORD_RE.findall((text or "").lower()):
        if len(word) < 3 or word in _STOPWORDS:
            continue
        result.add(word[:24])
    return result


# --------------------------------------------------------------- index API
def load_index() -> list[dict]:
    text = read_text(INDEX_PATH)
    rows: list[dict] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if len(cells) < 6:
            continue
        if set(cells[0]) <= {"-", ":", " "} or cells[0].lower() == "id":
            continue
        rows.append(
            {
                "id": cells[0],
                "domain": cells[1],
                "stack": cells[2],
                "tags": [tag.strip().lower() for tag in cells[3].split(",") if tag.strip()],
                "file": cells[4],
                "about": cells[5],
            }
        )
    return rows


def ensure_index_row(rel_path: str) -> str:
    """Добавляет строку в индекс, если файл экспертизы создан по требованию."""
    rel_path = rel_path.replace("\\", "/").strip("/")
    if not rel_path or not (EXPERTISE_DIR / rel_path).exists():
        return ""
    if any(row["file"] == rel_path for row in load_index()):
        return ""

    domain = rel_path.split("/", 1)[0] if "/" in rel_path else "general"
    stem = Path(rel_path).stem
    stack = "—" if stem in ("general", domain) else stem
    tags = "общие" if stack == "—" else stack
    base_id = f"{domain[:4]}-{slug(stack if stack != '—' else domain, 20)}"
    existing = {row["id"] for row in load_index()}
    row_id = base_id
    counter = 2
    while row_id in existing:
        row_id = f"{base_id}-{counter}"
        counter += 1
    line = (
        f"| {row_id} | {domain} | {stack} | {tags} | {rel_path} | "
        f"правила: {Path(rel_path).stem} |"
    )
    lines = read_text(INDEX_PATH).rstrip("\n").splitlines()
    table = [index for index, item in enumerate(lines) if item.strip().startswith("|")]
    if table:
        lines.insert(table[-1] + 1, line)
    else:
        lines.extend(["", "| id | домен | стек | теги | файл | о чём |", "|---|---|---|---|---|---|", line])
    write_text(INDEX_PATH, "\n".join(lines) + "\n")
    return row_id


def normalize_stack(value: str) -> str:
    normalized = (value or "").strip().lower()
    return _STACK_ALIASES.get(normalized, normalized)


_STACK_ALIASES = {
    "ts": "js",
    "typescript": "js",
    "javascript": "js",
    "node": "js",
    "nodejs": "js",
    "golang": "go",
    "py": "python",
}


def match(
    task_text: str,
    *,
    domain: str,
    stack: str = "",
    tags: list[str] | None = None,
    limit: int | None = None,
    extra_domains: list[str] | None = None,
) -> list[dict]:
    """Детерминированный отбор файлов экспертизы по домену, стеку и тегам."""
    cfg = load_config()
    limit = limit or int(cfg.get("context_files_max", 3))
    probe = tokens(" ".join([task_text or "", stack or "", " ".join(tags or [])]))
    allowed_domains = {domain.lower()} | {d.lower() for d in (extra_domains or [])}
    allowed_domains.discard("")
    task_stack = normalize_stack(stack)

    scored: list[tuple[float, str, dict]] = []
    for row in load_index():
        row_domain = (row["domain"] or "").lower()
        if row_domain not in ("", "—", "-", "any") and row_domain not in allowed_domains:
            continue
        score = 0.0
        if row_domain in allowed_domains:
            score += 3.0
        row_stack = normalize_stack(row["stack"])
        tag_overlap = len(set(row["tags"]) & probe)
        if row_stack in ("", "—", "-", "any"):
            score += 1.0
        elif task_stack:
            if row_stack != task_stack:
                continue  # чужой стек в контекст не подмешиваем
            score += 3.0
        elif not tag_overlap:
            continue  # стек не задан: нужен хотя бы тег
        else:
            score += 0.5
        score += tag_overlap
        score += min(len(tokens(row["about"]) & probe), 3) * 0.5
        if score <= 0:
            continue
        scored.append((score, row["id"], row))

    scored.sort(key=lambda item: (-item[0], item[1]))
    selected = [dict(row, score=round(score, 1)) for score, _, row in scored[:limit]]
    if not selected:
        for row in load_index():
            if (row["domain"] or "").lower() in ("", "—", "any") and "general" in row["file"]:
                selected = [dict(row, score=0.0)]
                break
    return selected


# ------------------------------------------------------------- rule parsing
def parse_rules(text: str) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {"practices": [], "anti": []}
    current: str | None = None
    for line in (text or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("## "):
            if stripped.startswith(PRACTICES):
                current = "practices"
            elif stripped.startswith(ANTI):
                current = "anti"
            else:
                current = None
            continue
        if current and stripped.startswith("* "):
            item = stripped[2:].strip()
            if item:
                sections[current].append(item)
    return sections


def split_provenance(item: str) -> tuple[str, str]:
    match_ = _PROV_RE.search(item)
    if not match_:
        return item.strip(), ""
    return item[: match_.start()].strip(), match_.group(0).strip()


def extract_weight(item: str) -> int:
    match_ = _WEIGHT_RE.search(item)
    return int(match_.group(1)) if match_ else 0


def item_key(item: str) -> str:
    body, _ = split_provenance(item)
    normalized = re.sub(r"[^a-zа-яё0-9]+", " ", body.lower()).strip()
    return normalized[:120]


def _find_item(lines: list[str], header: str, key: str) -> int | None:
    start = _section_start(lines, header)
    if start is None:
        return None
    for index in range(start + 1, len(lines)):
        stripped = lines[index].strip()
        if stripped.startswith("## "):
            break
        if stripped.startswith("* ") and item_key(stripped[2:]) == key:
            return index
    return None


def _section_start(lines: list[str], header: str) -> int | None:
    for index, line in enumerate(lines):
        if line.strip().startswith(header):
            return index
    return None


def _section_end(lines: list[str], header: str) -> int:
    start = _section_start(lines, header)
    if start is None:
        lines.extend(["", header, ""])
        return len(lines) - 1
    end = start + 1
    last_item = start
    for index in range(start + 1, len(lines)):
        stripped = lines[index].strip()
        if stripped.startswith("## "):
            break
        end = index + 1
        if stripped.startswith("* "):
            last_item = index
    return last_item + 1 if last_item > start else end


def validate_text(text: str, cfg: dict | None = None) -> list[str]:
    cfg = cfg or load_config()
    errors: list[str] = []
    if not any(line.strip().startswith(PRACTICES) for line in text.splitlines()):
        errors.append("нет раздела «👍 Практики»")
    if not any(line.strip().startswith(ANTI) for line in text.splitlines()):
        errors.append("нет раздела «👎 Анти-паттерны»")
    size = len(text.encode("utf-8"))
    limit_bytes = int(cfg.get("expertise_max_bytes", 65536))
    if size > limit_bytes:
        errors.append(f"файл больше лимита ({size} > {limit_bytes} байт)")
    rules = parse_rules(text)
    total = len(rules["practices"]) + len(rules["anti"])
    if total > int(cfg.get("expertise_max_rules", 120)):
        errors.append(f"слишком много правил ({total})")
    for group in rules.values():
        for item in group:
            if len(item) < 8:
                errors.append(f"правило слишком короткое: {item!r}")
                break
    return errors


# --------------------------------------------------- уплотнение и архив правил
def _rule_date(item: str) -> str:
    found = re.search(r"\d{4}-\d{2}-\d{2}", item)
    return found.group(0) if found else "0000-00-00"


def _is_seed(item: str) -> bool:
    """Базовые правила шаблона и init: вытесняются последними."""
    provenance = split_provenance(item)[1].lower()
    return "seed" in provenance or "init" in provenance


def _rule_holders(lines: list[str]) -> list[dict]:
    """Собрать правила файла вместе с номерами строк и признаками ценности."""
    holders: list[dict] = []
    current = ""
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith(PRACTICES):
            current = "practices"
            continue
        if stripped.startswith(ANTI):
            current = "anti"
            continue
        if stripped.startswith("## "):
            current = ""
            continue
        if current and stripped.startswith("* "):
            item = stripped[2:].strip()
            if len(item) >= 8:
                holders.append(
                    {
                        "line": index,
                        "section": current,
                        "item": item,
                        "seed": _is_seed(item),
                        "weight": extract_weight(item),
                        "date": _rule_date(item),
                    }
                )
    return holders


def fit_limits(text: str, cfg: dict | None = None, *, force: bool = False) -> tuple[str, list[dict]]:
    """Уложить файл в лимиты, вытеснив наименее ценные правила.

    Порядок вытеснения детерминированный: сначала правила без провенанса seed,
    затем с меньшим весом, затем более старые. Базовые seed-правила уходят
    последними, чтобы шаблон не терял опору. Вытесненные правила возвращаются
    вызывающему: он пишет их в архив, ничего не пропадает.

    По умолчанию файл не трогается, пока не превышен жёсткий лимит. `force`
    уплотняет и файл выше целевой доли — это режим `knowledge compact`.
    """
    cfg = cfg or load_config()
    max_rules = int(cfg.get("expertise_max_rules", 120))
    max_bytes = int(cfg.get("expertise_max_bytes", 65536))
    target_rules = max(1, int(max_rules * KEEP_RATIO))
    target_bytes = int(max_bytes * KEEP_RATIO)

    lines = text.splitlines()
    holders = _rule_holders(lines)
    if not holders:
        return text, []

    total_bytes = len(text.encode("utf-8"))
    rules_left = len(holders)
    over_limit = rules_left > max_rules or total_bytes > max_bytes
    if not over_limit and not force:
        return text, []
    if rules_left <= target_rules and total_bytes <= target_bytes:
        return text, []

    order = sorted(holders, key=lambda h: (h["seed"], h["weight"], h["date"], h["line"]))
    section_left = {
        section: sum(1 for holder in holders if holder["section"] == section)
        for section in ("practices", "anti")
    }
    dropped: set[int] = set()
    archived: list[dict] = []
    for holder in order:
        if rules_left <= target_rules and total_bytes <= target_bytes:
            break
        # Последнее правило раздела не вытесняем: пустой раздел обесценивает файл.
        if section_left[holder["section"]] <= 1:
            continue
        dropped.add(holder["line"])
        archived.append({"section": holder["section"], "item": holder["item"]})
        section_left[holder["section"]] -= 1
        rules_left -= 1
        total_bytes -= len((lines[holder["line"]].rstrip() + "\n").encode("utf-8"))

    if not archived:
        return text, []
    kept = [line for index, line in enumerate(lines) if index not in dropped]
    return "\n".join(kept).rstrip() + "\n", archived


def archive_rel_path(rel_path: str) -> str:
    return f".archive/{rel_path.replace('\\', '/').strip('/')}"


def resolve_file(rel_path: str) -> Path:
    """Путь файла внутри expertise/: выход за каталог запрещён."""
    rel = (rel_path or "").replace("\\", "/").strip("/")
    root = EXPERTISE_DIR.resolve()
    path = (EXPERTISE_DIR / rel).resolve() if rel else root
    if not rel or ".." in rel.split("/") or (path != root and root not in path.parents):
        raise SemaError(f"Недопустимый путь экспертизы: {rel_path!r}")
    return path


def append_archive(rel_path: str, archived: list[dict]) -> Path:
    """Дописать вытесненные правила в архив, зеркалящий путь активного файла."""
    rel_path = rel_path.replace("\\", "/").strip("/")
    path = ARCHIVE_DIR / rel_path
    existing = read_text(path)
    if existing.strip():
        lines = existing.rstrip("\n").splitlines()
    else:
        lines = [
            f"# Архив экспертизы: {rel_path}",
            "",
            "Правила вытеснены из активного файла по лимиту. В контекст воркера",
            "они не попадают, но остаются здесь, чтобы знание не потерялось.",
        ]
    lines.extend(["", f"## {today()} ← {rel_path}"])
    for section, title in (("practices", "Практики"), ("anti", "Анти-паттерны")):
        items = [entry["item"] for entry in archived if entry["section"] == section]
        if not items:
            continue
        lines.extend(["", f"**{title}**"])
        lines.extend(f"* {item}" for item in items)
    write_text(path, "\n".join(lines).rstrip() + "\n")
    return path


def _is_archive(path: Path) -> bool:
    try:
        return ".archive" in path.relative_to(EXPERTISE_DIR).parts
    except ValueError:
        return False


def usage_rows() -> list[dict]:
    """Заполнение файлов экспертизы относительно лимитов: для проверки и doctor."""
    cfg = load_config()
    max_rules = int(cfg.get("expertise_max_rules", 120))
    max_bytes = int(cfg.get("expertise_max_bytes", 65536))
    rows: list[dict] = []
    for path in sorted(EXPERTISE_DIR.rglob("*.md")):
        if path.name == "index.md" or _is_archive(path):
            continue
        text = read_text(path)
        rules = parse_rules(text)
        total = len(rules["practices"]) + len(rules["anti"])
        size = len(text.encode("utf-8"))
        rows.append(
            {
                "file": path.relative_to(EXPERTISE_DIR).as_posix(),
                "rules": total,
                "bytes": size,
                "rules_pct": round(total * 100 / max_rules) if max_rules else 0,
                "bytes_pct": round(size * 100 / max_bytes) if max_bytes else 0,
            }
        )
    rows.sort(key=lambda row: max(row["rules_pct"], row["bytes_pct"]), reverse=True)
    return rows


# ------------------------------------------------------------- context slice
def slice_context(
    *,
    task_id: str,
    attempt: int,
    title: str,
    task_text: str = "",
    domain: str,
    stack: str = "",
    tags: list[str] | None = None,
    extra_domains: list[str] | None = None,
    max_lines: int | None = None,
) -> tuple[Path, str]:
    cfg = load_config()
    extra = [item for item in (extra_domains or []) if item]
    if (EXPERTISE_DIR / "project.md").exists() and "project" not in extra:
        extra.append("project")
    rows = match(
        " ".join([title or "", task_text or ""]),
        domain=domain,
        stack=stack,
        tags=tags,
        extra_domains=extra,
    )
    probe = tokens(" ".join([title or "", task_text or ""]))
    limit = int(max_lines or cfg.get("context_lines_max", 80))

    lines: list[str] = [
        f"# Контекст воркера — попытка {attempt}",
        "",
        f"Задача: {title}",
        f"Домен / стек: {domain} / {stack or '—'}",
        "",
    ]

    # Артефакты проектирования идут первыми: реализатор должен увидеть решение
    # дизайнера и проверку, даже если бюджет контекста небольшой.
    artifacts = (
        ("architecture.md", "Архитектура", 45),
        ("design.md", "Дизайн", 45),
        ("design-review.md", "Проверка дизайна", 25),
        ("threat-model.md", "Модель угроз", 35),
        ("security-review.md", "Проверка безопасности", 25),
    )
    present: list[tuple[str, list[str], int]] = []
    for name, title, cap in artifacts:
        path = RUNS_DIR / task_id / "reports" / name
        if not path.exists():
            continue
        body_lines = read_text(path).strip().splitlines()
        if body_lines:
            present.append((title, body_lines, cap))
    if present:
        budget = max(20, int(limit * 0.6))
        per_artifact = max(10, budget // len(present))
        for title, body_lines, cap in present:
            lines.append(f"## Артефакт: {title}")
            lines.extend(body_lines[: min(cap, per_artifact)])
            lines.append("")

    for row in rows:
        path = EXPERTISE_DIR / row["file"]
        rules = parse_rules(read_text(path))
        selected: list[str] = []
        matched = [
            item
            for group in ("practices", "anti")
            for item in rules[group]
            if tokens(item) & probe
        ]
        selected = list(matched)
        if len(selected) < 2:
            for group in ("practices", "anti"):
                for item in rules[group]:
                    if item not in selected:
                        selected.append(item)
                    if len(selected) >= 2:
                        break
        if not selected:
            continue
        lines.append(f"## Источник: {row['file']} (релевантность {row.get('score', 0)})")
        lines.extend(f"- {item}" for item in selected[:30])
        lines.append("")

    if len(lines) > limit:
        lines = lines[:limit]
        lines.append("… контекст обрезан по лимиту строк")
    body = "\n".join(lines).rstrip() + "\n"
    target = RUNS_DIR / task_id / "context" / f"attempt-{attempt}.md"
    write_text(target, body)
    return target, body


# ----------------------------------------------------------------- merging
def merge_file(
    rel_path: str,
    patch_text: str,
    task_id: str,
    *,
    dry_run: bool = False,
) -> dict:
    """Слить уроки в файл экспертизы с дедупликацией и провенансом."""
    cfg = load_config()
    path = resolve_file(rel_path)
    original = read_text(path)
    created = not path.exists() or not original.strip()
    patch = parse_rules(patch_text)
    if not patch["practices"] and not patch["anti"]:
        raise SemaError(
            "В патче нет правил. Ожидаются строки «* ...» под разделами "
            "«## 👍 Практики» и/или «## 👎 Анти-паттерны»."
        )

    lines = original.splitlines() if original.strip() else []
    if not lines:
        lines = [f"# Экспертиза: {Path(rel_path).stem}", ""]
    for header in (PRACTICES, ANTI):
        if _section_start(lines, header) is None:
            lines.extend(["", header, ""])

    stats = {"added": 0, "updated": 0}
    for section_key, header in (("practices", PRACTICES), ("anti", ANTI)):
        to_add: list[str] = []
        for item in patch[section_key]:
            body, _ = split_provenance(item)
            if len(body) < 8:
                continue
            key = item_key(body)
            index = _find_item(lines, header, key)
            if index is not None:
                weight = max(extract_weight(item), extract_weight(lines[index])) + 1
                lines[index] = f"* {body} `← {task_id}, {today()}, вес {weight}`"
                stats["updated"] += 1
            else:
                weight = max(extract_weight(item), 1)
                to_add.append(f"* {body} `← {task_id}, {today()}, вес {weight}`")
        if to_add:
            insert_at = _section_end(lines, header)
            lines[insert_at:insert_at] = to_add
            stats["added"] += len(to_add)

    text = "\n".join(lines).rstrip() + "\n"
    # Лимит не должен ломать слияние: сначала вытесняем наименее ценные правила
    # в архив, а уже потом проверяем структуру.
    text, archived = fit_limits(text, cfg)
    errors = validate_text(text, cfg)
    if errors:
        raise SemaError("Слияние отклонено: " + "; ".join(errors))

    if not dry_run:
        write_text(path, text)
        if archived:
            append_archive(rel_path, archived)
        if created:
            ensure_index_row(rel_path)

    return {
        "path": str(path),
        "rel_path": rel_path,
        "added": stats["added"],
        "updated": stats["updated"],
        "archived": len(archived),
        "archive": archive_rel_path(rel_path) if archived else "",
        "bytes": len(text.encode("utf-8")),
        "text": text,
    }


def validate_all() -> list[str]:
    cfg = load_config()
    problems: list[str] = []
    for path in sorted(EXPERTISE_DIR.rglob("*.md")):
        if path.name == "index.md" or _is_archive(path):
            continue
        errors = validate_text(read_text(path), cfg)
        if errors:
            problems.append(f"{path.relative_to(EXPERTISE_DIR)}: {'; '.join(errors)}")
    return problems
