"""`GhBoardSchema`: the GitHub Project's schema over `gh` (GH-1166), the adapter of the
`BoardSchema` port. What `board migrate` reads (`fields`) and changes (`apply`); `GhBoard`,
which the poller holds, can change nothing here.

`fields` is one fresh identity query per call, never cached. `apply` first reads, with one
introspection, what GitHub's input types accept (`ProjectV2SingleSelectFieldOptionInput`
and `UpdateProjectV2FieldInput`) and shapes the mutation to it: a replacement that would send
options without their ids, or that GitHub has no `singleSelectOptions` input for, is refused
with `BoardSchemaRejected` before anything is written. Every value travels as a typed
GraphQL variable in a JSON body (`gh api graphql --input`, ADR-0073). The mutation is a
write and takes the write turn; the identity and the introspection are reads.

A response body carrying `errors` is `BoardSchemaRejected` whatever `gh`'s exit code was.
Transport failures (no `gh`, a timeout, a refusal, a rate limit) are what `run_gh` raises with
no retry policy (ADR-0050), never `BoardSchemaRejected`.

After any exception from `apply` other than `BoardSchemaRejected` the outcome is unknown, so
the caller re-reads `fields()`, recomputes `schema_steps` and never resends the same step.
The adapter neither reads nor invalidates `GhBoard`'s cached identity, so `board migrate`
runs with the pollers stopped or each poller restarts after it. The module reads no clock.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Mapping, Sequence
from functools import partial
from pathlib import Path
from typing import Any

from ...application.ports import BoardSchemaRejected, GhCallLog
from ...domain.board_schema import FieldNode, RenameField, ReplaceOptions, Step
from ...domain.github_access import GithubAccess
from .board import (
    BOARD_TIMEOUT_S,
    ERROR_SUMMARY_CHARS,
    ERRORS_SHOWN,
    describe,
    field_nodes,
    json_input,
    kept_errors,
)
from .run import RateLimitLatch, Run, bounded_run, graphql_rate_limited, print_line, run_gh

_FIELDS = """
query($owner: String!, $number: Int!) {
  repositoryOwner(login: $owner) {
    ... on ProjectV2Owner {
      projectV2(number: $number) {
        fields(first: 50) {
          pageInfo { hasNextPage }
          nodes {
            ... on ProjectV2Field { id name dataType }
            ... on ProjectV2SingleSelectField {
              id name dataType options { id name color description }
            }
          }
        }
      }
    }
  }
}
"""
_INTROSPECTION = """
query {
  opt: __type(name: "ProjectV2SingleSelectFieldOptionInput") { inputFields { name } }
  upd: __type(name: "UpdateProjectV2FieldInput") { inputFields { name } }
}
"""
_UPDATE = """
mutation($input: UpdateProjectV2FieldInput!) {
  updateProjectV2Field(input: $input) { clientMutationId }
}
"""


class GhBoardSchema:
    def __init__(
        self,
        cwd: Path,
        owner: str,
        number: int,
        run: Run | None = None,
        log: Callable[[str], None] = print_line,
        latch: RateLimitLatch | None = None,
        access: GithubAccess | None = None,
        calls: GhCallLog | None = None,
    ):
        self._latch = latch if latch is not None else RateLimitLatch()
        self.cwd = cwd
        self.owner = owner
        self.number = number
        self.run: Run = run if run is not None else partial(bounded_run, timeout_s=BOARD_TIMEOUT_S)
        self.log = log
        self.access = access
        self._calls = calls

    # -- the transport --------------------------------------------------------------------

    def _gh(self, *args: str, write: bool) -> str:
        return run_gh(
            self._keeping_errors,
            args,
            cwd=self.cwd,
            not_installed="gh is not installed, so the board schema cannot be read or changed",
            failed=lambda _stderr: "gh api graphql failed (board schema)",
            log=self.log,
            latch=self._latch,
            retry=None,
            access=self.access,
            write=write,
            calls=self._calls,
        )

    def _keeping_errors(
        self, args: Sequence[str], **kwargs: Any
    ) -> subprocess.CompletedProcess[str]:
        """A failed call whose stdout is a GraphQL response is handed back as a result, so the
        errors it carries can be read; any other failure as it was."""
        result = self.run(args, **{**kwargs, "check": False})
        if result.returncode == 0:
            return result
        kept = kept_errors(result)
        if kept is not None:
            return kept
        raise subprocess.CalledProcessError(result.returncode, args, result.stdout, result.stderr)

    def _graphql(
        self, query: str, variables: Mapping[str, object], *, write: bool
    ) -> dict[str, Any]:
        with json_input(query, variables) as name:
            text = self._gh("api", "graphql", "--input", name, write=write)
        try:
            body = json.loads(text)
        except ValueError as exc:
            raise ValueError("gh api graphql answered something that is not JSON") from exc
        if not isinstance(body, dict):
            raise ValueError("gh api graphql answered something other than an object")
        return body

    # -- the port -------------------------------------------------------------------------

    def fields(self) -> tuple[FieldNode, ...]:
        body = self._graphql(_FIELDS, {"owner": self.owner, "number": self.number}, write=False)
        if body.get("errors"):
            raise ValueError(f"the board project query failed: {_summary(body['errors'])}")
        try:
            listing = body["data"]["repositoryOwner"]["projectV2"]["fields"]
            nodes = listing["nodes"]
            more = listing["pageInfo"]["hasNextPage"]
        except (KeyError, TypeError) as exc:
            raise ValueError(f"the board project {self.owner}/{self.number} was not found") from exc
        if more:
            raise ValueError(f"the board project {self.owner}/{self.number} has over 50 fields")
        return field_nodes(nodes)

    def apply(self, step: Step) -> None:
        accepted = self._accepted()
        if isinstance(step, ReplaceOptions):
            variables = _replacement(step, accepted)
        else:
            variables = _renaming(step, accepted)
        body = self._graphql(_UPDATE, {"input": variables}, write=True)
        errors = body.get("errors")
        if errors:
            prefix = "rate limited: " if graphql_rate_limited(_listed(errors)) else ""
            raise BoardSchemaRejected(f"{prefix}{_summary(errors)}")

    def _accepted(self) -> tuple[frozenset[str], frozenset[str]]:
        """The input names GitHub accepts: those of an option, then those of the field update."""
        body = self._graphql(_INTROSPECTION, {}, write=False)
        if body.get("errors"):
            raise ValueError(f"the schema introspection failed: {_summary(body['errors'])}")
        try:
            data = body["data"]
            opt = frozenset(str(f["name"]) for f in data["opt"]["inputFields"])
            upd = frozenset(str(f["name"]) for f in data["upd"]["inputFields"])
        except (KeyError, TypeError) as exc:
            raise ValueError("the schema introspection answered nothing readable") from exc
        return opt, upd


def _replacement(
    step: ReplaceOptions, accepted: tuple[frozenset[str], frozenset[str]]
) -> dict[str, object]:
    opt, upd = accepted
    if "singleSelectOptions" not in upd:
        raise BoardSchemaRejected("GitHub does not accept singleSelectOptions on a field update")
    if "id" not in opt and any(option.id is not None for option in step.options):
        raise BoardSchemaRejected(
            "GitHub does not accept an id on an option, so replacing the options "
            "would drop the ids of the existing ones"
        )
    options: list[dict[str, str]] = []
    for option in step.options:
        entry = {"name": option.name, "color": option.color, "description": option.description}
        if option.id is not None:
            entry = {"id": option.id, **entry}
        options.append(entry)
    return {"fieldId": step.field_id, "singleSelectOptions": options}


def _renaming(
    step: RenameField, accepted: tuple[frozenset[str], frozenset[str]]
) -> dict[str, object]:
    if "name" not in accepted[1]:
        raise BoardSchemaRejected("GitHub does not accept a name on a field update")
    return {"fieldId": step.field_id, "name": step.name}


def _listed(errors: object) -> list[object]:
    return errors if isinstance(errors, list) else [errors]


def _summary(errors: object) -> str:
    items = _listed(errors)
    text = "; ".join(describe(error) for error in items[:ERRORS_SHOWN])
    if len(items) > ERRORS_SHOWN:
        text += f"; +{len(items) - ERRORS_SHOWN} more"
    return " ".join(text.split())[:ERROR_SUMMARY_CHARS]
