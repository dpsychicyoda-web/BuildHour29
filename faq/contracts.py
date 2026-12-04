"""JSON handoffs between indexing stages. Source IDs also identify scheme scope."""

from typing import Annotated

from pydantic import (
    AwareDatetime, BaseModel, ConfigDict, Field, HttpUrl, PositiveInt, model_validator,
)

from .registry import SOURCES, Scope

BuildId = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")]
Text = Annotated[str, Field(min_length=1)]
BY_ID = {source.source_id: source for source in SOURCES}


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Section(Record):
    section_id: Text
    heading: str
    text: Text


class SourceReference(Record):
    source_id: str
    canonical_url: HttpUrl
    scope: Scope

    @model_validator(mode="after")
    def matches_registry(self):
        source = BY_ID.get(self.source_id)
        if not source or (str(self.canonical_url), self.scope) != (source.url, source.scope):
            raise ValueError("Source ID, canonical URL, and scope must match the registry")
        return self


class Page(SourceReference):
    loaded_at: AwareDatetime
    content_hash: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    sections: Annotated[list[Section], Field(min_length=1)]
    factsheet_url: HttpUrl | None = None


class Chunk(SourceReference):
    build_id: BuildId
    chunk_id: Text
    section_id: Text
    heading: str
    subject: Text  # Attribute or procedure, such as minimum_sip or capital_gains_statement.
    passage: Text
    source_order: Annotated[int, Field(ge=0)]
    table_header: str = ""
    table_context: str = ""
    group_id: str = ""
    part_index: Annotated[int, Field(ge=0)] = 0
    part_count: PositiveInt = 1

    def embedding_text(self) -> str:
        fields = (BY_ID[self.source_id].name, self.heading, self.table_context,
                  self.table_header, self.passage)
        return "\n".join(field for field in fields if field)


class Build(Record):
    build_id: BuildId
    manifest: Text
    collection: Text
    encoder: Text = "all-MiniLM-L6-v2"
    chunks_per_page: dict[str, PositiveInt]

    @model_validator(mode="after")
    def covers_registry(self):
        if self.chunks_per_page.keys() != BY_ID.keys():
            raise ValueError("A completed build must account for every registered page")
        return self
