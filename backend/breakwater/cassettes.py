import hashlib
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from .models import ChatRequest

CASSETTE_ID_PATTERN = r"^[0-9a-f]{64}$"


def canonical_json(payload: object) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()


def request_digest(seed: int, request: ChatRequest) -> str:
    return hashlib.sha256(canonical_json({"seed": seed, "chat": request.model_dump()})).hexdigest()


class Cassette(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: Literal[1] = 1
    request_sha256: str
    origin: Literal["provider", "stub"]
    provider: str
    model: str
    invoice_id: str

    @property
    def id(self) -> str:
        return hashlib.sha256(canonical_json(self.model_dump())).hexdigest()


class InvalidCassette(Exception):
    pass


class CassetteStore:
    def __init__(self, recordings: Path, bundled: Path) -> None:
        self.recordings = recordings
        self.bundled = bundled

    def load(self, cassette_id: str) -> Cassette | None:
        if re.fullmatch(CASSETTE_ID_PATTERN, cassette_id) is None:
            raise InvalidCassette

        for directory in (self.bundled, self.recordings):
            try:
                raw = (directory / f"{cassette_id}.json").read_bytes()
            except FileNotFoundError:
                continue
            try:
                cassette = Cassette.model_validate_json(raw)
            except ValidationError as exc:
                raise InvalidCassette from exc
            if cassette.id != cassette_id:
                raise InvalidCassette
            return cassette

        return None

    def save(self, cassette: Cassette) -> str:
        cassette_id = cassette.id
        self.recordings.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=self.recordings) as temporary:
            path = Path(temporary) / f"{cassette_id}.json"
            path.write_text(cassette.model_dump_json(indent=2) + "\n", encoding="utf-8")
            path.replace(self.recordings / f"{cassette_id}.json")
        return cassette_id
