"""Load the private question bank for new-member verification.

The bank never goes into Git or the Docker image: keep it in data/verify/ (ignored
by Git), upload it to the bot's data volume at VERIFY_QUESTIONS_PATH, and run
`verify reload`. verify-questions.example.json shows the format.
"""

import json
import random
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

# The parts of a test, in the order they're asked.
SECTIONS = ("english", "typed", "rules")
# Sections a bank may leave out; the test then skips that part.
OPTIONAL = {"typed"}
LETTERS = "ABCDE"
MAX_QUESTION_LENGTH = 2000
MAX_CHOICE_LENGTH = 200
MAX_TYPED_LENGTH = 150
MAX_ACCEPTED = 20
MAX_KEYWORDS = 20  # groups, and words in each group

Phrase = tuple[str, ...]


def normalize(text: str) -> str:
    """How exact typed answers are compared: capitals, spaces and punctuation don't count."""
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


def words(text: str) -> Phrase:
    """A text's words, without capitals or punctuation: "Ben's mom!" -> ("ben", "s", "mom")."""
    return tuple(re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", text).casefold()))


def _same_word(typed: str, key: str) -> bool:
    # A plural or third-person "s" still counts: "apples" for "apple", "drives" for "drive".
    return typed in (key, key + "s", key + "es")


def contains(answer: Phrase, phrase: Phrase) -> bool:
    """Whether the phrase's words appear in a row in the answer."""
    n = len(phrase)
    return any(
        all(_same_word(answer[i + k], phrase[k]) for k in range(n)) for i in range(len(answer) - n + 1)
    )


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
    accepted: frozenset[str] = frozenset()  # a typed question's exact answers, normalized
    # A typed answer is also right when it has a word from every keyword group
    # and none of the reject words.
    keywords: tuple[tuple[Phrase, ...], ...] = ()
    reject: tuple[Phrase, ...] = ()
    group: str = ""  # questions on the same passage: a test asks at most one

    def accepts(self, typed: str) -> bool:
        if normalize(typed) in self.accepted:
            return True
        if not self.keywords:
            return False
        answer = words(typed)
        return all(any(contains(answer, alt) for alt in group) for group in self.keywords) and not any(
            contains(answer, bad) for bad in self.reject
        )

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
            return self.question.accepts(response)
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


def _texts(value, where, name, most) -> list[str]:
    if (
        not isinstance(value, list)
        or len(value) > most
        or any(not isinstance(v, str) or not words(v) or len(v) > MAX_TYPED_LENGTH for v in value)
    ):
        raise BankError(
            f"{where}: {name} must be a list of at most {most} texts, each with a letter or digit "
            f"and at most {MAX_TYPED_LENGTH} characters"
        )
    return value


def _typed(raw, where, qid, text, source) -> Question:
    """A typed question. Right answers are "answer"/"answers" (exact, ignoring
    capitals, spaces and punctuation) and, with "keywords", any answer holding
    a word from each group and none of the "reject" words."""
    if "choices" in raw:
        raise BankError(f"{where}: typed questions have no choices")
    answers = _texts(raw.get("answers", [raw["answer"]] if "answer" in raw else []), where, "answers", MAX_ACCEPTED)
    groups = raw.get("keywords", [])
    if not isinstance(groups, list) or len(groups) > MAX_KEYWORDS:
        raise BankError(f"{where}: keywords must be a list of at most {MAX_KEYWORDS} groups of words")
    keywords = tuple(
        tuple(words(w) for w in _texts(group, where, "each keyword group", MAX_KEYWORDS)) for group in groups
    )
    if any(not group for group in keywords):
        raise BankError(f"{where}: a keyword group is empty")
    reject = tuple(words(w) for w in _texts(raw.get("reject", []), where, "reject", MAX_KEYWORDS))
    if not answers and not keywords:
        raise BankError(f"{where}: a typed question needs \"answer\", \"answers\" or \"keywords\"")
    group = raw.get("group", "")
    if not isinstance(group, str):
        raise BankError(f"{where}: group must be text")
    main = answers[0].strip() if answers else " / ".join(" ".join(g[0]) for g in keywords)
    return Question(
        qid, "typed", text.strip(), (), main, source.strip(),
        frozenset(normalize(a) for a in answers), keywords, reject, group.strip(),
    )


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
    """Pick `count` questions in random order; 0, or more than there are, takes all.
    At most one question of each group (the same passage) is picked."""
    if not questions:
        return []
    if not 0 < count < len(questions):
        count = len(questions)
    picked, groups = [], set()
    for question in rng.sample(list(questions), len(questions)):
        if question.group and question.group in groups:
            continue
        groups.add(question.group or question.id)
        picked.append(question)
        if len(picked) == count:
            break
    return [Drawn(q, tuple(rng.sample(q.choices, len(q.choices)))) for q in picked]
