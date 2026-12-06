"""Model paraphrases of prompts. Template prompts repeat their wording, and a
harness could learn the wording instead of the task; a paraphrase file, made
once and frozen, takes that away without putting a model in the run."""
import hashlib
import json
import re
from dataclasses import replace
from pathlib import Path

from .tasks import seed_key

SYSTEM = ("You reword one request a person typed to an assistant at work. Keep its meaning exactly: every condition, "
          "every instruction about the form of the answer, every name, quoted title, number and date, unchanged. "
          "Change the wording and sentence order so it does not read like a template. Name no software product, "
          "API or tool. Reply with the reworded request only.")
NUMBER_WORDS = {"one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve",
                "half", "twice", "first", "second", "third", "last", "next", "not", "no", "only", "every", "all"}


def key(prompt: str) -> str:
    return hashlib.sha256(prompt.encode()).hexdigest()[:16]


def split(prompt: str) -> tuple[str, str]:
    """The persona sentence stays as written; only the request is reworded."""
    head, sep, rest = prompt.partition(" team. ")
    return (head + sep, rest) if sep else ("", prompt)


def anchors(text: str) -> set[str]:
    """What a rewording must carry over: quoted titles, numbers, names
    (capitalized or hyphenated words) and the small words that carry a
    condition."""
    out = set(re.findall(r'"[^"]*"', text))
    bare = re.sub(r'"[^"]*"', " ", text)
    out |= set(re.findall(r"\d+(?:[.,:]\d+)*%?", bare))
    out |= set(re.findall(r"\b[\w]+(?:-[\w]+)+\b", bare))
    for sentence in re.split(r"(?<=[.?!])\s+", bare):
        tokens = re.findall(r"[A-Za-z][\w']*", sentence)
        out |= {t for t in tokens[1:] if t[0].isupper()}
        out |= {t.lower() for t in tokens if t.lower() in NUMBER_WORDS}
    return out


def accept(original: str, candidate: str, banned: set[str]) -> bool:
    if not candidate or candidate == original or len(candidate) > 3 * len(original) + 80 or "\n" in candidate:
        return False
    low = candidate.lower()
    for a in anchors(original):
        if not (a in candidate or (a in NUMBER_WORDS and re.search(rf"\b{a}\b", low))):
            return False
    words = set(re.findall(r"[\w-]+", re.sub(r'"[^"]*"', "", candidate)))
    return not (words & banned)


def banned_words(packages: dict) -> set[str]:
    return {n for p in packages.values() for n in p.tools} | set(packages)


def make(provider, tasks: list, packages: dict, seed: str, path: Path, quiet: bool = False) -> dict:
    """Rewords every distinct prompt once, keeping what an earlier call to
    the same file already settled, so an interrupted run resumes."""
    doc = {"format": 1, "seed_key": seed_key(seed), "model": provider.model, "prompts": {}, "rejected": []}
    if path.exists():
        doc = json.loads(path.read_text())
        if doc["seed_key"] != seed_key(seed):
            raise SystemExit(f"{path} was made for another seed")
    banned = banned_words(packages)
    for prompt in dict.fromkeys(t.prompt for t in tasks):
        k = key(prompt)
        if k in doc["prompts"] or k in doc["rejected"]:
            continue
        head, request = split(prompt)
        text = " ".join(provider.conversation(SYSTEM, request, []).next().text.split())
        if accept(request, text, banned):
            doc["prompts"][k] = head + text
        else:
            doc["rejected"].append(k)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(doc, indent=1) + "\n")
        if not quiet:
            print(f"{'kept    ' if k in doc['prompts'] else 'rejected'} {text[:90]}", flush=True)
    return doc


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12]


def apply(tasks: list, path: Path, seed: str) -> list:
    doc = json.loads(path.read_text())
    if doc["seed_key"] != seed_key(seed):
        raise SystemExit(f"{path} was made for another seed; its prompts would not match")
    return [replace(t, prompt=doc["prompts"].get(key(t.prompt), t.prompt)) for t in tasks]
