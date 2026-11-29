"""Who is acting. Humans, bots and twins are different kinds of actor; human-only steps accept humans only (SAFETY.md rules 1 and 10)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Kind = Literal["human", "bot", "twin"]


class HumanOnly(PermissionError):
    """A step that only a person may take was attempted by a bot or a twin."""


@dataclass(frozen=True)
class Actor:
    kind: Kind
    id: str  # the chat user id or GitHub login; for a twin, the developer it speaks for

    @property
    def label(self) -> str:
        """Every twin message is labelled as the twin, never as the person."""
        return {"human": self.id, "bot": f"{self.id} (bot)", "twin": f"twin of {self.id}"}[self.kind]


def human(login: str) -> Actor:
    return Actor("human", login)


def from_login(login: str) -> Actor:
    """A GitHub login: anything ending in [bot] is a bot, so it can never count as a human approver."""
    return Actor("bot" if login.lower().endswith("[bot]") else "human", login)


def require_human(actor: Actor, action: str) -> Actor:
    if actor.kind != "human":
        raise HumanOnly(f"{action} is a human-only step; {actor.label} cannot do it")
    return actor


FACTORY = Actor("bot", "factory")
