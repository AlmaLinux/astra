from dataclasses import dataclass

from core.models import Ballot


class ElectionError(Exception):
    pass


class ElectionNotOpenError(ElectionError):
    pass


class InvalidCredentialError(ElectionError):
    pass


class InvalidBallotError(ElectionError):
    pass


class ElectionNotClosedError(ElectionError):
    pass


@dataclass(frozen=True)
class BallotReceipt:
    ballot: Ballot
    nonce: str
