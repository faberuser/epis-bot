"""Surveys as staff write them (a JSON file), and their results.

Limits follow Discord's forms: five parts per page, 45 characters for a label,
100 for its description and for an option, 25 options in a list.
"""

import csv
import io
import json

TYPES = ("choice", "multiple", "scale", "text")
LABEL, DESCRIPTION, PAGE = 45, 100, 5
MAX_QUESTIONS = 50


class SurveyError(ValueError):
    """The survey file can't be used; the message says why."""


def _text(value, name, limit, *, required=True) -> str:
    if value is None and not required:
        return ""
    if not isinstance(value, str) or (required and not value.strip()):
        raise SurveyError(f"{name} must be text.")
    if len(value.strip()) > limit:
        raise SurveyError(f"{name} is longer than {limit} characters.")
    return value.strip()


def _whole(value, name, low, high) -> int:
    if type(value) is not int or not low <= value <= high:
        raise SurveyError(f"{name} must be a whole number from {low} to {high}.")
    return value


def _known(value, name, keys):
    if not isinstance(value, dict):
        raise SurveyError(f"{name} must be an object in {{ }}.")
    unknown = ", ".join(sorted(set(value) - set(keys)))
    if unknown:
        raise SurveyError(f"{name} has unknown fields: {unknown}.")


def _question(raw, name) -> dict:
    _known(raw, name, ("text", "type", "required", "options", "from", "to", "low", "high", "long"))
    kind = raw.get("type")
    if kind not in TYPES:
        raise SurveyError(f'{name}: "type" must be one of {", ".join(TYPES)}.')
    allowed = {"choice": {"options"}, "multiple": {"options"}, "text": {"long"}, "scale": {"from", "to", "low", "high"}}
    _known(raw, f"{name} ({kind})", {"text", "type", "required"} | allowed[kind])
    required = raw.get("required", True)
    if type(required) is not bool or type(raw.get("long", False)) is not bool:
        raise SurveyError(f'{name}: "required" and "long" must be true or false.')
    question = {"text": _text(raw.get("text"), f"{name}: \"text\"", 1000), "type": kind, "required": required}
    if kind == "text":
        question["long"] = raw.get("long", False)
    elif kind == "scale":
        low = _whole(raw.get("from", 1), f'{name}: "from"', 0, 100)
        high = _whole(raw.get("to", 5), f'{name}: "to"', low + 1, low + 24)
        names = {low: _text(raw.get("low"), f'{name}: "low"', 80, required=False),
                 high: _text(raw.get("high"), f'{name}: "high"', 80, required=False)}
        question["options"] = [f"{n} ({names[n]})" if names.get(n) else str(n) for n in range(low, high + 1)]
        question["from"] = low
    else:
        options = raw.get("options")
        if not isinstance(options, list) or not 2 <= len(options) <= 25:
            raise SurveyError(f'{name}: "options" must be a list of 2 to 25 texts.')
        question["options"] = [_text(option, f"{name}: each option", 100) for option in options]
        if len(set(question["options"])) != len(options):
            raise SurveyError(f"{name}: the options must be different.")
    return question


def _reward(raw, title) -> dict | None:
    if raw is None:
        return None
    _known(raw, '"reward"', ("gem", "items", "label", "days", "title", "content"))
    gem = _whole(raw.get("gem", 0), '"reward": "gem"', 0, 1_000_000)
    items = raw.get("items", [])
    if not isinstance(items, list) or any(not isinstance(i, str) or not i.strip() or "," in i for i in items):
        raise SurveyError('"reward": "items" must be a list like ["ITEM_CODE:5"].')
    if not gem and not items:
        raise SurveyError('"reward" needs "gem", "items" or both.')
    if items and not raw.get("label"):
        raise SurveyError('"reward" with "items" needs a "label": what members are told they get.')
    return {
        "gem": gem,
        "items": [item.strip() for item in items],
        "label": _text(raw.get("label"), '"reward": "label"', 200, required=False) or f"{gem:,} rubies",
        "days": _whole(raw.get("days", 30), '"reward": "days"', 1, 365),
        "title": _text(raw.get("title"), '"reward": "title"', 100, required=False) or title[:100],
        "content": _text(raw.get("content"), '"reward": "content"', 1000, required=False)
        or "Thank you for answering our survey!",
    }


def parse_survey(data: bytes) -> dict:
    """The checked survey of an uploaded file; raises SurveyError."""
    try:
        raw = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise SurveyError(f"The file is not valid JSON: {error}") from None
    _known(raw, "The survey", ("title", "description", "reward", "questions"))
    title = _text(raw.get("title"), '"title"', 200)
    questions = raw.get("questions")
    if not isinstance(questions, list) or not 1 <= len(questions) <= MAX_QUESTIONS:
        raise SurveyError(f'"questions" must be a list of 1 to {MAX_QUESTIONS} questions.')
    return {
        "title": title,
        "description": _text(raw.get("description"), '"description"', 3000, required=False),
        "reward": _reward(raw.get("reward"), title),
        "questions": [_question(q, f"Question {n}") for n, q in enumerate(questions, 1)],
    }


def pages(survey: dict) -> list[list[int]]:
    """Question numbers (from 0) per form. One too long for a description takes two of its five parts."""
    result, used = [[]], 0
    for index, question in enumerate(survey["questions"]):
        size = 2 if len(question["text"]) > DESCRIPTION else 1
        if used + size > PAGE:
            result.append([])
            used = 0
        result[-1].append(index)
        used += size
    return result


def summary(survey: dict, answers: list[dict]) -> str:
    """How often each option was picked. Written answers are only counted; the CSV has them."""
    lines = []
    for index, question in enumerate(survey["questions"]):
        given = [a[str(index)] for a in answers if a.get(str(index))]
        lines.append(f"**{index + 1}. {question['text'][:150]}**")
        if question["type"] == "text":
            lines.append(f"{len(given)} written answers")
            continue
        picks = [pick for answer in given for pick in answer]
        if question["type"] == "scale" and picks:
            average = sum(question["from"] + question["options"].index(p) for p in picks) / len(picks)
            lines.append(f"Average {average:.2f}")
        for option in question["options"]:
            count = picks.count(option)
            share = count * 100 / len(given) if given else 0
            lines.append(f"`{share:3.0f}%` {option} ({count})")
    return "\n".join(lines)


def _cell(value: str) -> str:
    # A spreadsheet would run a member's answer starting with one of these as a formula.
    return "'" + value if value.startswith(("=", "+", "-", "@", "\t", "\r")) else value


def to_csv(survey: dict, responses: list[dict]) -> bytes:
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(["Finished (UTC)", "Discord ID", "Discord name", *(_cell(q["text"]) for q in survey["questions"])])
    for response in responses:
        row = [response["finished"], f"'{response['user_id']}", _cell(response["user_name"])]
        for index in range(len(survey["questions"])):
            answer = response["answers"].get(str(index)) or ""
            row.append(_cell("; ".join(answer) if isinstance(answer, list) else answer))
        writer.writerow(row)
    # The mark makes Excel read it as UTF-8.
    return out.getvalue().encode("utf-8-sig")
