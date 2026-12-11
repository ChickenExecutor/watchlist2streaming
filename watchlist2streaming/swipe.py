"""The swipe deck behind the "Swipe" tab: yes/no through films, one at a time.

Nothing here is saved: a deck lives for one browser session.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field


@dataclass
class SwipeDeck:
    keys: list[str]  # film keys in the order they are shown
    answers: list[bool] = field(default_factory=list)  # one per film swiped so far

    @classmethod
    def new(cls, keys: list[str], shuffle: bool = True, seed: int | None = None) -> "SwipeDeck":
        keys = list(dict.fromkeys(keys))  # no duplicates, order kept
        if shuffle:
            random.Random(seed).shuffle(keys)
        return cls(keys)

    @property
    def position(self) -> int:
        return len(self.answers)

    @property
    def current(self) -> str | None:
        return self.keys[self.position] if self.position < len(self.keys) else None

    @property
    def finished(self) -> bool:
        return self.position >= len(self.keys)

    @property
    def yes(self) -> list[str]:
        return [k for k, a in zip(self.keys, self.answers) if a]

    def answer(self, yes: bool) -> None:
        if not self.finished:
            self.answers.append(yes)

    def undo(self) -> None:
        if self.answers:
            self.answers.pop()
