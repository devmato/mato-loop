"""Git overview contracts shared by workspace views and run summaries."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from mato_loop_backend.execution.client import ExecutionResult
from mato_loop_backend.execution.paths import absolute_path

GitReviewRevision = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
GitCommitId = Annotated[str, Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")]


class GitChangedFile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    path: str = Field(min_length=1, max_length=4096)
    status: Literal["added", "modified", "deleted"]
    additions: int | None = Field(ge=0)
    deletions: int | None = Field(ge=0)

    @field_validator("path")
    @classmethod
    def relative_path(cls, value: str) -> str:
        parts = value.split("/")
        if (
            "\\" in value or any(part in {"", ".", "..", ".git"} for part in parts)
            or any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in value)
            or (len(value) > 1 and value[1] == ":")
        ):
            raise ValueError("Git paths must be normalized relative paths")
        return value


class GitChangesResponse(ExecutionResult):
    model_config = ConfigDict(extra="forbid", strict=True)

    repository: str | None = Field(max_length=4096)
    files: list[GitChangedFile] = Field(max_length=500)
    truncated: bool

    @field_validator("repository")
    @classmethod
    def absolute_repository(cls, value: str | None) -> str | None:
        return absolute_path(value) if value is not None else None


class GitReviewFile(GitChangedFile):
    revision: GitReviewRevision | None = None

    def changed_from(self, previous: "GitReviewFile | None") -> bool:
        if previous is None or self.status != previous.status:
            return True
        # A different set of large files may have consumed the digest budget.
        if self.revision is not None and previous.revision is not None:
            return self.revision != previous.revision
        return (self.additions, self.deletions) != (previous.additions, previous.deletions)


class GitReviewResponse(GitChangesResponse):
    files: list[GitReviewFile] = Field(max_length=500)
    baseCommit: GitCommitId | None

    def changes_to(self, end: "GitReviewResponse") -> dict | None:
        if self.repository != end.repository or self.baseCommit != end.baseCommit:
            return None
        # Compare revisions even when the line counts did not change. Only paths
        # and status belong in chat history; the Git view supplies live counts.
        before = {item.path: item for item in self.files}
        return {
            "repository": end.repository,
            "files": [{"path": item.path, "status": item.status}
                      for item in end.files if item.changed_from(before.get(item.path))],
        }
