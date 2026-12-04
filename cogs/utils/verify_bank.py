"""Load the private question bank for new-member verification.

The bank never goes into Git or the Docker image: keep it in data/verify/ (ignored
by Git), upload it to the bot's data volume at VERIFY_QUESTIONS_PATH, and run
`verify reload`. verify-questions.example.json shows the format.
"""

import json
import random
from dataclasses import dataclass
from pathlib import Path

SECTIONS = ("english", "rules")
LETTERS = "ABCDE"
MAX_QUESTION_LENGTH = 2000
MAX_CHOICE_LENGTH = 200


class BankError(Exception):
    """The bank is missing or invalid; the message is for moderators."""


@dataclass(frozen=True)
class Question:
    id: str
    section: str
    text: str
    choices: tuple[str, ...]
    answer: str
    source: str = ""  # credit shown under the question, e.g. for CC BY-SA text


@dataclass(frozen=True)
class Drawn:
    """A question as one member sees it, with its choices shuffled."""

    question: Question
    choices: tuple[str, ...]

    def is_correct(self, index: int) -> bool:
        return self.choices[index] == self.question.answer


def _question(section, position, raw, seen) -> Question:
    if not isinstance(raw, dict):
        raise BankError(f"{section} question #{position + 1} must be an object")
    qid = raw.get("id")
    if not isinstance(qid, str) or not qid.strip():
        raise BankError(f"{section} question #{position + 1} needs a text id")
    qid = qid.strip()
    if qid in seen:
        raise BankError(f"Two questions share the id {qid!r}")
    seen.add(qid)
    where = f"{section} question {qid!r}"

    text = raw.get("question")
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_QUESTION_LENGTH:
        raise BankError(f"{where}: question must be text of 1 to {MAX_QUESTION_LENGTH} characters")
    choices = raw.get("choices")
    if (
        not isinstance(choices, list)
        or not 2 <= len(choices) <= len(LETTERS)
        or any(
            not isinstance(choice, str)
            or not choice.strip()
            or len(choice) > MAX_CHOICE_LENGTH
            for choice in choices
        )
    ):
        raise BankError(
            f"{where}: choices must be a list of 2 to {len(LETTERS)} texts "
            f"of at most {MAX_CHOICE_LENGTH} characters"
        )
    choices = tuple(choice.strip() for choice in choices)
    if len({choice.casefold() for choice in choices}) != len(choices):
        raise BankError(f"{where}: two choices are the same")
    # Choices differ by more than case, so the answer may be written in any case.
    answer = raw.get("answer")
    wanted = answer.strip().casefold() if isinstance(answer, str) else None
    answer = next((choice for choice in choices if choice.casefold() == wanted), None)
    if answer is None:
        raise BankError(f"{where}: answer must match one of its choices (capitals don't matter)")
    source = raw.get("source", "")
    if not isinstance(source, str) or len(source) > 200:
        raise BankError(f"{where}: source must be text of at most 200 characters")
    return Question(qid, section, text.strip(), choices, answer, source.strip())


def load_bank(path) -> dict[str, tuple[Question, ...]]:
    path = Path(path)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise BankError(f"No question bank at {path}") from None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise BankError(f"Could not read {path}: {error}") from None
    if not isinstance(raw, dict):
        raise BankError("The question bank must be a JSON object with english and rules lists")
    seen = set()
    bank = {}
    for section in SECTIONS:
        items = raw.get(section)
        if not isinstance(items, list) or not items:
            raise BankError(f"{section!r} must be a nonempty list of questions")
        bank[section] = tuple(
            _question(section, position, item, seen) for position, item in enumerate(items)
        )
    return bank


def draw(questions, count: int, rng: random.Random) -> list[Drawn]:
    """Pick `count` questions in random order; 0, or more than there are, takes all."""
    if not 0 < count < len(questions):
        count = len(questions)
    return [
        Drawn(question, tuple(rng.sample(question.choices, len(question.choices))))
        for question in rng.sample(list(questions), count)
    ]
