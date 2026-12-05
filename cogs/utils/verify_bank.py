"""Load the private question bank for new-member verification.

The bank never goes into Git or the Docker image: keep it in data/verify/ (ignored
by Git), upload it to the bot's data volume at VERIFY_QUESTIONS_PATH, and run
`verify reload`. verify-questions.example.json shows the format.
"""

import json
import random
import unicodedata
from dataclasses import dataclass
from pathlib import Path

SECTIONS = ("english", "rules", "typed")
# Sections a bank may leave out; the test then skips that part.
OPTIONAL = {"typed"}
LETTERS = "ABCDE"
MAX_QUESTION_LENGTH = 2000
MAX_CHOICE_LENGTH = 200
MAX_TYPED_LENGTH = 100
MAX_ACCEPTED = 20


def normalize(text: str) -> str:
    """How typed answers are compared: capitals, spaces and punctuation don't count."""
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


class BankError(Exception):
    """The bank is missing or invalid; the message is for moderators."""


@dataclass(frozen=True)
class Question:
    id: str
    section: str
    text: str
    choices: tuple[str, ...]  # empty for a typed question
    answer: str  # the right choice, or a typed question's main accepted answer
    source: str = ""  # credit shown under the question, e.g. for CC BY-SA text
    accepted: frozenset[str] = frozenset()  # a typed question's answers, normalized

    @property
    def typed(self) -> bool:
        return not self.choices


@dataclass(frozen=True)
class Drawn:
    """A question as one member sees it, with its choices shuffled."""

    question: Question
    choices: tuple[str, ...]

    def is_correct(self, response: int | str) -> bool:
        """A choice's index, or a typed answer."""
        if isinstance(response, str):
            return normalize(response) in self.question.accepted
        return self.choices[response] == self.question.answer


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
    source = raw.get("source", "")
    if not isinstance(source, str) or len(source) > 200:
        raise BankError(f"{where}: source must be text of at most 200 characters")
    if section == "typed":
        return _typed(raw, where, qid, text, source)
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
    return Question(qid, section, text.strip(), choices, answer, source.strip())


def _typed(raw, where, qid, text, source) -> Question:
    """A typed question: "answer" (one text) or "answers" (every accepted text)."""
    answers = raw.get("answers", [raw["answer"]] if "answer" in raw else None)
    if (
        not isinstance(answers, list)
        or not 1 <= len(answers) <= MAX_ACCEPTED
        or any(not isinstance(a, str) or len(a) > MAX_TYPED_LENGTH for a in answers)
    ):
        raise BankError(
            f"{where}: a typed question needs \"answer\" or \"answers\" (1 to {MAX_ACCEPTED} texts "
            f"of at most {MAX_TYPED_LENGTH} characters)"
        )
    accepted = frozenset(normalize(a) for a in answers)
    if "" in accepted:
        raise BankError(f"{where}: every answer needs a letter or digit (punctuation and spaces don't count)")
    if "choices" in raw:
        raise BankError(f"{where}: typed questions have no choices")
    return Question(qid, "typed", text.strip(), (), answers[0].strip(), source.strip(), accepted)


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
        if section in OPTIONAL and not items:
            bank[section] = ()
            continue
        if not isinstance(items, list) or not items:
            raise BankError(f"{section!r} must be a nonempty list of questions")
        bank[section] = tuple(
            _question(section, position, item, seen) for position, item in enumerate(items)
        )
    return bank


def draw(questions, count: int, rng: random.Random) -> list[Drawn]:
    """Pick `count` questions in random order; 0, or more than there are, takes all."""
    if not questions:
        return []
    if not 0 < count < len(questions):
        count = len(questions)
    return [
        Drawn(question, tuple(rng.sample(question.choices, len(question.choices))))
        for question in rng.sample(list(questions), count)
    ]
